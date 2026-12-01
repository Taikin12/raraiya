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


# ---------------------------------------------------------------- plating HER

def test_plating_aliases_resolve(tmp_path):
    """Spreadsheet headers with mixed case, units in parens, and Japanese."""
    path = write_csv(tmp_path / "plating.csv",
                     ["sample", "Eta10 (mV)", "ECSA", "膜厚", "tafel", "Rf"],
                     [["NiMo25", "230", "45", "1.2", "55", "1.8"]])
    rows, report = curate.curate(path)
    assert rows[0].label == "NiMo25"
    names = {m["name"] for m in rows[0].metrics}
    assert names == {"eta10_mV", "ecsa_cm2", "thickness_um", "tafel_mV_dec", "r_factor"}
    assert report.columns["Eta10 (mV)"] == "eta10_mV"
    assert report.columns["ECSA"] == "ecsa_cm2"
    assert report.columns["膜厚"] == "thickness_um"


def test_plating_unit_conversion_mA_per_cm2(tmp_path):
    """mA/cm² -> A/cm² round-trips for j_intr."""
    path = write_csv(tmp_path / "j.csv", ["sample", "j_intr"],
                     [["x", "12.5 mA/cm^2"]])
    rows, _ = curate.curate(path, unit_targets={"j_intr": "A/cm^2"})
    assert rows[0].metrics[0]["value"] == pytest.approx(0.0125)
    assert rows[0].metrics[0]["unit"] == "A/cm^2"


def test_plugin_bounds_drop_and_report(tmp_path):
    """Plugin-supplied bounds drop out-of-range rows; they stay in the report."""
    from mi.plugin import Plugin

    class _P(Plugin):
        name = "test_plating"
        bounds = {"eta10_mV": (0, 500)}

    path = write_csv(tmp_path / "p.csv",
                     ["sample", "eta10_mV"],
                     [["ok", "230"], ["bad", "950"]])
    rows, report = curate.curate(path, plugin=_P())
    assert [r.label for r in rows] == ["ok"]
    assert len(report.dropped) == 1
    assert report.dropped[0].column == "eta10_mV"
    assert "950" in report.dropped[0].value


def test_cli_bounds_override_plugin_bounds(tmp_path):
    """CLI --bounds override the plugin's defaults per metric."""
    from mi.plugin import Plugin

    class _P(Plugin):
        name = "test_override"
        bounds = {"eta10_mV": (0, 500)}

    path = write_csv(tmp_path / "o.csv",
                     ["sample", "eta10_mV"],
                     [["lo", "10"], ["ok", "230"], ["hi", "950"]])
    # Widen the plugin's upper bound via CLI; 950 now passes, 10 still passes.
    rows, report = curate.curate(path, plugin=_P(),
                                 bounds={"eta10_mV": (0, 1000)})
    assert [r.label for r in rows] == ["lo", "ok", "hi"]
    assert not report.dropped


def test_unknown_column_is_reported_not_dropped(tmp_path):
    """A column not in ALIASES is absent from mapping; it is not silently kept."""
    path = write_csv(tmp_path / "u.csv",
                     ["sample", "eta10_mV", "mystery_col"],
                     [["x", "230", "42"]])
    rows, report = curate.curate(path)
    assert "mystery_col" not in report.columns
    assert "eta10_mV" in report.columns.values()
    # The known metric is still curated.
    assert rows[0].metrics[0]["name"] == "eta10_mV"


def test_descriptive_columns_go_to_params_not_metrics(tmp_path):
    """A coating's phase and composition describe the sample; they are not numbers.

    Before this, every real plating row produced two "数値として読めない"
    issues and the diagnostics were thrown away. They belong in params — which
    the optimiser does not read — so they survive without being regressed on.
    """
    from mi import curate as cur

    path = tmp_path / "plating.csv"
    path.write_text(
        "sample,eta10_mV,ECSA,phase,film_comp\n"
        "NiMo25,230,45,fcc,Ni80Mo20\n"
        "NiCo30,195,52,hcp,Ni70Co30\n",
        encoding="utf-8",
    )
    rows, report = cur.curate(path)
    assert report.issues == [], [i.as_dict() for i in report.issues]
    assert [r.params.get("phase") for r in rows] == ["fcc", "hcp"]
    assert [r.params.get("film_comp") for r in rows] == ["Ni80Mo20", "Ni70Co30"]
    # and not smuggled into the numbers
    names = {m["name"] for r in rows for m in r.metrics}
    assert "phase" not in names and "film_comp" not in names
    assert names == {"eta10_mV", "ecsa_cm2"}


def test_descriptive_columns_reach_the_record_params(tmp_path):
    from mi import curate as cur

    path = tmp_path / "plating.csv"
    path.write_text("sample,eta10_mV,phase\nA,230,fcc\n", encoding="utf-8")
    rows, _ = cur.curate(path)
    records = cur.to_records("proj", "curated", rows)
    assert records[0].params["phase"] == "fcc"
    assert records[0].params["label"] == "A"
