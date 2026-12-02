"""Opt-in external storage.

A project may keep its directories on a mounted volume. The failure that costs
money is a missing mount: the directory still exists on the root disk, so writes
succeed and fill it. ``require_mount`` turns that into a refusal.
"""

from pathlib import Path

import pytest

from mi import manifest, scaffold, storage


def _project(tmp_path: Path, *, native: str = "native", require: bool = False) -> Path:
    root = tmp_path / "p"
    scaffold.create(root, "p")
    text = (root / "mi.toml").read_text()
    text = text.replace('native_dir = "native"', "")   # none by default in scaffold
    lines = text.replace(
        'result_dir = "runs"',
        f'result_dir = "runs"\nnative_dir = "{native}"' + ("\nrequire_mount = true" if require else ""),
    )
    (root / "mi.toml").write_text(lines)
    return root


def test_relative_dirs_are_resolved_inside_the_project(tmp_path):
    root = _project(tmp_path)
    project = manifest.load(root)
    data = storage.report(project)
    assert data["require_mount"] is False
    assert data["problems"] == []
    paths = {e["name"]: e["path"] for e in data["entries"]}
    assert paths["result_dir"] == str(root / "runs")
    assert paths["native_dir"] == str(root / "native")


def test_an_absolute_path_stays_absolute(tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    root = _project(tmp_path, native=str(outside))
    data = storage.report(manifest.load(root))
    native = next(e for e in data["entries"] if e["name"] == "native_dir")
    assert native["path"] == str(outside)
    assert native["exists"] is True


def test_require_mount_refuses_an_unmounted_directory(tmp_path):
    root = _project(tmp_path, native=str(tmp_path / "not-mounted"), require=True)
    project = manifest.load(root)
    data = storage.report(project)
    assert data["problems"], "an unmounted directory must be a problem"
    with pytest.raises(storage.StorageError):
        storage.ensure(project)


def test_require_mount_accepts_a_mount_point(tmp_path, monkeypatch):
    root = _project(tmp_path, native=str(tmp_path / "mnt" / "data"), require=True)
    project = manifest.load(root)
    monkeypatch.setattr(storage.os.path, "ismount", lambda p: True)
    data = storage.report(project)
    assert data["problems"] == []
    storage.ensure(project)


def test_local_projects_are_unaffected(tmp_path):
    """require_mount is off by default; an ordinary project never fails here."""
    root = _project(tmp_path)
    project = manifest.load(root)
    assert project.require_mount is False
    storage.ensure(project)      # must not raise


def test_cli_reports_and_sets_the_exit_code(tmp_path):
    from mi import cli

    ok_root = _project(tmp_path / "a")
    assert cli.main(["-C", str(ok_root), "storage"]) == 0

    bad_root = _project(tmp_path / "b", native=str(tmp_path / "b" / "gone"), require=True)
    assert cli.main(["-C", str(bad_root), "storage"]) == 1


def test_the_server_reports_storage_and_refuses_to_queue(tmp_path):
    from mi.server.http import App

    root = _project(tmp_path, native=str(tmp_path / "gone"), require=True)
    app = App(roots=[root], allow_write=True)
    try:
        data = app.storage()
        assert data["project"] == "p"
        assert data["problems"], "the API must expose the same verdict as the CLI"
        with pytest.raises(storage.StorageError):
            app.submit({"stage": "run"})
    finally:
        app.queue.stop()
