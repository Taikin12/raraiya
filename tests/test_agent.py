"""The embedded agent, tested against a scripted child process.

No model, no API key, no Node: tests/fixtures/fake_pi.py speaks the same JSONL
protocol, so the supervisor (correlation, streaming, blocking approval, exit) is
verified directly. That is the part that breaks silently otherwise.
"""

import sys
import threading
import time
from pathlib import Path

import pytest

from mi.server.agent import RpcAgent
from mi.server.events import Bus

FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_pi.py"
COMMAND = f"{sys.executable} {FAKE}"


@pytest.fixture()
def agent(tmp_path):
    bus = Bus()
    instance = RpcAgent(COMMAND, tmp_path, bus=bus, timeout=10)
    yield instance, bus
    instance.close()


def collect(bus, kinds, *, count, timeout=5.0, last_id=0):
    """Collect events of the given kinds until ``count`` arrive.

    ``last_id`` controls replay: 0 replays the whole history, which is what a
    reconnecting client does. Pass the last seen id to only see what is new.
    """
    got = []
    deadline = time.time() + timeout
    with bus.subscribe(last_id=last_id) as sub:
        while len(got) < count and time.time() < deadline:
            try:
                event = next(sub)
            except StopIteration:
                break
            if event.kind in kinds:
                got.append(event)
    return got


def test_prompt_streams_text(agent):
    instance, bus = agent
    result = instance.prompt("hello")
    assert result["ok"] is True
    events = collect(bus, {"chat.delta", "chat.done"}, count=3)
    text = "".join(e.payload["text"] for e in events if e.kind == "chat.delta")
    assert "echo: hello" in text
    assert any(e.kind == "chat.done" for e in events)


def test_status_follows_the_process(agent):
    instance, _bus = agent
    assert instance.status()["connected"] is False
    instance.prompt("hi")
    assert instance.status()["connected"] is True


def test_approval_blocks_until_answered(agent):
    instance, bus = agent
    instance.prompt("please approve this")

    approvals = collect(bus, {"chat.approval"}, count=1)
    assert approvals, "expected an approval request"
    request = approvals[0].payload
    assert request["method"] == "confirm"
    assert "13 minutes" in request["message"]

    seen = bus.last_id
    assert instance.answer(request["id"], confirmed=True) is True
    after = collect(bus, {"chat.delta"}, count=1, last_id=seen)
    text = "".join(e.payload["text"] for e in after)
    assert "[approved]" in text


def test_approval_can_be_declined(agent):
    instance, bus = agent
    instance.prompt("please approve this")
    request = collect(bus, {"chat.approval"}, count=1)[0].payload
    seen = bus.last_id
    assert instance.answer(request["id"], confirmed=False) is True
    after = "".join(e.payload["text"] for e in collect(bus, {"chat.delta"}, count=1, last_id=seen))
    assert "[declined]" in after


def test_answering_an_unknown_request_is_harmless(agent):
    instance, _bus = agent
    assert instance.answer("nope", confirmed=True) is False


def test_abort_is_acknowledged(agent):
    instance, _bus = agent
    instance.prompt("hi")
    assert instance.abort().get("success") is True


def test_missing_command_is_reported_not_raised_on_construction(tmp_path):
    instance = RpcAgent("definitely-not-a-real-agent-binary-xyz", tmp_path)
    result = instance.prompt("hi")
    assert result["ok"] is False
    assert "not found" in result["error"]
    assert instance.status()["connected"] is False


def test_child_exit_is_reported(tmp_path):
    bus = Bus()
    instance = RpcAgent(f"{sys.executable} -c 'import sys; sys.exit(3)'", tmp_path, bus=bus, timeout=5)
    try:
        result = instance.prompt("hi")
        assert result["ok"] is False
        events = collect(bus, {"agent.exited"}, count=1)
        assert events and events[0].payload["code"] == 3
    finally:
        instance.close()


def test_agent_events_reach_the_server_bus(tmp_path):
    """The whole point: browser sees chat without a second streaming mechanism."""
    from mi.server.http import App
    bus_holder = {}
    app = App(roots=[tmp_path], allow_write=True)
    try:
        agent = RpcAgent(COMMAND, tmp_path, bus=app.bus, timeout=10)
        app.agent = agent
        started = app.chat({"message": "hello"})
        assert started["ok"] is True
        events = collect(app.bus, {"chat.delta"}, count=2)
        assert "".join(e.payload["text"] for e in events)
    finally:
        app.queue.stop()


# ---------------------------------------------------------------- new commands


def test_state_round_trips(agent):
    instance, _bus = agent
    data = instance.state()
    assert data["model"]["id"] == "fake-model-1"
    assert data["sessionId"] == "fake-session-id"


def test_messages_round_trips(agent):
    instance, _bus = agent
    msgs = instance.messages()
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user"
    assert msgs[1]["role"] == "assistant"


def test_models_round_trips(agent):
    instance, _bus = agent
    models = instance.models()
    assert len(models) == 2
    assert models[0]["id"] == "fake-model-1"


def test_set_model_round_trips(agent):
    instance, _bus = agent
    result = instance.set_model("fake-provider", "fake-model-2")
    assert result["id"] == "fake-model-2"


def test_session_stats_round_trips(agent):
    instance, _bus = agent
    stats = instance.session_stats()
    assert stats["tokens"]["total"] == 150
    assert stats["cost"] == 0.01


def test_new_session_round_trips(agent):
    instance, _bus = agent
    result = instance.new_session()
    assert result["cancelled"] is False


def test_switch_session_round_trips(agent):
    instance, _bus = agent
    result = instance.switch_session("/tmp/other.jsonl")
    assert result["cancelled"] is False


def test_set_session_name_round_trips(agent):
    instance, _bus = agent
    result = instance.set_session_name("my-session")
    assert isinstance(result, dict)


def test_status_does_not_spawn_process(agent):
    instance, _bus = agent
    # Before any command, _proc is None.
    assert instance._proc is None
    status = instance.status()
    # status() must not have spawned the process.
    assert instance._proc is None
    assert status["connected"] is False
    assert status["model"] is None
    assert status["session"] is None


def test_status_reports_model_and_session_when_running(agent):
    instance, _bus = agent
    # Spawn the process with a prompt.
    instance.prompt("hi")
    status = instance.status()
    assert status["connected"] is True
    assert status["model"]["id"] == "fake-model-1"
    assert status["session"]["id"] == "fake-session-id"


def test_length_stop_reason_publishes_chat_stop(agent):
    instance, bus = agent
    instance.prompt("please truncate this")
    events = collect(bus, {"chat.stop"}, count=1, timeout=5.0)
    assert len(events) == 1
    assert events[0].payload["reason"] == "length"


def test_normal_stop_reason_publishes_chat_stop(agent):
    instance, bus = agent
    instance.prompt("hello")
    events = collect(bus, {"chat.stop"}, count=1, timeout=5.0)
    assert len(events) == 1
    assert events[0].payload["reason"] == "stop"
