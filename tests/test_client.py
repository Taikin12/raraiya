"""The CLI's server client, tested against a real in-process server.

Spin up the actual HTTP server on an ephemeral port and drive it through
mi.client. That exercises the wire format, not a mock of it.
"""

import threading
import time

import pytest

from mi import manifest, scaffold, workspace
from mi.client import Client, ServerError
from mi.server.http import App, make_handler


@pytest.fixture()
def server(tmp_path):
    from http.server import ThreadingHTTPServer

    scaffold.create(tmp_path / "one", "one")
    workspace.write(tmp_path, "lab", ["one"])
    app = App(roots=[tmp_path], allow_write=True, actor="tester")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{port}"), app
    finally:
        httpd.shutdown()
        app.queue.stop()
        httpd.server_close()


def test_status_roundtrip(server):
    client, _app = server
    data = client.status()
    assert data["workspace"] == "lab"
    assert data["project"] == "one"


def test_alive_and_dead():
    assert Client("http://127.0.0.1:1").alive() is False
    with pytest.raises(ServerError):
        Client("http://127.0.0.1:1").status()


def test_files_list_read_write(server):
    client, _app = server
    listing = client.tree()
    names = [e["name"] for e in listing["entries"]]
    assert "mi.toml" in names

    text = client.read("mi.toml")["text"]
    assert "[project]" in text

    result = client.write("NOTES.md", "hello\n")
    assert result["size"] == 6
    assert client.read("NOTES.md")["text"] == "hello\n"


def test_write_with_stale_sha_is_refused(server):
    client, _app = server
    first = client.write("a.txt", "one\n")
    with pytest.raises(ServerError):
        client.write("a.txt", "two\n", sha256="0" * 64)
    client.write("a.txt", "two\n", sha256=first["sha256"])


def test_escape_attempt_is_refused(server):
    client, _app = server
    with pytest.raises(ServerError):
        client.read("../../etc/passwd")


def test_jobs_submit_and_list(server):
    client, app = server
    job = client.submit("run", project="one")
    assert job["stage"] == "run"
    deadline = time.time() + 5
    while time.time() < deadline:
        jobs = client.jobs()
        if jobs and jobs[0]["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert any(j["id"] == job["id"] for j in client.jobs())


def test_read_only_server_refuses_writes(tmp_path):
    from http.server import ThreadingHTTPServer
    scaffold.create(tmp_path / "one", "one")
    app = App(roots=[tmp_path], allow_write=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = Client(f"http://127.0.0.1:{port}")
        with pytest.raises(ServerError, match="read-only"):
            client.write("x.txt", "y")
    finally:
        httpd.shutdown()
        app.queue.stop()
        httpd.server_close()


def test_chat_without_agent_explains_itself(server):
    client, _app = server
    status = client.chat_status()
    assert status["connected"] is False
    reply = client.chat("hello")
    assert "未接続" in reply["error"]


def test_settings_roundtrip(server):
    client, _app = server
    view = client.settings()
    assert view["project"]["name"] == "one"
    assert "run" in view["stages"]


def test_events_stream_jobs(server):
    client, _app = server
    kinds = []
    thread_result = {}

    def reader():
        try:
            for event in client.events():
                kinds.append(event.get("kind"))
                if event.get("kind") == "job.finished":
                    break
        except Exception as exc:  # noqa: BLE001
            thread_result["error"] = str(exc)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(0.3)
    client.submit("run", project="one")
    thread.join(timeout=10)
    assert "job.submitted" in kinds
    assert "job.finished" in kinds
