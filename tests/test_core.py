import json
from pathlib import Path

import pytest

from mi import manifest, policy, registry, report, runner
from mi.plugin import ExecContext, load as load_plugin
from mi.record import Record, RecordError, Metric, digest, slug, validate

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "screening"


@pytest.fixture()
def project():
    return manifest.load(EXAMPLE)


@pytest.fixture()
def writable_project(tmp_path):
    """A copy of the example, for tests that write records or proposals."""
    import shutil
    dest = tmp_path / "her"
    shutil.copytree(EXAMPLE, dest, ignore=shutil.ignore_patterns(
        ".mi", "execs", "runs", "approvals", ".pytest_cache",
    ))
    return manifest.load(dest)


# ---------------------------------------------------------------- manifest

def test_manifest_loads(project):
    assert project.name == "screening"
    assert project.plugin == "her"
    assert set(project.stages) == {"surfaces", "place", "screen", "dft"}
    assert project.stages["screen"].target == "gpu-box"
    assert project.stages["dft"].heavy is True


def test_dependency_order(project):
    assert manifest.order(project, ["screen"]) == ["surfaces", "place", "screen"]


def test_cycle_detection(tmp_path):
    (tmp_path / "mi.toml").write_text(
        "[project]\nname='x'\n[stages.a]\ncmd='true'\ndeps=['b']\n[stages.b]\ncmd='true'\ndeps=['a']\n"
    )
    p = manifest.load(tmp_path)
    with pytest.raises(manifest.ManifestError):
        manifest.order(p, ["a"])


def test_unknown_target_rejected(tmp_path):
    (tmp_path / "mi.toml").write_text(
        "[project]\nname='x'\n[stages.a]\ncmd='true'\ntarget='nowhere'\n"
    )
    with pytest.raises(manifest.ManifestError):
        manifest.load(tmp_path)


def test_find_project_walks_up():
    assert manifest.find_project(EXAMPLE / "runs") == EXAMPLE.resolve()


# ---------------------------------------------------------------- argv

def test_local_argv_is_split(project):
    stage = project.stage("surfaces")
    argv = runner.build_argv(project, stage, project.targets["local"], {})
    assert argv[:3] == ["micromamba", "run", "-n"]
    assert "--facets" in argv and "111" in argv


def test_ssh_argv_keeps_nested_quotes(project):
    stage = project.stage("screen")
    argv = runner.build_argv(project, stage, project.targets["gpu-box"], {"targets": ["Ni_111", "Pt_111"]})
    assert argv[0] == "ssh" and argv[1] == "gpu-box"
    remote = argv[2]
    assert "cd" in remote and "wsl.exe -d Ubuntu -- bash -lc" in remote
    assert '--targets "Ni_111 Pt_111"' in remote


def test_missing_placeholder_is_explicit(project):
    stage = project.stage("screen")
    stage = manifest.Stage(name="bad", cmd="run {nosuch}", target="local")
    with pytest.raises(KeyError, match="nosuch"):
        runner.build_argv(project, stage, project.targets["local"], {})


# ---------------------------------------------------------------- policy

def test_light_stage_allowed_without_approval(project):
    stage = project.stage("surfaces")
    verdict = policy.check(project, stage, "fp", 1)
    assert verdict.allowed and not verdict.needs_approval


def test_heavy_stage_needs_approval(project):
    stage = project.stage("dft")
    verdict = policy.check(project, stage, "fp", 4)
    assert not verdict.allowed and verdict.needs_approval
    assert "承認" in verdict.reason


def test_approval_unblocks(project, tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "approval_path", lambda p, fp: tmp_path / f"{fp}.json")
    stage = project.stage("dft")
    policy.grant(project, "fp")
    assert policy.check(project, stage, "fp", 4).allowed


def test_approval_is_bound_to_fingerprint(project, tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "approval_path", lambda p, fp: tmp_path / f"{fp}.json")
    stage = project.stage("dft")
    policy.grant(project, "fp-a")
    assert not policy.check(project, stage, "fp-b", 4).allowed


def test_expired_approval_rejected(project, tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(policy, "approval_path", lambda p, fp: tmp_path / f"{fp}.json")
    stage = project.stage("dft")
    policy.grant(project, "fp")
    path = tmp_path / "fp.json"
    data = json.loads(path.read_text())
    data["expires"] = time.time() - 1
    path.write_text(json.dumps(data))
    assert not policy.check(project, stage, "fp", 4).allowed


def test_fingerprint_is_deterministic_and_param_sensitive(project):
    stage = project.stage("screen")
    a = runner.fingerprint(project, stage, {"model": "model-a"}, [])
    b = runner.fingerprint(project, stage, {"model": "model-a"}, [])
    c = runner.fingerprint(project, stage, {"model": "orb"}, [])
    assert a == b and a != c


# ---------------------------------------------------------------- records

def test_metric_roundtrip():
    r = Record(project="p", record="a/b", metrics=[Metric("dG_H", -0.4, "eV", sd=0.1, n=3)])
    back = validate(r.as_dict())
    assert back.metrics[0].value == -0.4
    assert back.metrics[0].sd == 0.1
    assert back.metrics[0].n == 3


def test_validate_rejects_bad_schema():
    with pytest.raises(RecordError):
        validate({"schema": "nope"})


def test_validate_rejects_nan():
    with pytest.raises(RecordError):
        validate({"schema": "mi.result/1", "project": "p", "record": "r",
                  "metrics": [{"name": "x", "value": float("nan")}]})


def test_validate_rejects_non_numeric():
    with pytest.raises(RecordError):
        validate({"schema": "mi.result/1", "project": "p", "record": "r",
                  "metrics": [{"name": "x", "value": "abc"}]})


def test_value_hash_ignores_provenance():
    a = Record(project="p", record="r", exec_id="one", metrics=[Metric("x", 1.0)])
    b = Record(project="p", record="r", exec_id="two", metrics=[Metric("x", 1.0)])
    assert a.value_hash == b.value_hash
    c = Record(project="p", record="r", exec_id="two", metrics=[Metric("x", 2.0)])
    assert a.value_hash != c.value_hash


def test_slug_and_digest():
    assert slug("a b/c") == "a-b-c"
    assert digest("x") == digest("x") and digest("x") != digest("y")


# ---------------------------------------------------------------- her plugin

def test_her_split(project):
    plugin = load_plugin("her")
    ctx = ExecContext(
        project_root=project.root, exec_id="e1", stage="screen", params={}, targets=[],
        env={"host": "test"}, argv=[], native_paths=[],
    )
    records = plugin.split(ctx)
    h = [r for r in records if r.params["adsorbate"] == "H"]
    oh = [r for r in records if r.params["adsorbate"] == "OH"]
    assert len(h) == 5 and len(oh) == 4
    by_surface = {r.params["surface"]: r for r in h}
    alloy = by_surface["NiFe25_111"]
    assert alloy.params["at_frac"] == {"Ni": 0.75, "Fe": 0.25}
    names = {m.name for m in alloy.metrics}
    assert {"dE_H", "dG_H", "dG_H_p50", "n_sites_scored"} <= names


def test_her_rejects_collapsed_slab(project):
    plugin = load_plugin("her")
    bad = Record(
        project="screening", record="screen/model-a/Fe_110/H",
        metrics=[Metric("dG_H", -7.6, "eV")],
    )
    with pytest.raises(RecordError, match="outside plausible range"):
        plugin.validate(bad)


def test_her_good_record_passes(project):
    plugin = load_plugin("her")
    good = Record(project="screening", record="screen/model-a/Ni_111/H", metrics=[Metric("dG_H", -0.28, "eV")])
    assert plugin.validate(good) == []


def test_her_rank_direction():
    plugin = load_plugin("her")
    assert plugin.better_label("dG_H") == "絶対値が最小"


def test_her_marks_references(project):
    plugin = load_plugin("her")
    pt = Record(project="screening", record="r", params={"surface": "Pt_111"}, metrics=[Metric("dG_H", -0.09)])
    ni = Record(project="screening", record="r", params={"surface": "Ni_111"}, metrics=[Metric("dG_H", -0.28)])
    assert plugin.is_reference(pt) and not plugin.is_reference(ni)


# ---------------------------------------------------------------- registry

def test_collect_and_query(project, tmp_path):
    db = registry.connect(tmp_path / "index.sqlite")
    plugin = load_plugin("her")
    result = registry.collect(project.root, project.result_dir, db)
    assert result["records"] == 9
    rows = registry.series(db, "dG_H", "screening")
    assert len(rows) == 5
    assert len(registry.series(db, "dG_OH", "screening")) == 4
    assert all("value" in r for r in rows)


def test_collect_is_idempotent(project, tmp_path):
    db = registry.connect(tmp_path / "index.sqlite")
    registry.collect(project.root, project.result_dir, db)
    first = db.execute("SELECT COUNT(*) c FROM metrics").fetchone()["c"]
    registry.collect(project.root, project.result_dir, db)
    second = db.execute("SELECT COUNT(*) c FROM metrics").fetchone()["c"]
    assert first == second


def test_record_detail(project, tmp_path):
    db = registry.connect(tmp_path / "index.sqlite")
    registry.collect(project.root, project.result_dir, db)
    detail = registry.record_detail(db, "screen/model-a/NiFe25_111/H")
    assert detail["params"]["at_frac"]["Fe"] == 0.25
    assert {m["name"] for m in detail["metrics"]} >= {"dG_H"}


# ---------------------------------------------------------------- report

def test_report_numbers_come_from_records(project, tmp_path):
    db = registry.connect(tmp_path / "index.sqlite")
    registry.collect(project.root, project.result_dir, db)
    plugin = load_plugin("her")
    rows = registry.series(db, "dG_H", "screening")
    note = report.make_note(project, plugin, "HER", "dG_H", rows)
    assert "最良（絶対値が最小）" in note
    assert "-0.0860 eV" in note
    assert "基準物質" in note


def test_report_does_not_invent_values(project, tmp_path):
    db = registry.connect(tmp_path / "index.sqlite")
    registry.collect(project.root, project.result_dir, db)
    plugin = load_plugin("her")
    rows = registry.series(db, "dG_H", "screening")
    note = report.make_note(project, plugin, "HER", "dG_H", rows)
    for row in rows:
        assert report.fmt(row["value"], "eV") in note


# ---------------------------------------------------------------- cli

def test_cli_json_end_to_end(writable_project, capsys):
    from mi import cli
    import json as _json
    project = writable_project

    rc = cli.main(["-C", str(project.root), "--json", "ingest", "screen"])
    assert rc == 0
    payload = _json.loads(capsys.readouterr().out)
    assert payload["imported"] == 9

    rc = cli.main(["-C", str(project.root), "--json", "records", "--metric", "dG_H"])
    assert rc == 0
    rows = _json.loads(capsys.readouterr().out)
    assert len(rows) == 5
    assert {"record", "value", "unit"} <= set(rows[0])


def test_cli_run_refuses_heavy_without_approval(project, capsys):
    from mi import cli
    import json as _json
    rc = cli.main(["-C", str(project.root), "--json", "run", "dft", "--items", "4"])
    assert rc == 2
    payload = _json.loads(capsys.readouterr().out)
    assert payload["needs_approval"] is True


def test_cli_plan_reports_cost(project, capsys):
    from mi import cli
    import json as _json
    rc = cli.main(["-C", str(project.root), "--json", "plan", "screen"])
    assert rc == 0
    steps = _json.loads(capsys.readouterr().out)
    names = [s["stage"] for s in steps]
    assert names == ["surfaces", "place", "screen"]
    assert all("argv" in s and "allowed" in s for s in steps)


# ---------------------------------------------------------------- cross checks

def test_cross_check_flags_h_oh_tension(project):
    plugin = load_plugin("her")
    rows = {
        "dG_H": [
            {"record": "a", "params": {"surface": "Pt_111"}, "value": -0.09},
            {"record": "b", "params": {"surface": "Ni_111"}, "value": -0.28},
        ],
        "dG_OH": [
            {"record": "a", "params": {"surface": "Pt_111"}, "value": 1.05},
            {"record": "b", "params": {"surface": "Ni_111"}, "value": 0.06},
        ],
    }
    notes = plugin.cross_check(rows)
    assert any("一致しない" in n for n in notes)
    assert any("OH 吸着が最も弱い" in n for n in notes)


def test_cross_check_silent_when_agree(project):
    plugin = load_plugin("her")
    rows = {
        "dG_H": [{"record": "a", "params": {"surface": "Ni_111"}, "value": -0.28}],
        "dG_OH": [{"record": "a", "params": {"surface": "Ni_111"}, "value": 0.06}],
    }
    assert plugin.cross_check(rows) == []


def test_json_flag_works_in_any_position(project, capsys):
    from mi import cli
    import json as _json
    rc = cli.main(["-C", str(project.root), "status", "--json"])
    assert rc == 0
    assert _json.loads(capsys.readouterr().out)["project"] == "screening"
    rc = cli.main(["-C", str(project.root), "--json", "status"])
    assert rc == 0
    assert _json.loads(capsys.readouterr().out)["project"] == "screening"


# ---------------------------------------------------------------- proposals

def test_proposal_roundtrip(tmp_path):
    from mi import proposal as P
    prop = P.Proposal(project="p", id="abc", title="t", rationale="r",
                      params={"x": 1.0}, predicted={"y": 1.0}, metric="y")
    path = P.write(tmp_path, prop)
    assert path.name == "abc.json"
    back = P.load(tmp_path, "abc")
    assert back.title == "t" and back.status == "proposed"


def test_proposal_id_is_stable():
    from mi import proposal as P
    assert P.make_id({"x": 1}, "m") == P.make_id({"x": 1}, "m")
    assert P.make_id({"x": 1}, "m") != P.make_id({"x": 2}, "m")


def test_proposal_rejects_bad_schema():
    from mi import proposal as P
    with pytest.raises(P.ProposalError):
        P.validate({"schema": "nope"})
    with pytest.raises(P.ProposalError):
        P.validate({"schema": P.SCHEMA, "project": "p", "id": "i", "title": "t", "status": "bogus"})


def test_proposal_is_not_a_record(tmp_path):
    """A proposal must never validate as a result."""
    from mi import proposal as P
    prop = P.Proposal(project="p", id="a", title="t", rationale="")
    path = P.write(tmp_path, prop)
    with pytest.raises(RecordError):
        validate(__import__("json").loads(path.read_text()))


def test_cli_propose_and_promote(writable_project, capsys):
    from mi import cli
    import json as _json
    root = str(writable_project.root)
    cli.main(["-C", root, "ingest", "screen"])
    capsys.readouterr()
    cli.main(["-C", root, "collect"])
    capsys.readouterr()
    rc = cli.main(["-C", root, "--json", "propose", "--metric", "dG_H", "--n", "3"])
    assert rc == 0
    data = _json.loads(capsys.readouterr().out)
    assert len(data["proposals"]) == 3
    assert data["written"], "proposals should be written"
    assert (writable_project.root / "proposals").is_dir()

    rc = cli.main(["-C", root, "--json", "proposals"])
    assert rc == 0
    listed = _json.loads(capsys.readouterr().out)
    assert len(listed) >= 3

    pid = listed[0]["id"]
    rc = cli.main(["-C", root, "promote", pid, "approved"])
    assert rc == 0
    capsys.readouterr()
    rc = cli.main(["-C", root, "--json", "proposals", "--status", "approved"])
    approved = _json.loads(capsys.readouterr().out)
    assert any(p["id"] == pid for p in approved)


def test_cli_run_writes_status_into_exec_json(tmp_path):
    """End-to-end through the CLI: the new fields must appear in exec.json.

    The unit tests exercise Execution directly; this one exercises the path a
    user takes, which is where an import or wiring mistake shows up (and did:
    `runner.wait` was missing `import time`).
    """
    import json
    from mi import cli, scaffold

    root = tmp_path / "p"
    scaffold.create(root, "p")
    assert cli.main(["-C", str(root), "run", "run"]) == 0

    exec_file = sorted((root / "execs").glob("*/exec.json"))[0]
    data = json.loads(exec_file.read_text())
    assert data["status"] == "done"
    assert data["exit_code"] == 0
    assert data["node"] == "local"
    assert data["pid"] > 0
    assert data["started_at"] and data["finished_at"]


def test_cli_run_reports_failure_without_raising(tmp_path, capsys):
    from mi import cli, scaffold

    root = tmp_path / "p"
    scaffold.create(root, "p")
    stage = root / "mi.toml"
    stage.write_text(stage.read_text().replace(
        'cmd = "python3 scripts/run.py"', 'cmd = "python3 -c \'import sys; sys.exit(4)\'"'))
    rc = cli.main(["-C", str(root), "run", "run"])
    assert rc == 1


def test_launch_failure_is_recorded_not_raised(tmp_path, monkeypatch):
    """An unreachable node must leave a readable failure, not a traceback."""
    import json
    from mi import cli, nodes, scaffold

    monkeypatch.setenv("MI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(nodes, "CONFIG_DIR", tmp_path / "cfg")
    nodes.write({"local": nodes.Node(name="local"),
                 "nowhere": nodes.Node(name="nowhere", kind="ssh", host="127.0.0.1", workdir="~/x")})

    root = tmp_path / "p"
    scaffold.create(root, "p")
    manifest = root / "mi.toml"
    manifest.write_text(manifest.read_text().replace("[stages.run]", '[stages.run]\nnode = "nowhere"'))

    rc = cli.main(["-C", str(root), "run", "run"])
    assert rc == 1

    exec_file = sorted((root / "execs").glob("*/exec.json"))[0]
    data = json.loads(exec_file.read_text())
    assert data["status"] == "failed"
    assert data["reason"].startswith("launch_failed:")
    assert data["node"] == "nowhere"


def _write_max_score_project(root: Path) -> None:
    """A project whose only metric is maximised, with six encodable records."""
    (root / "plugins").mkdir(parents=True)
    (root / "mi.toml").write_text(
        "[project]\nname='mx'\nplugin='mx_toy'\nresult_dir='runs'\n"
        "[targets.local]\nkind='local'\n[stages.screen]\ncmd='true'\n"
    )
    (root / "plugins" / "mx_toy.py").write_text(
        "from mi.plugin import Plugin\n"
        "class P(Plugin):\n"
        "    name='mx_toy'\n"
        "    better={'score':'max'}\n"
        "    def features(self, params):\n"
        "        return [float(params['x'])] if 'x' in params else None\n"
        "PLUGIN=P()\n"
    )
    from mi.record import write_record
    for i in range(1, 7):
        rec = Record(project="mx", record=f"screen/c{i}", stage="screen",
                     params={"x": float(i)},
                     metrics=[Metric("score", float(i * 10))],
                     exec_id="seed")
        write_record(root / "runs" / "screen" / "seed" / f"c{i}", rec)


def test_cli_propose_reports_a_max_metric_in_metric_space(tmp_path, monkeypatch, capsys):
    """The GP minimises -score, so the reported prediction must be flipped back.

    Reporting the objective-space number would tell the user the best candidate
    has a negative score — the same failure the max-direction fix removed from
    the acquisition itself.
    """
    from mi import cli
    root = tmp_path / "mx"
    root.mkdir()
    _write_max_score_project(root)
    monkeypatch.setenv("MI_PROJECT", str(root))
    cli.main(["-C", str(root), "collect"])
    capsys.readouterr()
    rc = cli.main(["-C", str(root), "--json", "propose", "--metric", "score", "--n", "2"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["proposals"]
    for prop in data["proposals"]:
        assert prop["predicted"]["score"] > 0, prop


def test_cli_propose_multi_uses_all_objectives(tmp_path, monkeypatch, capsys):
    from mi import cli
    root = tmp_path / "mx"
    root.mkdir()
    _write_max_score_project(root)
    # a second maximised metric to make a real Pareto problem
    from mi.record import write_record, Record, Metric
    for i in range(1, 7):
        rec = Record(project="mx", record=f"screen/c{i}", stage="screen",
                     params={"x": float(i)},
                     metrics=[Metric("score", float(i * 10)), Metric("area", float(70 - i * 5))],
                     exec_id="seed")
        write_record(root / "runs" / "screen" / "seed" / f"c{i}", rec)
    monkeypatch.setenv("MI_PROJECT", str(root))
    cli.main(["-C", str(root), "collect"])
    capsys.readouterr()
    rc = cli.main(["-C", str(root), "--json", "propose",
                   "--objectives", "score,area", "--n", "2"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["metrics"] == ["score", "area"]
    for prop in data["proposals"]:
        assert prop["predicted"]["score"] > 0
        assert prop["predicted"]["area"] > 0


def test_records_carry_a_timestamp(project, tmp_path):
    """Every row and detail says when the record came into existence.

    Runs use the execution's start time; imported records have no execution, so
    the file's mtime stands in. Nothing may be blank, because the UI sorts and
    shows it.
    """
    db = registry.connect(tmp_path / "when.sqlite")
    registry.collect(project.root, project.result_dir, db)
    rows = registry.series(db, "dG_H", "screening")
    assert rows
    assert all(r["when"] for r in rows), [r["record"] for r in rows if not r["when"]]
    detail = registry.record_detail(db, rows[0]["record"])
    assert detail["when"]
