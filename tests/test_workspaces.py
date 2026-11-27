"""Switching between roots is a security boundary, not a convenience."""

import pytest

from mi import manifest, scaffold, workspace
from mi.server import workspaces


@pytest.fixture()
def two_roots(tmp_path):
    for name in ("lab-a", "lab-b"):
        for proj in ("one", "two"):
            scaffold.create(tmp_path / name / proj, f"{name}-{proj}")
        workspace.write(tmp_path / name, name, ["one", "two"])
    return tmp_path


def test_roots_load_and_first_is_active(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a", two_roots / "lab-b"])
    assert spaces.active_id == "lab-a"
    assert [r.id for r in spaces.all()] == ["lab-a", "lab-b"]
    assert [m["name"] for m in spaces.active.members] == ["lab-a-one", "lab-a-two"]


def test_activate_switches_projects(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a", two_roots / "lab-b"])
    spaces.activate("lab-b")
    assert spaces.active_id == "lab-b"
    assert [m["name"] for m in spaces.active.members] == ["lab-b-one", "lab-b-two"]


def test_activate_unknown_root_is_refused(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a"])
    with pytest.raises(workspaces.WorkspaceError, match="unknown workspace"):
        spaces.activate("nope")


def test_single_project_root_works(tmp_path):
    scaffold.create(tmp_path / "solo", "solo")
    spaces = workspaces.Workspaces([tmp_path / "solo"])
    assert spaces.active.members[0]["name"] == "solo"
    assert spaces.project("", "solo").name == "solo"


def test_project_resolution_is_scoped_to_the_active_root(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a", two_roots / "lab-b"])
    with pytest.raises(workspaces.WorkspaceError):
        # lab-b-one is not in lab-a, which is active
        spaces.project(spaces.active_id, "lab-b-one")
    spaces.activate("lab-b")
    assert spaces.project("lab-b", "lab-b-one").name == "lab-b-one"


def test_open_adds_a_root(two_roots, tmp_path):
    spaces = workspaces.Workspaces([two_roots / "lab-a"])
    extra = tmp_path / "extra"
    scaffold.create(extra, "extra")
    root = spaces.open(extra)
    assert root.ok
    assert "extra" in [r.id for r in spaces.all()]


def test_open_refuses_a_directory_that_is_not_a_project(two_roots, tmp_path):
    spaces = workspaces.Workspaces([two_roots / "lab-a"])
    junk = tmp_path / "junk"
    junk.mkdir()
    with pytest.raises(workspaces.WorkspaceError):
        spaces.open(junk)


def test_duplicate_directory_names_get_distinct_ids(tmp_path):
    for parent in ("x", "y"):
        scaffold.create(tmp_path / parent / "same", f"{parent}-proj")
    spaces = workspaces.Workspaces([tmp_path / "x" / "same", tmp_path / "y" / "same"])
    assert len({r.id for r in spaces.all()}) == 2


def test_reopen_picks_up_new_members(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a"])
    scaffold.create(two_roots / "lab-a" / "three", "lab-a-three")
    workspace.add_member(two_roots / "lab-a", "three")
    spaces.reopen("lab-a")
    assert "lab-a-three" in [m["name"] for m in spaces.active.members]


def test_as_dict_marks_the_active_root(two_roots):
    spaces = workspaces.Workspaces([two_roots / "lab-a", two_roots / "lab-b"])
    spaces.activate("lab-b")
    payload = spaces.as_dict()
    assert payload["active"] == "lab-b"
    assert [r["id"] for r in payload["roots"] if r["active"]] == ["lab-b"]


def test_server_activation_endpoint(two_roots):
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a", two_roots / "lab-b"], allow_write=True)
    try:
        result = app.activate_workspace("lab-b")
        assert result["active"] == "lab-b"
        assert app.active_root.id == "lab-b"
        assert app.status()["workspace"] == "lab-b"
    finally:
        app.queue.stop()


def test_server_refuses_activation_of_unknown_root(two_roots):
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a"], allow_write=True)
    try:
        with pytest.raises(workspaces.WorkspaceError):
            app.activate_workspace("ghost")
    finally:
        app.queue.stop()


def test_server_open_requires_write(two_roots, tmp_path):
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a"], allow_write=False)
    try:
        assert "read-only" in app.open_workspace({"path": str(tmp_path)})["error"]
    finally:
        app.queue.stop()
