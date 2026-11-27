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


def test_any_directory_can_be_opened_as_files(tmp_path):
    """Like an editor: a folder without a manifest is still openable."""
    spaces = workspaces.Workspaces([tmp_path])
    bare = tmp_path / "plain"
    bare.mkdir()
    (bare / "notes.txt").write_text("x")
    root = spaces.open(bare)
    assert root.kind == "bare" and root.ok
    # a synthetic project keeps files/editor working
    project = spaces.project(root.id)
    assert project.root == bare.resolve()
    assert project.stages == {}


def test_open_can_require_a_manifest(tmp_path):
    spaces = workspaces.Workspaces([tmp_path])
    junk = tmp_path / "junk"
    junk.mkdir()
    with pytest.raises(workspaces.WorkspaceError):
        spaces.open(junk, require_manifest=True)


def test_nonexistent_directory_is_refused(tmp_path):
    spaces = workspaces.Workspaces([tmp_path])
    with pytest.raises(workspaces.WorkspaceError, match="not found"):
        spaces.open(tmp_path / "nope")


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
    from mi.server.http import ReadOnly
    app = App(roots=[two_roots / "lab-a"], allow_write=False)
    try:
        with pytest.raises(ReadOnly, match="read-only"):
            app.open_workspace({"path": str(tmp_path)})
    finally:
        app.queue.stop()


def test_bare_folder_serves_files_but_has_no_stages(tmp_path):
    from mi.server.http import App
    bare = tmp_path / "plain"
    bare.mkdir()
    (bare / "README.md").write_text("hello\n")
    app = App(roots=[bare], allow_write=True)
    try:
        root = app.active_root
        assert root.kind == "bare"
        status = app.status()
        assert status["stages"] == [] and status["records"] == 0
        assert [e["name"] for e in app.tree()["entries"]] == ["README.md"]
        assert app.file("", "README.md")["text"] == "hello\n"
    finally:
        app.queue.stop()


def test_browse_lists_directories_and_flags_manifests(tmp_path):
    from mi.server.http import App
    scaffold.create(tmp_path / "proj", "proj")
    workspace_root = tmp_path / "lab"
    scaffold.create(workspace_root / "one", "one")
    workspace.write(workspace_root, "lab", ["one"])
    app = App(roots=[tmp_path / "proj"], allow_write=True)
    try:
        listing = app.browse(str(tmp_path))
        by_name = {e["name"]: e for e in listing["entries"]}
        assert by_name["proj"]["manifest"] is True
        assert by_name["lab"]["workspace"] is True
    finally:
        app.queue.stop()


def test_browse_survives_an_unreadable_child(tmp_path):
    """One unreadable entry must not hide the whole directory."""
    from mi.server.http import App
    (tmp_path / "ok").mkdir()
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    blocked.chmod(0o000)
    app = App(roots=[tmp_path / "ok"], allow_write=True)
    try:
        names = [e["name"] for e in app.browse(str(tmp_path))["entries"]]
        assert "ok" in names
    finally:
        blocked.chmod(0o755)
        app.queue.stop()


def test_open_any_folder_then_switch_back(two_roots, tmp_path):
    from mi.server.http import App
    plain = tmp_path / "plain"
    plain.mkdir()
    app = App(roots=[two_roots / "lab-a"], allow_write=True)
    try:
        app.open_workspace({"path": str(plain)})
        app.activate_workspace("plain")
        assert app.active_root.kind == "bare"
        app.activate_workspace("lab-a")
        assert app.active_root.kind == "workspace"
    finally:
        app.queue.stop()


def test_actor_is_recorded_on_a_job(two_roots):
    from mi.server.http import App
    import time
    app = App(roots=[two_roots / "lab-a"], allow_write=True, actor="taikin")
    try:
        job = app.queue.submit("lab-a-one", "run", ["true"], {}, actor="naoko")
        assert job.actor == "naoko"
        assert job.as_dict()["actor"] == "naoko"
    finally:
        app.queue.stop()


def test_status_reports_the_server_actor(two_roots):
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a"], allow_write=True, actor="taikin")
    try:
        assert app.status()["actor"] == {"name": "taikin", "source": "explicit"}
    finally:
        app.queue.stop()


def test_note_author_defaults_to_the_actor(two_roots):
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a"], allow_write=True)
    try:
        note = app.create_note({"project": "lab-a-one", "title": "t", "body": "b"}, actor="sato")
        assert note["author"] == "sato"
    finally:
        app.queue.stop()


def test_proposal_records_who_decided(two_roots):
    from mi import proposal as P
    from mi.server.http import App
    app = App(roots=[two_roots / "lab-a"], allow_write=True)
    try:
        project = app.project("lab-a-one")
        prop = P.Proposal(project=project.name, id="p1", title="t", rationale="")
        P.write(project.root, prop)
        result = app.proposals_promote({"project": "lab-a-one", "id": "p1", "status": "approved"}, actor="suzuki")
        assert result["status"] == "approved"
        saved = P.load(project.root, "p1")
        assert saved.approved_by == "suzuki"
    finally:
        app.queue.stop()


def test_first_decision_is_kept(two_roots):
    """Re-approving after a rejection must not erase who said no first."""
    from mi import proposal as P
    project_root = two_roots / "lab-a" / "one"
    prop = P.Proposal(project="one", id="p2", title="t", rationale="")
    P.write(project_root, prop)
    P.set_status(project_root, "p2", "rejected", actor="sato")
    P.set_status(project_root, "p2", "approved", actor="taikin")
    assert P.load(project_root, "p2").approved_by == "sato"
