"""Closing the loop: an approved proposal becomes a job, and a plan a note."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from mi import proposal as proposal_mod
from mi import scaffold
from mi.cli import main
from mi.client import Client, ServerError
from mi.plugin import Plugin
from mi.server.http import App, make_handler


LOOPY_PLUGIN = '''\
from mi.plugin import Plugin


class Loopy(Plugin):
    name = "loopy"

    def run_spec(self, params):
        return {"stage": "run", "params": {"x": params.get("x", 0)}}


PLUGIN = Loopy()
'''

LOOPY_MANIFEST = '''\
[project]
name = "loopy"
plugin = "loopy"

[stages.run]
cmd = "true"
'''


def _make_loopy(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugins").mkdir(exist_ok=True)
    (root / "plugins" / "loopy.py").write_text(LOOPY_PLUGIN)
    (root / "mi.toml").write_text(LOOPY_MANIFEST)
    return root


def _write_proposal(root: Path, *, status: str = "approved") -> proposal_mod.Proposal:
    proposal = proposal_mod.Proposal(
        project=root.name,
        id="p1",
        title="x = 1 を試す",
        params={"x": 1},
        status=status,
    )
    proposal_mod.write(root, proposal)
    return proposal


@contextmanager
def _serve(root: Path, *, allow_write: bool = True):
    app = App(roots=[root], allow_write=allow_write, actor="tester")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{httpd.server_address[1]}"), app
    finally:
        httpd.shutdown()
        app.queue.stop()
        httpd.server_close()


def _wait_terminal(app: App, job_id: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = app.queue.get(job_id)
        if job is not None and job.status in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


@pytest.fixture()
def loopy(tmp_path, monkeypatch):
    root = _make_loopy(tmp_path / "loopy")
    _write_proposal(root)
    monkeypatch.setenv("MI_PLUGIN_PATH", str(root / "plugins"))
    return root


def test_default_run_spec_is_none():
    assert Plugin().run_spec({"x": 1}) is None


def test_get_run_plan_shapes(loopy):
    with _serve(loopy) as (client, _app):
        items = client.get("/api/proposals")
        assert items[0]["runnable"] is True

        data = client.get("/api/proposals/p1/run")
        assert data["ok"] is True
        assert data["stage"] == "run"
        assert data["params"] == {"x": 1}
        assert isinstance(data["estimate_min"], (int, float))
        assert data["allowed"] is True
        assert "reason" in data


def test_post_run_submits_and_flips_status(loopy):
    with _serve(loopy) as (client, app):
        data = client.post("/api/proposals/p1/run", {})
        assert data["job"]["stage"] == "run"
        assert data["job"]["params"] == {"x": 1}
        assert data["proposal"]["id"] == "p1"
        assert data["proposal"]["status"] == "running"

        _wait_terminal(app, data["job"]["id"])
        assert proposal_mod.load(loopy, "p1").status == "running"


def test_unknown_proposal_is_404(loopy):
    with _serve(loopy) as (client, _app):
        with pytest.raises(ServerError) as exc:
            client.get("/api/proposals/nope/run")
        assert exc.value.status == 404


def test_no_run_spec_is_422_and_not_runnable(tmp_path):
    root = tmp_path / "plain"
    scaffold.create(root, "plain")
    _write_proposal(root, status="approved")
    with _serve(root) as (client, _app):
        items = client.get("/api/proposals")
        assert items[0]["runnable"] is False
        with pytest.raises(ServerError) as exc:
            client.get("/api/proposals/p1/run")
        assert exc.value.status == 422


def test_post_on_read_only_is_403(loopy):
    with _serve(loopy, allow_write=False) as (client, _app):
        with pytest.raises(ServerError) as exc:
            client.post("/api/proposals/p1/run", {})
        assert exc.value.status == 403


def test_cli_proposals_run(loopy):
    assert main(["-C", str(loopy), "proposals", "--run", "p1"]) == 0
    assert proposal_mod.load(loopy, "p1").status == "running"


def test_cli_proposals_run_without_run_spec(tmp_path, capsys):
    root = tmp_path / "plain"
    scaffold.create(root, "plain")
    _write_proposal(root, status="approved")
    assert main(["-C", str(root), "proposals", "--run", "p1"]) == 1
    assert "このプロジェクトは提案から実行する方法を定義していません" in capsys.readouterr().err
    assert proposal_mod.load(root, "p1").status == "approved"
