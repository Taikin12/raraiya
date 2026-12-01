"""Curating a CSV: normalise, convert, flag, never silently drop."""

import csv

import pytest

from mi import curate
from mi.plugin import Plugin


def write_csv(path, header, rows):
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def test_reads_aliased_columns(tmp_path):
    path = write_csv(tmp_path / "a.csv",
                     ["sample", "dG_H*", "dG_OH*"],
                     [["Ni", "-0.28", "0.06"], ["NiCu25", "-0.29", "-0.18"]])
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


# ------------------------------------------- project-supplied column names

class _LabPlugin(Plugin):
    """A project whose instrument writes its own header row.

    None of these names belong in the harness: a CSV header is one of the most
    specific things a project has, and the generic table should not learn it.
    """

    name = "lab"
    aliases = {
        "overpotential_mV": ("overpotential", "eta", "η", "overpotential_mv"),
        "area_cm2": ("area", "ecsa", "active_area"),
        "thickness_um": ("thickness", "膜厚", "film_thickness"),
        "slope_mV_dec": ("slope", "tafel"),
        "j_intr": ("j_intr", "j_intrinsic"),
    }
    descriptive = {"phase", "composition"}


def test_a_plugin_can_name_its_own_columns(tmp_path):
    path = write_csv(tmp_path / "lab.csv",
                     ["sample", "Overpotential (mV)", "ECSA", "膜厚", "tafel", "Rf"],
                     [["S1", "230", "45", "1.2", "55", "1.8"]])
    rows, report = curate.curate(path, plugin=_LabPlugin())
    assert rows[0].label == "S1"
    names = {m["name"] for m in rows[0].metrics}
    assert names == {"overpotential_mV", "area_cm2", "thickness_um", "slope_mV_dec"}
    assert report.columns["Overpotential (mV)"] == "overpotential_mV"
    assert report.columns["膜厚"] == "thickness_um"


def test_a_plugin_alias_does_not_leak_into_the_generic_table(tmp_path):
    """Another project's header must not resolve just because a plugin named it."""
    path = write_csv(tmp_path / "other.csv", ["sample", "Overpotential (mV)"],
                     [["S1", "230"]])
    rows, report = curate.curate(path)          # no plugin
    assert "Overpotential (mV)" not in report.columns


def test_plugin_unit_targets_convert(tmp_path):
    """mA/cm² -> A/cm² round-trips."""
    path = write_csv(tmp_path / "j.csv", ["sample", "j_intr"],
                     [["x", "12.5 mA/cm^2"]])
    rows, _ = curate.curate(path, plugin=_LabPlugin(), unit_targets={"j_intr": "A/cm^2"})
    assert rows[0].metrics[0]["value"] == pytest.approx(0.0125)
    assert rows[0].metrics[0]["unit"] == "A/cm^2"


def test_plugin_bounds_drop_and_report(tmp_path):
    """Plugin-supplied bounds drop out-of-range rows; they stay in the report."""
    class _P(Plugin):
        name = "bounded"
        aliases = {"score": ("score",)}
        bounds = {"score": (0, 500)}

    path = write_csv(tmp_path / "p.csv", ["sample", "score"],
                     [["ok", "230"], ["bad", "950"]])
    rows, report = curate.curate(path, plugin=_P())
    assert [r.label for r in rows] == ["ok"]
    assert len(report.dropped) == 1
    assert report.dropped[0].column == "score"


def test_cli_bounds_override_plugin_bounds(tmp_path):
    class _P(Plugin):
        name = "bounded2"
        aliases = {"score": ("score",)}
        bounds = {"score": (0, 500)}

    path = write_csv(tmp_path / "o.csv", ["sample", "score"],
                     [["lo", "10"], ["ok", "230"], ["hi", "950"]])
    rows, report = curate.curate(path, plugin=_P(), bounds={"score": (0, 1000)})
    assert [r.label for r in rows] == ["lo", "ok", "hi"]
    assert not report.dropped


def test_unknown_column_is_reported_not_dropped(tmp_path):
    path = write_csv(tmp_path / "u.csv",
                     ["sample", "dG_H", "mystery_col"], [["x", "-0.4", "42"]])
    rows, report = curate.curate(path)
    assert "mystery_col" not in report.columns
    assert "dG_H" in report.columns.values()
    assert rows[0].metrics[0]["name"] == "dG_H"


def test_plugin_descriptive_columns_go_to_params(tmp_path):
    """Naming a column descriptive puts it in params, so no metric is a string."""
    path = write_csv(tmp_path / "d.csv",
                     ["sample", "area_cm2", "phase", "composition"],
                     [["S1", "45", "fcc", "A80B20"], ["S2", "52", "hcp", "A70B30"]])
    rows, report = curate.curate(path, plugin=_LabPlugin())
    assert report.issues == [], [i.as_dict() for i in report.issues]
    assert [r.params.get("phase") for r in rows] == ["fcc", "hcp"]
    names = {m["name"] for r in rows for m in r.metrics}
    assert "phase" not in names and "composition" not in names
    assert names == {"area_cm2"}


def test_descriptive_columns_reach_the_record_params(tmp_path):
    path = write_csv(tmp_path / "d2.csv", ["sample", "area_cm2", "phase"],
                     [["A", "45", "fcc"]])
    rows, _ = curate.curate(path, plugin=_LabPlugin())
    records = curate.to_records("proj", "curated", rows)
    assert records[0].params["phase"] == "fcc"
    assert records[0].params["label"] == "A"
