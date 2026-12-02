"""The planning brief: deterministic stats, no invented numbers."""

from __future__ import annotations

import pytest

from mi import brief, manifest, registry, scaffold
from mi.record import Metric, Record, write_record


def _write(project, record_id, params, metrics, stage="run", exec_id="exp"):
    record = Record(
        project=project.name,
        record=record_id,
        stage=stage,
        params=params,
        metrics=[Metric(name, value, unit) for name, value, unit in metrics],
        exec_id=exec_id,
        env={"host": "test"},
    )
    target = project.root / "runs" / stage / exec_id / record_id.replace("/", "__")
    write_record(target, record)


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "alpha"
    scaffold.create(root, "alpha")
    return manifest.load(root)


@pytest.fixture()
def db(project):
    conn = registry.connect(project.root / ".mi" / "index.sqlite")
    yield conn
    conn.close()


def test_build_metrics_and_factors(project, db):
    _write(project, "run/exp/a", {"T_K": 300.0, "thickness_nm": 100.0,
                                  "nested": {"x": 1.0}},
           [("dG_H", 1.0, "eV"), ("dG_OH", -2.0, "eV")])
    _write(project, "run/exp/b", {"T_K": 300.0, "thickness_nm": 100.0},
           [("dG_H", 2.0, "eV"), ("dG_OH", -4.0, "eV")])
    _write(project, "run/exp/c", {"T_K": 300.0, "thickness_nm": 200.0},
           [("dG_H", 3.0, "eV")])
    registry.collect(project.root, project.result_dir, db)

    data = brief.build(project, db)

    assert data["project"] == "alpha"
    assert data["records"] == 3
    assert data["stages"] == ["run"]
    assert data["failed_jobs"] == 0
    assert data["budget_min"] == 120
    assert data["heavy_stages"] == []
    assert data["pending_proposals"] == 0

    metrics = {m["name"]: m for m in data["metrics"]}
    dh = metrics["dG_H"]
    assert dh["unit"] == "eV"
    assert dh["n"] == 3
    assert (dh["min"], dh["max"], dh["median"]) == (1.0, 3.0, 2.0)
    assert dh["sd"] == pytest.approx(1.0)
    assert metrics["dG_OH"]["n"] == 2

    factors = {f["name"]: f for f in data["factors"]}
    # A factor that never varied is information, not noise to drop.
    assert factors["T_K"]["distinct"] == 1
    assert factors["T_K"]["missing"] == 0
    assert factors["thickness_nm"]["distinct"] == 2
    # Nested params are flattened as a.b, and a record without it is missing.
    assert factors["nested.x"]["n"] == 1
    assert factors["nested.x"]["missing"] == 2
    # A record id prefix that repeats is the only replicate signal here.
    assert data["replicates"]["groups"] == 1
    assert data["replicates"]["min_n"] == 3


def test_render_has_names_rule_and_no_paths(project, db, tmp_path):
    _write(project, "run/exp/a", {"T_K": 300.0}, [("dG_H", 1.0, "eV")])
    registry.collect(project.root, project.result_dir, db)

    text = brief.render(brief.build(project, db))

    assert "dG_H" in text
    assert "この brief に無い数値を作らないこと" in text
    assert str(tmp_path) not in text
    assert str(project.root) not in text


def test_build_empty_project_returns_zeroed_structures(project, db):
    data = brief.build(project, db)

    assert data["records"] == 0
    assert data["metrics"] == []
    assert data["factors"] == []
    assert data["replicates"] == {"groups": 0, "median_n": 0, "min_n": 0, "max_n": 0}
    assert data["pending_proposals"] == 0
    assert data["failed_jobs"] == 0
    assert "この brief に無い数値を作らないこと" in brief.render(data)
