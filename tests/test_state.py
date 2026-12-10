"""The remembered workspace.

A restart used to drop every root opened at runtime. Persisting the active path
is enough to come back, but it must never be able to break the server, and the
test suite must never write the developer's real state file.
"""

from pathlib import Path

import pytest

from mi import scaffold
from mi.server import state
from mi.server.http import App, restore_last_workspace


@pytest.fixture(autouse=True)
def _state_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setattr(state, "CONFIG_DIR", cfg)
    yield cfg


def _project(root: Path, name: str) -> Path:
    scaffold.create(root, name)
    return root


def test_save_and_load_round_trip(tmp_path):
    a, b = _project(tmp_path / "a", "a"), _project(tmp_path / "b", "b")
    state.save(str(b), [str(a), str(b)])
    data = state.load()
    assert data["active"] == str(b)
    assert data["roots"] == [str(a), str(b)]
    assert state.remembered() == b


def test_remembered_ignores_a_path_that_is_gone(tmp_path):
    state.save(str(tmp_path / "vanished"), [])
    assert state.remembered() is None


def test_missing_or_corrupt_state_is_not_an_error(tmp_path):
    assert state.load() == {}
    assert state.remembered() is None
    state.path().write_text("{not json")
    assert state.load() == {}
    state.save(str(tmp_path), [str(tmp_path)])      # still writes
    assert state.load()["active"] == str(tmp_path)


def test_activating_a_root_remembers_it(tmp_path):
    a, b = _project(tmp_path / "a", "a"), _project(tmp_path / "b", "b")
    app = App(roots=[a, b], allow_write=True)
    try:
        app.activate_workspace("b")
        assert state.load()["active"] == str(b)
        assert str(b) in state.load()["roots"]
    finally:
        app.queue.stop()


def test_restore_makes_the_remembered_root_active(tmp_path):
    a, b = _project(tmp_path / "a", "a"), _project(tmp_path / "b", "b")
    state.save(str(b), [str(b)], given=[str(a)])

    app = App(roots=[a], allow_write=False)
    try:
        restore_last_workspace(app, [str(a)])
        assert app.spaces.active.path == b
        # The -w root is still available, not replaced.
        assert {r.path for r in app.spaces.all()} == {a, b}
    finally:
        app.queue.stop()


def test_restore_does_nothing_when_the_path_is_gone(tmp_path):
    a = _project(tmp_path / "a", "a")
    state.save(str(tmp_path / "gone"), [], given=[str(a)])
    app = App(roots=[a], allow_write=False)
    try:
        restore_last_workspace(app, [str(a)])
        assert app.spaces.active.path == a
    finally:
        app.queue.stop()


def test_restore_is_skipped_for_a_different_invocation(tmp_path):
    """`mi serve -w /tmp/x` must not inherit the resident service's workspace."""
    a, b = _project(tmp_path / "a", "a"), _project(tmp_path / "b", "b")
    state.save(str(b), [str(b)], given=["/somewhere/else"])
    app = App(roots=[a], allow_write=False)
    try:
        restore_last_workspace(app, [str(a)])
        assert app.spaces.active.path == a
    finally:
        app.queue.stop()
