"""Three notifications, and nothing else.

The value of a notifier is inversely proportional to how often it fires. These
tests pin the contract: only the three kinds, no config means silence, and a
failing webhook must not raise into the server.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mi.server import notify


@pytest.fixture()
def webhook(monkeypatch):
    """A local HTTP server that records what was posted to it."""
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            try:
                received.append(json.loads(body))
            except json.JSONDecodeError:
                received.append({"raw": body.decode(errors="replace")})
            self.send_response(204)
            self.end_headers()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}/hook", received
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_no_config_means_disabled(tmp_path):
    n = notify.Notifier.from_config(tmp_path / "missing.json")
    assert n.enabled is False
    assert n.notify("alert", text="x")["sent"] == []


def test_config_is_read(tmp_path):
    path = tmp_path / "notifications.json"
    path.write_text(json.dumps({"webhooks": [
        {"url": "https://example.com/a", "kind": "slack"},
        {"url": ""},   # ignored
    ]}))
    n = notify.Notifier.from_config(path)
    assert n.enabled and len(n.targets) == 1
    assert n.targets[0].kind == "slack"


def test_broken_config_is_an_error(tmp_path):
    path = tmp_path / "notifications.json"
    path.write_text("{not json")
    with pytest.raises(notify.NotifyError):
        notify.Notifier.from_config(path)


def test_only_known_kinds_are_accepted(webhook):
    url, _ = webhook
    n = notify.Notifier(targets=[notify.Target(url)])
    with pytest.raises(notify.NotifyError, match="unknown notification kind"):
        n.notify("some.random.event")


def test_the_three_kinds_exist():
    assert set(notify.KINDS) == {"approval.waiting", "alert", "cycle.completed"}


def test_posts_a_generic_payload(webhook):
    url, received = webhook
    n = notify.Notifier(targets=[notify.Target(url)])
    result = n.notify("alert", text="job failed", fields={"id": "job-1"})
    assert result["sent"]
    assert received and received[0]["kind"] == "alert"
    assert received[0]["fields"]["id"] == "job-1"


def test_slack_and_discord_shapes(webhook):
    url, received = webhook
    for kind in ("slack", "discord"):
        received.clear()
        n = notify.Notifier(targets=[notify.Target(url, kind=kind)])
        n.notify("cycle.completed", text="done")
        payload = received[0]
        key = "text" if kind == "slack" else "content"
        assert key in payload and "done" in payload[key]


def test_throttling_prevents_spam(webhook):
    url, received = webhook
    n = notify.Notifier(targets=[notify.Target(url)], min_interval=60)
    assert n.notify("alert")["sent"]
    second = n.notify("alert")
    assert second["sent"] == []
    assert second["skipped"][0]["reason"] == "throttled"


def test_different_kinds_are_throttled_separately(webhook):
    url, _ = webhook
    n = notify.Notifier(targets=[notify.Target(url)], min_interval=60)
    assert n.notify("alert")["sent"]
    assert n.notify("cycle.completed")["sent"], "a different kind is not the same event"


def test_a_target_can_subscribe_to_a_subset(webhook):
    url, received = webhook
    n = notify.Notifier(targets=[notify.Target(url, events=("alert",))])
    n.notify("cycle.completed")
    assert received == []
    n.notify("alert")
    assert received


def test_a_failing_webhook_does_not_raise():
    n = notify.Notifier(targets=[notify.Target("http://127.0.0.1:1/hook")], timeout=0.2)
    result = n.notify("alert")
    assert result["failed"], "the failure should be reported, not raised"


def test_dry_run_sends_nothing(webhook):
    url, received = webhook
    n = notify.Notifier(targets=[notify.Target(url)])
    result = n.notify("alert", dry_run=True)
    assert result["sent"] and received == []


def test_bus_events_map_to_the_three_kinds():
    assert notify.BUS_MAP["policy.blocked"] == notify.APPROVAL
    assert notify.BUS_MAP["job.anomaly"] == notify.ALERT
    assert notify.BUS_MAP["records.collected"] == notify.CYCLE


def test_listener_forwards_only_mapped_events(webhook):
    from mi.server.events import Bus

    url, received = webhook
    bus = Bus()
    notifier = notify.Notifier(targets=[notify.Target(url)], min_interval=0)
    stop = threading.Event()
    thread = threading.Thread(target=notify.listen, args=(bus, notifier), kwargs={"stop": stop},
                              daemon=True)
    thread.start()
    time.sleep(0.2)

    bus.publish("job.log", id="ignored")
    bus.publish("job.anomaly", id="job-7", anomaly="suspicious", detail="dG_H=-8.85")
    time.sleep(0.6)
    stop.set()

    assert any(p.get("kind") == "alert" for p in received)
    assert not any("ignored" in json.dumps(p) for p in received)
