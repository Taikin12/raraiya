import json
import shutil
from pathlib import Path

import pytest

from mi.plugin import ExecContext, load
from mi.record import RecordError

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "ni-alloy-diffusion"


@pytest.fixture()
def project_dir(tmp_path, monkeypatch):
    dest = tmp_path / "ni-alloy-diffusion"
    shutil.copytree(
        EXAMPLE,
        dest,
        ignore=shutil.ignore_patterns(".mi", "runs", "execs", "out", "__pycache__"),
    )
    monkeypatch.setenv("MI_PLUGIN_PATH", str(dest / "plugins"))
    monkeypatch.chdir(dest)
    return dest


def test_ingest_all_stages(project_dir):
    from mi.cli import main

    for stage in ("adsorb", "insert", "migrate", "permeate"):
        assert main(["-C", str(project_dir), "ingest", stage]) == 0

    assert main(["-C", str(project_dir), "collect"]) == 0
    assert main(["-C", str(project_dir), "verify"]) == 0

    results = list((project_dir / "runs").rglob("result.json"))
    assert len(results) == 16

    adsorb_results = list((project_dir / "runs" / "adsorb").rglob("result.json"))
    assert any(
        metric.get("name") == "E_abs"
        for path in adsorb_results
        for metric in json.loads(path.read_text()).get("metrics", [])
    )


def test_validate_rejects_impossible_value(project_dir):
    plugin = load("ni_alloy")
    ctx = ExecContext(
        project_root=project_dir,
        project="ni-alloy-diffusion",
        exec_id="import",
        stage="insert",
        params={},
        targets=[],
        env={},
        argv=[],
        native_paths=[],
    )
    records = plugin.split(ctx)
    assert records

    record = next(r for r in records if any(m.name == "E_sol" for m in r.metrics))
    for metric in record.metrics:
        if metric.name == "E_sol":
            metric.value = 9.0

    with pytest.raises(RecordError, match="outside plausible range"):
        plugin.validate(record)
