"""Curating a CSV: normalise, convert, flag, never silently drop."""

import csv

import pytest

from mi import curate


def write_csv(path, header, rows):
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def test_reads_aliased_columns(tmp_path):
    path = write_csv(tmp_path / "a.csv",
                     ["sample", "dG_H*", "dG_OH*"],
                     [["Ni", "-0.28", "0.06"], ["NiCo25", "-0.29", "-0.18"]])
    rows, report = curate.curate(path)
    assert len(rows) == 2
    assert rows[0].label == "Ni"
    assert {m["name"] for m in rows[0].metrics} == {"dG_H", "dG_OH"}
    assert report.columns["dG_H*"] == "dG_H"


def test_units_are_parsed_and_kept(tmp_path):
    path = write_csv(tmp_path / "b.csv", ["sample", "Ea"], [["x", "0.25 eV"]])
    rows, report = curate.curate(path)
    assert rows[0].metrics[0]["value"] == pytest.approx(0.25)
    assert rows[0].metrics[0]["unit"] == "eV"


def test_unit_conversion_mev_to_ev(tmp_path):
    path = write_csv(tmp_path / "c.csv", ["sample", "Ea"], [["x", "250 meV"]])
    rows, _ = curate.curate(path, unit_targets={"Ea": "eV"})
    assert rows[0].metrics[0]["value"] == pytest.approx(0.25)


def test_unsupported_conversion_is_an_issue_not_a_guess(tmp_path):
    path = write_csv(tmp_path / "d.csv", ["sample", "Ea"], [["x", "3 furlongs"]])
    rows, report = curate.curate(path, unit_targets={"Ea": "eV"})
    assert report.issues, "an unknown unit must be reported"
    assert not rows or not rows[0].metrics


def test_out_of_range_values_are_dropped_and_reported(tmp_path):
    path = write_csv(tmp_path / "e.csv", ["sample", "dG_H"],
                     [["ok", "-0.28"], ["broken", "-8.85"]])
    rows, report = curate.curate(path, bounds={"dG_H": (-1.5, 1.5)})
    labels = [r.label for r in rows]
    assert labels == ["ok"], labels
    assert len(report.dropped) == 1
    assert report.dropped[0].row == 3        # the CSV line number, not the index
    assert "-8.85" in report.dropped[0].value


def test_unreadable_number_is_an_issue(tmp_path):
    path = write_csv(tmp_path / "f.csv", ["sample", "dG_H"], [["x", "n/a"]])
    rows, report = curate.curate(path)
    assert report.issues and report.issues[0].reason.startswith("数値")


def test_row_with_a_label_but_no_metrics_is_kept_out(tmp_path):
    path = write_csv(tmp_path / "g.csv", ["sample", "dG_H"], [["x", "n/a"], ["y", "-0.3"]])
    rows, _ = curate.curate(path)
    assert [r.label for r in rows] == ["y"]


def test_no_recognisable_columns_is_an_error(tmp_path):
    path = write_csv(tmp_path / "h.csv", ["foo", "bar"], [["1", "2"]])
    with pytest.raises(curate.CurateError, match="recognisable"):
        curate.curate(path)


def test_empty_file_is_an_error(tmp_path):
    path = tmp_path / "i.csv"
    path.write_text("")
    with pytest.raises(curate.CurateError, match="empty"):
        curate.curate(path)


def test_report_always_written_even_when_clean(tmp_path):
    path = write_csv(tmp_path / "j.csv", ["sample", "dG_H"], [["x", "-0.3"]])
    rows, report = curate.curate(path)
    root = tmp_path / "proj"
    root.mkdir()
    result = curate.write_curated(root, rows, report)
    assert (root / "runs" / "curated" / "curate" / "report.json").is_file()
    assert result["records"] == 1


def test_written_records_are_normal_records(tmp_path):
    path = write_csv(tmp_path / "k.csv", ["sample", "dG_H"], [["Ni", "-0.283"]])
    rows, report = curate.curate(path)
    root = tmp_path / "proj"
    root.mkdir()
    curate.write_curated(root, rows, report)
    from mi.record import discover
    found = discover(root, "runs")
    assert len(found) == 1
    _, record = found[0]
    assert record.record == "curated/Ni"
    assert record.metrics[0].name == "dG_H"


def test_signed_numbers_from_spreadsheets(tmp_path):
    """A minus sign pasted from Excel is U+2212, not '-'."""
    path = write_csv(tmp_path / "l.csv", ["sample", "dG_H"], [["x", "\u22120.46"]])
    rows, _ = curate.curate(path)
    assert rows[0].metrics[0]["value"] == pytest.approx(-0.46)
