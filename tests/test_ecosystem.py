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
    assert {m.name for m in ws.members} == {"HER", "permeation", "plating"}
    assert all(m.ok for m in ws.members)
