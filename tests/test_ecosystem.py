"""Tests for the parts that make this an ecosystem rather than one project.

A workspace lists projects; `mi new` produces one that already runs; plugins are
discoverable. None of these need a real computation.
"""

from pathlib import Path

import pytest

from mi import manifest, scaffold, workspace


# ---------------------------------------------------------------- workspace

def test_workspace_written_and_loaded(tmp_path):
    for name in ("alpha", "beta"):
        scaffold.create(tmp_path / name, name)
    workspace.write(tmp_path, "lab", ["alpha", "beta"])

    ws = workspace.load(tmp_path)
    assert ws.name == "lab"
    assert [m.name for m in ws.members] == ["alpha", "beta"]
    assert all(m.ok for m in ws.members)
    assert ws.get("alpha").project.name == "alpha"


def test_workspace_reports_broken_members(tmp_path):
    scaffold.create(tmp_path / "good", "good")
    (tmp_path / "broken").mkdir()
    workspace.write(tmp_path, "lab", ["good", "broken", "missing"])

    ws = workspace.load(tmp_path)
    by_name = {m.path.name: m for m in ws.members}
    assert by_name["good"].ok
    assert not by_name["broken"].ok and "mi.toml" in by_name["broken"].error
    assert not by_name["missing"].ok


def test_workspace_rejects_empty_members(tmp_path):
    (tmp_path / "mi.workspace.toml").write_text('[workspace]\nname = "x"\nmembers = []\n')
    with pytest.raises(manifest.ManifestError):
        workspace.load(tmp_path)


def test_workspace_find_walks_up(tmp_path):
    scaffold.create(tmp_path / "one", "one")
    workspace.write(tmp_path, "lab", ["one"])
    assert workspace.find(tmp_path / "one") == tmp_path.resolve()


# ---------------------------------------------------------------- scaffold

def test_scaffold_produces_a_working_project(tmp_path):
    root = tmp_path / "newproj"
    scaffold.create(root, "newproj", plugin="mine")

    project = manifest.load(root)
    assert project.name == "newproj"
    assert "run" in project.stages
    assert (root / "plugins" / "mine.py").is_file()
    assert (root / "scripts" / "run.py").is_file()


def test_scaffold_refuses_to_overwrite(tmp_path):
    root = tmp_path / "p"
    scaffold.create(root, "p")
    with pytest.raises(FileExistsError):
        scaffold.create(root, "p")
    scaffold.create(root, "p", force=True)  # explicit force is fine


def test_scaffolded_project_uses_generic_plugin_so_it_runs(tmp_path):
    """A fresh project must work before the user writes a plugin."""
    root = tmp_path / "p"
    scaffold.create(root, "p")
    project = manifest.load(root)
    assert project.plugin == "generic"
    stage = project.stage("run")
    assert stage.params.get("outputs") == ["out/*.json"]


def test_scaffold_run_command_uses_python3(tmp_path):
    """`python` is not on PATH on many minimal hosts (including this VM)."""
    root = tmp_path / "p"
    scaffold.create(root, "p")
    assert "python3 " in manifest.load(root).stage("run").cmd


# ---------------------------------------------------------------- plugins

def test_bundled_plugins_are_registered():
    from mi.plugin import load
    for name, expected in (("generic", "generic"), ("her", "her")):
        assert load(name).name == expected


def test_project_plugin_shadows_bundled(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "her.py").write_text(
        "from mi.plugin import Plugin\n"
        "class Custom(Plugin):\n"
        "    name = 'her'\n"
        "    better = {'dG_H': 'max'}\n"
        "PLUGIN = Custom()\n"
    )
    monkeypatch.setenv("MI_PLUGIN_PATH", str(plugins))
    from mi.plugin import load
    assert load("her").better == {"dG_H": "max"}


def test_unknown_plugin_falls_back_to_generic():
    from mi.plugin import load
    assert load("does-not-exist").name == "generic"


# ---------------------------------------------------------------- examples

def test_example_workspace_is_valid():
    root = Path(__file__).resolve().parent.parent / "examples" / "workspace"
    ws = workspace.load(root)
    assert ws.name == "materials"
    assert {m.name for m in ws.members} == {"alpha", "beta", "gamma"}
    assert all(m.ok for m in ws.members)


# ---------------------------------------------------------------- server

def test_event_bus_replays_from_last_id():
    from mi.server.events import Bus
    bus = Bus()
    bus.publish("a", n=1)
    bus.publish("b", n=2)
    with bus.subscribe() as sub:
        assert [e.kind for e in [next(sub), next(sub)]] == ["a", "b"]
    with bus.subscribe(last_id=1) as sub:  # reconnect: only what was missed
        assert next(sub).kind == "b"


def test_event_bus_does_not_block_on_a_stalled_subscriber():
    from mi.server.events import Bus
    bus = Bus()
    sub = bus.subscribe(maxsize=1)
    for i in range(50):  # overflows the channel
        bus.publish("x", n=i)
    assert sub._channel.qsize() <= 1
    sub.close()


def test_queue_runs_jobs_in_order_with_one_worker():
    import threading
    from mi.server.queue import Queue, DONE

    seen = []
    done = threading.Event()

    def runner(job):
        seen.append(job.params["n"])
        if len(seen) == 3:
            done.set()
        return 0

    q = Queue(runner, workers=1)
    for n in range(3):
        q.submit("p", "s", ["true"], {"n": n})
    assert done.wait(5)
    q.stop()
    assert seen == [0, 1, 2]


def test_queue_marks_failures_and_keeps_the_worker_alive():
    import threading
    from mi.server.queue import Queue, DONE, FAILED

    first = threading.Event()

    def runner(job):
        if job.params.get("boom"):
            raise RuntimeError("boom")
        first.set()
        return 0

    q = Queue(runner, workers=1)
    bad = q.submit("p", "s", ["true"], {"boom": True})
    good = q.submit("p", "s", ["true"], {})
    assert first.wait(5)
    q.stop()
    assert bad.status == FAILED and "boom" in bad.error
    assert good.status == DONE


def test_queue_cancel_only_applies_to_queued_jobs():
    import time
    from mi.server.queue import Queue, CANCELLED

    q = Queue(lambda job: (time.sleep(0.05), 0)[1], workers=1)
    a = q.submit("p", "s", ["true"])
    b = q.submit("p", "s", ["true"])
    time.sleep(0.02)
    assert q.cancel(b.id) is (b.status == CANCELLED)
    q.stop()


def test_server_app_reports_workspace_and_projects(tmp_path):
    from mi.server.http import App
    root = Path(__file__).resolve().parent.parent / "examples" / "workspace"
    app = App(root, allow_write=False)
    status = app.status()
    assert status["workspace"] == "materials"
    assert {m["name"] for m in status["members"]} == {"alpha", "beta", "gamma"}
    assert status["writable"] is False
    app.queue.stop()


def test_server_refuses_writes_when_read_only(tmp_path):
    from mi.server.http import App
    root = Path(__file__).resolve().parent.parent / "examples" / "workspace"
    app = App(root, allow_write=False)
    from mi.server.http import ReadOnly
    with pytest.raises(ReadOnly, match="read-only"):
        app.submit({"project": "alpha", "stage": "run"})
    app.queue.stop()


def test_runner_argv_rejects_heavy_without_approval(tmp_path):
    from mi.server.http import runner_argv
    import shutil
    root = tmp_path / "her"
    shutil.copytree(Path(__file__).resolve().parent.parent / "examples" / "screening", root)
    project = manifest.load(root)
    with pytest.raises(PermissionError):
        runner_argv(project, project.stage("dft"), {})


# ---------------------------------------------------------------- membership

def test_add_member_refuses_duplicate_project_names(tmp_path):
    scaffold.create(tmp_path / "a", "same")
    scaffold.create(tmp_path / "b", "same")   # both declare name = "same"
    workspace.write(tmp_path, "lab", ["a"])
    with pytest.raises(manifest.ManifestError, match="already used"):
        workspace.add_member(tmp_path, "b")


def test_add_member_refuses_missing_manifest(tmp_path):
    scaffold.create(tmp_path / "a", "a")
    workspace.write(tmp_path, "lab", ["a"])
    (tmp_path / "empty").mkdir()
    with pytest.raises(manifest.ManifestError, match="mi.toml not found"):
        workspace.add_member(tmp_path, "empty")


def test_add_and_remove_member(tmp_path):
    scaffold.create(tmp_path / "a", "alpha")
    scaffold.create(tmp_path / "b", "beta")
    workspace.write(tmp_path, "lab", ["a"])
    workspace.add_member(tmp_path, "b")
    assert [m.path.name for m in workspace.load(tmp_path).members] == ["a", "b"]
    workspace.remove_member(tmp_path, "a")
    assert [m.path.name for m in workspace.load(tmp_path).members] == ["b"]


def test_remove_last_member_is_refused(tmp_path):
    scaffold.create(tmp_path / "a", "alpha")
    workspace.write(tmp_path, "lab", ["a"])
    with pytest.raises(manifest.ManifestError, match="at least one"):
        workspace.remove_member(tmp_path, "a")


def test_member_lookup_prefers_directory_then_project_name(tmp_path):
    scaffold.create(tmp_path / "dir-a", "alpha")
    workspace.write(tmp_path, "lab", ["dir-a"])
    ws = workspace.load(tmp_path)
    assert ws.get("dir-a").name == "alpha"
    assert ws.get("alpha").path.name == "dir-a"


# ---------------------------------------------------------------- portability

def test_registry_falls_back_when_the_project_is_read_only(tmp_path):
    """A read-only mount must not stop the viewer from reading records."""
    import os
    from mi import registry

    root = tmp_path / "ro"
    root.mkdir()
    locked = root / ".mi"
    locked.mkdir()
    locked.chmod(0o500)          # not writable -> WAL cannot be created
    try:
        db = registry.connect(locked / "index.sqlite")
        db.execute("SELECT 1")
    finally:
        locked.chmod(0o755)


def test_container_files_exist_and_reference_the_example():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert (root / "Dockerfile").is_file()
    compose = (root / "docker-compose.yml").read_text()
    assert "examples/workspace" in compose
    assert (root / "docker-compose.rw.yml").read_text().count("--allow-write") == 1


def test_cli_has_no_duplicate_command_functions():
    """Regression: cli.py once defined four commands twice, so the stale copy won."""
    import ast
    from pathlib import Path
    source = (Path(__file__).resolve().parent.parent / "mi" / "cli.py").read_text()
    names = [n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
    duplicates = {n for n in names if names.count(n) > 1}
    assert not duplicates, duplicates


def test_overview_assembles_the_home_screen(tmp_path):
    from mi.server.http import App
    root = Path(__file__).resolve().parent.parent / "examples" / "screening"
    app = App(roots=[root], allow_write=False)
    try:
        data = app.overview()
        assert data["project"] == "screening"
        assert data["records"] >= 5
        assert {"dG_H", "dG_OH"} & {m["name"] for m in data["metric_names"]}
        assert data["stages"], "stages should be listed for the start-here card"
        assert data["writable"] is False
        assert data["agent"]["connected"] is False
        assert isinstance(data["recent_records"], list)
        assert set(data["proposals"]) >= {"total", "pending", "items"}
        assert set(data["jobs"]) >= {"total", "running", "items"}
    finally:
        app.queue.stop()


def test_overview_works_on_an_empty_project(tmp_path):
    scaffold.create(tmp_path / "fresh", "fresh")
    from mi.server.http import App
    app = App(roots=[tmp_path / "fresh"], allow_write=True)
    try:
        data = app.overview()
        assert data["records"] == 0
        assert data["metric_names"] == []
        assert data["recent_records"] == []
        assert data["proposals"]["total"] == 0
    finally:
        app.queue.stop()


def test_web_ui_has_no_duplicate_ids():
    """A duplicated id makes querySelector pick the wrong element silently.

    The home screen had <section aria-labelledby="home-recent"> and
    <ul id="home-recent">; the script then wrote into the section and erased its
    own heading. It renders as a blank card, with no error anywhere.
    """
    import re
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "mi" / "web" / "index.html").read_text()
    ids = re.findall(r'id="([^"]+)"', html)
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    assert not duplicates, duplicates


def test_web_ui_references_only_ids_that_exist():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "mi" / "web"
    html = (root / "index.html").read_text()
    js = (root / "app.js").read_text()
    ids = set(re.findall(r'id="([^"]+)"', html))
    used = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', js))
    missing = sorted(used - ids)
    assert not missing, missing


def test_web_ui_labels_point_at_real_elements():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "mi" / "web"
    html = (root / "index.html").read_text()
    ids = set(re.findall(r'id="([^"]+)"', html))
    labelled = set(re.findall(r'aria-labelledby="([^"]+)"', html))
    assert labelled <= ids, sorted(labelled - ids)


# ------------------------------------------------------------ `mi workspace`

def _cli(argv):
    """Run the CLI in-process so a failing command is a return code, not a fork."""
    from mi import cli
    return cli.main(argv)


def test_workspace_cli_init_writes_file_and_autodetects_members(tmp_path):
    for name in ("alpha", "beta"):
        scaffold.create(tmp_path / name, name)
    assert _cli(["workspace", "init", str(tmp_path), "--name", "lab"]) == 0
    ws = workspace.load(tmp_path)
    assert ws.name == "lab"
    # members were discovered from the mi.toml files present, not hand-listed
    assert [m.path.name for m in ws.members] == ["alpha", "beta"]


def test_workspace_cli_init_refuses_to_clobber_without_force(tmp_path, capsys):
    scaffold.create(tmp_path / "alpha", "alpha")
    assert _cli(["workspace", "init", str(tmp_path), "--name", "one"]) == 0
    assert _cli(["workspace", "init", str(tmp_path), "--name", "two"]) == 1
    assert workspace.load(tmp_path).name == "one"
    assert _cli(["workspace", "init", str(tmp_path), "--name", "two", "--force"]) == 0
    assert workspace.load(tmp_path).name == "two"


def test_workspace_cli_init_without_name_is_a_usage_error(tmp_path):
    assert _cli(["workspace", "init", str(tmp_path)]) == 2


def test_workspace_cli_add_and_remove(tmp_path):
    for name in ("alpha", "beta"):
        scaffold.create(tmp_path / name, name)
    workspace.write(tmp_path, "lab", ["alpha"])
    assert _cli(["workspace", "add", "beta", str(tmp_path)]) == 0
    assert [m.path.name for m in workspace.load(tmp_path).members] == ["alpha", "beta"]
    assert _cli(["workspace", "remove", "beta", str(tmp_path)]) == 0
    assert [m.path.name for m in workspace.load(tmp_path).members] == ["alpha"]


def test_workspace_cli_add_rejects_a_project_that_does_not_exist(tmp_path):
    scaffold.create(tmp_path / "alpha", "alpha")
    workspace.write(tmp_path, "lab", ["alpha"])
    assert _cli(["workspace", "add", "ghost", str(tmp_path)]) == 1
    assert [m.path.name for m in workspace.load(tmp_path).members] == ["alpha"]


def test_workspace_cli_add_does_not_confuse_two_projects_with_one_name(tmp_path):
    """Two directories may both declare project name "same"; the second is refused."""
    scaffold.create(tmp_path / "one", "same")
    scaffold.create(tmp_path / "two", "same")
    workspace.write(tmp_path, "lab", ["one"])
    assert _cli(["workspace", "add", "two", str(tmp_path)]) == 1
    assert _cli(["workspace", "add", "one", str(tmp_path)]) == 1  # already a member


def test_workspace_cli_keeps_the_legacy_bare_path_usage(tmp_path, capsys):
    """`mi workspace <dir>` predates the sub-actions and must still list."""
    scaffold.create(tmp_path / "alpha", "alpha")
    workspace.write(tmp_path, "lab", ["alpha"])
    assert _cli(["workspace", str(tmp_path)]) == 0
    assert "lab" in capsys.readouterr().out
