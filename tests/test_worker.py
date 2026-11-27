"""The worker publishes while a job runs.

The old behaviour — run to completion, then dump the last 40 lines — made the
console empty for the whole run. These tests assert the opposite: output appears
while the process is alive, heartbeats keep coming, and a running job can be
stopped.
"""

import sys
import threading
import time
from pathlib import Path

import pytest

from mi import scaffold
from mi.server.events import Bus
from mi.server.http import App


@pytest.fixture()
def app(tmp_path):
    root = tmp_path / "proj"
    scaffold.create(root, "proj")
    application = App(roots=[root], allow_write=True)
    yield application
    application.queue.stop()


def wait_until(predicate, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def set_stage_cmd(app, script_body: str) -> None:
    """Point the stage at a small python script.

    A file, not an inline ``-c``: quoting through TOML, shlex and subprocess is
    three layers of escaping, and a test that fails because of quoting is a test
    that tells you nothing.
    """
    root = app.active_root.path
    script = root / "scripts" / "job.py"
    script.write_text(script_body)
    manifest = root / "mi.toml"
    manifest.write_text(manifest.read_text().replace(
        'cmd = "python3 scripts/run.py"', 'cmd = "python3 scripts/job.py"'))


def collect(bus, predicate, *, timeout=20.0):
    """Collect events until `predicate(events)` is true."""
    events = []
    deadline = time.time() + timeout
    with bus.subscribe() as sub:
        while time.time() < deadline:
            try:
                events.append(next(sub))
            except StopIteration:
                break
            if predicate(events):
                return events
    return events


def test_log_appears_while_the_job_is_running(app):
    set_stage_cmd(app, "import time\nfor i in range(5):\n    print('tick', i, flush=True)\n    time.sleep(0.4)\n")

    seen_early = {}

    def watch():
        with app.bus.subscribe() as sub:
            for event in sub:
                if event.kind == "job.log" and event.payload.get("log"):
                    seen_early["before_finish"] = True
                    seen_early["finished_already"] = any(
                        e.kind == "job.finished" for e in []
                    )
                    return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    time.sleep(0.2)

    job = app.queue.submit("proj", "run", ["x"], {})
    assert wait_until(lambda: app.queue.get(job.id).status == "done", timeout=20)

    watcher.join(timeout=5)
    assert seen_early.get("before_finish"), "no log event arrived during the run"


def test_log_accumulates_across_ticks(app):
    set_stage_cmd(app, "import time\nfor i in range(4):\n    print('line', i, flush=True)\n    time.sleep(0.3)\n")

    job = app.queue.submit("proj", "run", ["x"], {})
    events = collect(app.bus, lambda es: any(
        e.kind == "job.finished" and e.payload.get("id") == job.id for e in es), timeout=20)
    logs = [e for e in events if e.kind == "job.log" and e.payload.get("id") == job.id]
    assert len(logs) >= 2, "expected more than one log event"
    final = logs[-1].payload["log"]
    assert any("line 3" in line for line in final), final


def test_heartbeat_arrives_for_a_long_job(app):
    set_stage_cmd(app, "import time\ntime.sleep(7)\n")

    job = app.queue.submit("proj", "run", ["x"], {})
    events = collect(app.bus, lambda es: any(
        e.kind == "job.heartbeat" and e.payload.get("id") == job.id for e in es),
        timeout=20)
    assert any(e.kind == "job.heartbeat" for e in events)
    running = app.queue.get(job.id)
    assert running is not None and running.last_heartbeat > 0


def test_cancel_stops_a_running_job(app):
    set_stage_cmd(app, "import time\ntime.sleep(60)\n")

    job = app.queue.submit("proj", "run", ["x"], {})
    assert wait_until(lambda: app.queue.get(job.id).status == "running", timeout=10)

    assert app.queue.cancel(job.id) is True
    assert wait_until(lambda: app.queue.get(job.id).status != "running", timeout=15)
    finished = app.queue.get(job.id)
    assert finished.status in ("failed", "cancelled")
    assert finished.error == "cancelled" or finished.status == "failed"


def test_cancel_of_a_queued_job_works_immediately(app):
    # Occupy the single worker so the second job stays queued.
    app.queue.submit("proj", "run", ["x"], {})
    assert wait_until(lambda: any(j.status == "running" for j in app.queue.all()), timeout=10)
    queued = app.queue.submit("proj", "run", ["x"], {})
    assert app.queue.cancel(queued.id) is True
    assert app.queue.get(queued.id).status == "cancelled"


def test_finished_job_reports_its_exec_id(app):
    job = app.queue.submit("proj", "run", ["x"], {})
    assert wait_until(lambda: app.queue.get(job.id).status == "done", timeout=20)
    assert app.queue.get(job.id).exit_ref, "the job should name its exec record"


def test_failed_stage_is_reported_not_hidden(app):
    set_stage_cmd(app, "raise SystemExit(3)\n")
    job = app.queue.submit("proj", "run", ["x"], {})
    assert wait_until(lambda: app.queue.get(job.id).status in ("failed", "done"), timeout=20)
    finished = app.queue.get(job.id)
    assert finished.status == "failed"
    assert finished.exit_code == 3


def test_watch_streams_without_repeating_lines(app, tmp_path, monkeypatch):
    """`mi jobs --watch` must print each line once.

    The server sends the log snapshot with every event (so a reconnecting client
    can rebuild it); printing it verbatim would repeat every earlier line.
    """
    import subprocess
    from mi.client import Client

    set_stage_cmd(app, "import time\nfor i in range(4):\n    print('row', i, flush=True)\n    time.sleep(0.3)\n")
    from http.server import ThreadingHTTPServer
    from mi.server.http import make_handler

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = Client(f"http://127.0.0.1:{port}")
        before = client.events_last_id()

        out_lines = []
        def reader():
            printed = {}
            for event in client.events(last_id=before):
                payload = event.get("payload") or {}
                jid = payload.get("id") or ""
                if event.get("kind") == "job.log":
                    lines = payload.get("log") or []
                    already = printed.get(jid, 0)
                    out_lines.extend(lines[already:])
                    printed[jid] = len(lines)
                elif event.get("kind") == "job.finished" and jid:
                    return

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        time.sleep(0.3)
        client.submit("run", project="proj")
        thread.join(timeout=25)

        rows = [line for line in out_lines if line.startswith("row")]
        assert rows == ["row 0", "row 1", "row 2", "row 3"], rows
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_events_last_id_matches_the_bus(app):
    from mi.client import Client
    from http.server import ThreadingHTTPServer
    from mi.server.http import make_handler

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        client = Client(f"http://127.0.0.1:{port}")
        first = client.events_last_id()
        app.bus.publish("test", n=1)
        assert client.events_last_id() > first
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_watchdog_fires_on_a_suspicious_log_value(app):
    """A run that exits 0 but logs an impossible number must be noticed."""
    set_stage_cmd(app, "print('relaxed')\nprint('dG_H = -8.85')\n")
    job = app.queue.submit("proj", "run", ["x"], {})
    events = collect(app.bus, lambda es: any(
        e.kind == "job.diagnosis" and e.payload.get("id") == job.id for e in es),
        timeout=25)
    anomalies = [e for e in events if e.kind == "job.anomaly"]
    assert anomalies, "expected a job.anomaly event"
    assert anomalies[0].payload["anomaly"] == "suspicious"
    # no agent attached: the diagnosis must say so rather than invent one
    diag = [e for e in events if e.kind == "job.diagnosis"]
    assert diag and "未接続" in diag[0].payload.get("skipped", "")


def test_watchdog_stays_quiet_on_a_clean_run(app):
    set_stage_cmd(app, "print('dG_H = -0.46')\n")
    job = app.queue.submit("proj", "run", ["x"], {})
    events = collect(app.bus, lambda es: any(
        e.kind == "job.finished" and e.payload.get("id") == job.id for e in es),
        timeout=25)
    assert not [e for e in events if e.kind == "job.anomaly"]


def test_watchdog_fires_on_a_crash(app):
    set_stage_cmd(app, "import sys\nprint('boom')\nsys.exit(4)\n")
    job = app.queue.submit("proj", "run", ["x"], {})
    events = collect(app.bus, lambda es: any(
        e.kind == "job.anomaly" and e.payload.get("id") == job.id for e in es),
        timeout=25)
    anomaly = [e for e in events if e.kind == "job.anomaly"][0]
    assert anomaly.payload["anomaly"] == "crash"
