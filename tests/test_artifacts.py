"""Records point at their files by relative path and hash.

A path alone cannot say whether the file is still the one that produced the
numbers, and an absolute path stops being true when the project moves.
"""

import json
from pathlib import Path

from mi import artifacts, scaffold
from mi.curate import CuratedRow, Report, write_curated
from mi.plugin import ExecContext, load


def test_describe_is_relative_and_hashes(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    target = root / "out" / "a.json"
    target.parent.mkdir()
    target.write_text('{"x": 1}')
    entry = artifacts.describe(target, root)
    assert entry["path"] == "out/a.json"
    assert entry["name"] == "a.json"
    assert entry["bytes"] == len('{"x": 1}')
    assert len(entry["sha256"]) == 64


def test_a_file_outside_the_project_gets_no_relative_path(tmp_path):
    inside = tmp_path / "p"
    inside.mkdir()
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x")
    entry = artifacts.describe(outside, inside)
    assert entry["path"] == ""          # never a relative path with ".."
    assert entry["sha256"]


def test_the_generic_plugin_attaches_its_source_file(tmp_path):
    root = tmp_path / "p"
    scaffold.create(root, "p")
    (root / "out").mkdir(exist_ok=True)
    (root / "out" / "a.json").write_text('{"score": 1.5}')
    ctx = ExecContext(
        project_root=root, project="p", exec_id="e1", stage="run",
        params={"outputs": ["out/*.json"]}, targets=[], env={}, argv=[],
        native_paths=[],
    )
    records = load("generic").split(ctx)
    assert len(records) == 1
    record = records[0]
    assert record.params["source"] == "out/a.json"   # not absolute
    assert record.artifacts[0]["path"] == "out/a.json"
    assert record.artifacts[0]["sha256"]


def test_curate_attaches_the_csv(tmp_path):
    root = tmp_path / "p"
    scaffold.create(root, "p")
    csv = root / "data.csv"
    csv.write_text("sample,score\na,1\n")
    rows = [CuratedRow(label="a", metrics=[{"name": "score", "value": 1.0, "unit": ""}])]
    report = Report(source=str(csv), rows_in=1, rows_out=1)
    write_curated(root, rows, report, project="p")
    written = list((root / "runs" / "curated").rglob("result.json"))
    assert written
    data = json.loads(written[0].read_text())
    assert data["artifacts"][0]["path"] == "data.csv"
    assert data["artifacts"][0]["sha256"]


def test_verify_reports_a_changed_or_missing_artifact(tmp_path):
    from mi import cli

    root = tmp_path / "p"
    scaffold.create(root, "p")
    artifact = root / "out" / "a.json"
    artifact.parent.mkdir(exist_ok=True)
    artifact.write_text('{"x": 1}')
    entry = artifacts.describe(artifact, root)
    record = {
        "schema": "mi.result/1", "project": "p", "record": "run/a",
        "stage": "run", "params": {}, "metrics": [{"name": "score", "value": 1.0, "unit": ""}],
        "artifacts": [entry], "exec": "e1", "env": {},
    }
    target = root / "runs" / "run" / "a" / "result.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(record))

    import contextlib
    import io

    def run():
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["-C", str(root), "verify", "--json"])
        return rc, json.loads(buf.getvalue())

    rc, payload = run()
    assert rc == 0 and payload["warnings"] == []

    artifact.write_text('{"x": 2}')          # changed content
    rc, payload = run()
    assert rc == 0 and any("artifact changed" in w for w in payload["warnings"]), payload

    artifact.unlink()
    rc, payload = run()
    assert rc == 0 and any("artifact missing" in w for w in payload["warnings"]), payload
