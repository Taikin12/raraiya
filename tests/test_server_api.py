"""The new API endpoints, tested against a real in-process server.

Mirrors test_client.py: spin up the actual HTTP server on an ephemeral port and
drive it through mi.client. The wire format is the contract.
"""

from __future__ import annotations

import csv
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from mi import manifest, scaffold, workspace
from mi.client import Client, ServerError
from mi.record import Metric, Record, write_record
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
        yield Client(f"http://127.0.0.1:{port}"), app, tmp_path
    finally:
        httpd.shutdown()
        app.queue.stop()
        httpd.server_close()


@pytest.fixture()
def readonly_server(tmp_path):
    from http.server import ThreadingHTTPServer

    scaffold.create(tmp_path / "one", "one")
    app = App(roots=[tmp_path], allow_write=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{port}"), app, tmp_path
    finally:
        httpd.shutdown()
        app.queue.stop()
        httpd.server_close()


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


# ---------------------------------------------------------------- plugins / nodes


def test_plugins_returns_list_with_names(server):
    client, _app, _tmp = server
    data = client.get("/api/plugins")
    assert "plugins" in data
    names = [p["name"] for p in data["plugins"]]
    assert "generic" in names


def test_nodes_returns_registry_shape(server):
    client, _app, _tmp = server
    data = client.get("/api/nodes")
    assert "path" in data
    assert "default" in data
    assert "nodes" in data
    assert isinstance(data["nodes"], list)
    # "local" is always present.
    assert any(n["name"] == "local" for n in data["nodes"])


# ---------------------------------------------------------------- plan


def test_plan_expands_deps_and_estimates_without_executing(server):
    client, _app, tmp = server
    # The scaffolded project has a single stage "run".
    plan = client.get("/api/plan", stage="run", items="2")
    assert isinstance(plan, list)
    assert plan, "plan should return at least one entry"
    step = plan[0]
    assert step["stage"] == "run"
    assert "argv" in step
    assert "estimated_min" in step
    assert "allowed" in step
    assert "reason" in step
    assert "heavy" in step
    assert "needs_approval" in step
    # The plan endpoint must not execute anything: no execs/ directory.
    project_root = tmp / "one"
    assert not (project_root / "execs").exists(), "plan must not create execs/"


def test_plan_post_accepts_list(server):
    client, _app, _tmp = server
    plan = client.post("/api/plan", {"stage": ["run"], "items": 3})
    assert isinstance(plan, list)
    assert plan[0]["stage"] == "run"


def test_plan_unknown_stage_is_404(server):
    client, _app, _tmp = server
    with pytest.raises(ServerError) as exc:
        client.get("/api/plan", stage="nope")
    assert exc.value.status == 404


# ---------------------------------------------------------------- collect


def test_collect_rebuilds_index_after_manual_result(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    # Write a result.json by hand, then collect should pick it up.
    record = Record(
        project="one",
        record="run/manual",
        stage="run",
        params={"label": "manual"},
        metrics=[Metric("x", 1.5, "unit")],
        exec_id="manual",
        env={"host": "test"},
    )
    target = project_root / "runs" / "run" / "manual" / "run__manual"
    write_record(target, record)

    result = client.post("/api/collect")
    assert result["project"] == "one"
    assert result["records"] >= 1


# ---------------------------------------------------------------- verify


def test_verify_returns_zero_errors_for_example(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    # Write a valid record so verify has something to check.
    record = Record(
        project="one",
        record="run/ok",
        stage="run",
        params={"label": "ok"},
        metrics=[Metric("x", 1.0, "unit")],
        exec_id="ok",
        env={"host": "test"},
    )
    target = project_root / "runs" / "run" / "ok" / "run__ok"
    write_record(target, record)

    result = client.get("/api/verify")
    assert result["checked"] >= 1
    assert result["errors"] == []
    assert isinstance(result["warnings"], list)


# ---------------------------------------------------------------- curate


def test_curate_writes_records_and_report(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    csv_path = _write_csv(
        project_root / "raw.csv",
        ["sample", "dG_H"],
        [["Ni", "-0.28"], ["NiCo", "-0.30"]],
    )
    # The source must be passed relative to the project root.
    result = client.post("/api/curate", {"source": "raw.csv", "stage": "curated"})
    assert result["records"] == 2
    assert result["rows_in"] == 2
    assert result["rows_out"] == 2
    assert "report" in result
    # The records must be visible via verify now.
    verify = client.get("/api/verify")
    assert verify["checked"] >= 2


def test_curate_refuses_to_escape_project_root(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    # Write a CSV outside the project root.
    outside = tmp / "outside.csv"
    _write_csv(outside, ["sample", "dG_H"], [["Ni", "-0.28"]])
    # Try to reach it via a relative path that escapes.
    with pytest.raises(ServerError) as exc:
        client.post("/api/curate", {"source": "../outside.csv"})
    assert exc.value.status == 400


def test_curate_dry_run_does_not_write(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    _write_csv(
        project_root / "raw.csv",
        ["sample", "dG_H"],
        [["Ni", "-0.28"]],
    )
    result = client.post("/api/curate", {"source": "raw.csv", "dry_run": True})
    assert "rows" in result
    assert "report" in result
    # No records should have been written.
    verify = client.get("/api/verify")
    assert verify["checked"] == 0


# ---------------------------------------------------------------- read-only


def test_read_only_refuses_collect(readonly_server):
    client, _app, _tmp = readonly_server
    with pytest.raises(ServerError) as exc:
        client.post("/api/collect")
    assert exc.value.status == 403
    assert "read-only" in str(exc.value).lower()


def test_read_only_refuses_curate(readonly_server):
    client, _app, tmp = readonly_server
    project_root = tmp / "one"
    _write_csv(
        project_root / "raw.csv",
        ["sample", "dG_H"],
        [["Ni", "-0.28"]],
    )
    with pytest.raises(ServerError) as exc:
        client.post("/api/curate", {"source": "raw.csv"})
    assert exc.value.status == 403
    assert "read-only" in str(exc.value).lower()


# ---------------------------------------------------------------- projects


def test_create_project_scaffold_inside_workspace_and_registers_member(server):
    client, app, tmp = server
    result = client.post("/api/projects", {"name": "two"})
    assert result["project"] == "two"
    assert (tmp / "two" / "mi.toml").is_file()
    # The new project must appear in the workspace members list.
    assert any(m["name"] == "two" for m in result["members"])
    # And it must be usable as a project right away.
    status = client.get("/api/status", project="two")
    assert status["project"] == "two"


def test_create_project_path_escape_is_400(server):
    client, _app, _tmp = server
    with pytest.raises(ServerError) as exc:
        client.post("/api/projects", {"name": "escape", "path": "../escape"})
    assert exc.value.status == 400


def test_create_project_duplicate_is_422(server):
    client, _app, _tmp = server
    # First create succeeds.
    client.post("/api/projects", {"name": "dup"})
    # Second create on the same path must fail.
    with pytest.raises(ServerError) as exc:
        client.post("/api/projects", {"name": "dup"})
    assert exc.value.status == 422


def test_create_project_read_only_is_403(readonly_server):
    client, _app, _tmp = readonly_server
    with pytest.raises(ServerError) as exc:
        client.post("/api/projects", {"name": "nope"})
    assert exc.value.status == 403
    assert "read-only" in str(exc.value).lower()


# ---------------------------------------------------------------- approve


def test_approve_heavy_stage_clears_needs_approval(server):
    client, app, tmp = server
    project_root = tmp / "one"
    # Patch the manifest to declare a heavy stage.
    manifest_path = project_root / "mi.toml"
    original = manifest_path.read_text()
    manifest_path.write_text(
        original
        + '\n[stages.heavy_dft]\n'
        + 'cmd = "echo ok"\n'
        + 'target = "local"\n'
        + 'heavy = true\n'
        + 'est_min_per_item = 200\n'
    )
    # The App caches the manifest; reopen so it picks up the new stage.
    app.reopen_workspace(app.active_root.id)
    # Before approval, plan reports needs_approval.
    plan_before = client.get("/api/plan", stage="heavy_dft")
    assert any(step["needs_approval"] for step in plan_before)
    # Approve it.
    result = client.post("/api/approve", {"stage": "heavy_dft"})
    assert result["approved"]
    assert result["approved"][0]["stage"] == "heavy_dft"
    # After approval, plan no longer needs it.
    plan_after = client.get("/api/plan", stage="heavy_dft")
    assert not any(step["needs_approval"] for step in plan_after)


# ---------------------------------------------------------------- propose


def _seed_records_with_x(project_root: Path, metric: str = "score", n: int = 6) -> None:
    """Write n records with a numeric `x` param so the generic plugin's default
    features() can encode them for the GP."""
    for i in range(n):
        record = Record(
            project="one",
            record=f"run/r{i}",
            stage="run",
            params={"x": float(i)},
            metrics=[Metric(metric, float((i - 2.5) ** 2))],
            exec_id=f"r{i}",
            env={"host": "test"},
        )
        target = project_root / "runs" / "run" / f"r{i}" / f"run__r{i}"
        write_record(target, record)


def test_propose_writes_files_and_returns_payload(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    _seed_records_with_x(project_root)
    client.post("/api/collect")
    result = client.post("/api/propose", {"n": 3})
    assert result["project"] == "one"
    assert result["metric"] == "score"
    assert result["observations"] == 6
    assert len(result["proposals"]) == 3
    assert len(result["written"]) == 3
    # The proposal files must exist on disk.
    for path in result["written"]:
        assert Path(path).is_file()


def test_propose_insufficient_data_is_422(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    # Only two records: the GP needs at least 5.
    _seed_records_with_x(project_root, n=2)
    client.post("/api/collect")
    with pytest.raises(ServerError) as exc:
        client.post("/api/propose")
    assert exc.value.status == 422


# ---------------------------------------------------------------- cite


def test_cite_unknown_key_returns_unresolved(server):
    client, _app, _tmp = server
    result = client.get("/api/cite", text="see {{cite:ABCDEFGH}}")
    assert result["unresolved"] == ["ABCDEFGH"]
    assert result["resolved"] == {}
    assert result["bibliography"] == []


def test_cite_resolves_from_populated_cache(server):
    client, _app, tmp = server
    project_root = tmp / "one"
    # Write a literature cache file at the project root (where load_cache looks).
    cache_dir = project_root / "literature"
    cache_dir.mkdir()
    cache_file = cache_dir / "zotero_cache.json"
    cache_file.write_text(json.dumps({
        "schema": "mi.literature/1",
        "items": {
            "ABCD1234": {
                "key": "ABCD1234",
                "title": "A real paper",
                "authors": ["Doe, J."],
                "year": "2024",
            }
        },
    }))
    result = client.get("/api/cite", text="see {{cite:ABCD1234}}")
    assert "ABCD1234" in result["resolved"]
    assert result["unresolved"] == []
    assert result["bibliography"]


# ---------------------------------------------------------------- agent config


@pytest.fixture()
def isolated_config(tmp_path, monkeypatch):
    """Keep agent config off the real ~/.mi-harness and ~/.pi/agent."""
    from mi import nodes as nodes_mod
    from mi import agentconfig as agentconfig_mod
    # CONFIG_DIR is a module-level constant, so patch it directly.
    new_config_dir = tmp_path / "mi-config"
    monkeypatch.setattr(nodes_mod, "CONFIG_DIR", new_config_dir)
    monkeypatch.setattr(agentconfig_mod, "CONFIG_DIR", new_config_dir)
    monkeypatch.setenv("MI_CONFIG_DIR", str(new_config_dir))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi-agent"))
    return tmp_path


def test_agent_get_returns_shape_without_key(server, isolated_config):
    client, _app, _tmp = server
    data = client.get("/api/agent")
    assert data["config"]["kind"] == "none"
    # The config should have has_key but not the actual key value.
    assert "has_key" in data["config"]
    assert "key_env" in data["config"]
    # There should be no field named "key" with a value.
    assert "key" not in data["config"] or data["config"].get("key") == ""
    assert isinstance(data["cloud"], list) and data["cloud"]
    assert isinstance(data["local"], list) and data["local"]
    assert "connected" in data["agent"]


def test_agent_post_local_persists_and_hides_key(server, isolated_config):
    client, _app, _tmp = server
    secret = "sk-test-local-key-12345"
    data = client.post("/api/agent", {
        "action": "local",
        "model": "qwen2.5-coder:7b",
        "base_url": "http://127.0.0.1:11434/v1",
        "api": "openai-completions",
        "key": secret,
    })
    assert data["config"]["kind"] == "local"
    assert data["config"]["model"] == "qwen2.5-coder:7b"
    assert data["config"]["has_key"] is True
    # The key must never appear in the response.
    assert secret not in json.dumps(data)
    # models.json must exist under PI_CODING_AGENT_DIR.
    models_json = isolated_config / "pi-agent" / "models.json"
    assert models_json.is_file()


def test_agent_post_cloud_with_key_has_key_true(server, isolated_config):
    client, _app, _tmp = server
    secret = "sk-cloud-secret-xyz"
    data = client.post("/api/agent", {
        "action": "cloud",
        "provider": "openai",
        "model": "gpt-5",
        "key": secret,
    })
    assert data["config"]["kind"] == "cloud"
    assert data["config"]["provider"] == "openai"
    assert data["config"]["has_key"] is True
    # The key must never appear in the response.
    assert secret not in json.dumps(data)


def test_agent_post_foreign_models_json_is_not_error(server, isolated_config):
    client, _app, _tmp = server
    # Write a foreign models.json (no __raraiya marker).
    pi_dir = isolated_config / "pi-agent"
    pi_dir.mkdir(parents=True)
    (pi_dir / "models.json").write_text('{"providers": {"manual": {}}}')
    data = client.post("/api/agent", {
        "action": "cloud",
        "provider": "openai",
        "model": "gpt-5",
        "key": "sk-test",
    })
    # The save succeeds, but applied.ok is false and applied.foreign is true.
    assert data["config"]["kind"] == "cloud"
    assert data["config"]["applied"]["ok"] is False
    assert data["config"]["applied"]["foreign"] is True


def test_agent_post_bad_action_is_400(server, isolated_config):
    client, _app, _tmp = server
    with pytest.raises(ServerError) as exc:
        client.post("/api/agent", {"action": "bogus"})
    assert exc.value.status == 400 or exc.value.status == 422


def test_agent_post_read_only_is_403(readonly_server, isolated_config):
    client, _app, _tmp = readonly_server
    with pytest.raises(ServerError) as exc:
        client.post("/api/agent", {"action": "clear"})
    assert exc.value.status == 403
    assert "read-only" in str(exc.value).lower()


def test_agent_round_trip(server, isolated_config):
    client, _app, _tmp = server
    # Save a local config.
    client.post("/api/agent", {
        "action": "local",
        "model": "llama3",
        "base_url": "http://127.0.0.1:8080/v1",
    })
    # GET returns the same config.
    data = client.get("/api/agent")
    assert data["config"]["kind"] == "local"
    assert data["config"]["model"] == "llama3"
    assert data["config"]["base_url"] == "http://127.0.0.1:8080/v1"


# ---------------------------------------------------------------- chat endpoints


def test_chat_state_returns_disconnected_when_no_agent(server):
    client, _app, _tmp = server
    data = client.get("/api/chat/state")
    assert data["connected"] is False
    assert data["model"] is None
    assert data["session"] is None
    assert data["messages"] == []
    assert data["stats"] == {}


def test_chat_messages_returns_empty_when_no_agent(server):
    client, _app, _tmp = server
    data = client.get("/api/chat/messages")
    assert data["messages"] == []


def test_chat_models_returns_empty_when_no_agent(server):
    client, _app, _tmp = server
    data = client.get("/api/chat/models")
    assert data["models"] == []


def test_chat_sessions_returns_empty_when_no_agent(server):
    client, _app, _tmp = server
    data = client.get("/api/chat/sessions")
    assert data["sessions"] == []
    assert data["current"] == ""


def test_chat_post_returns_409_when_no_agent(server):
    client, _app, _tmp = server
    with pytest.raises(ServerError) as exc:
        client.post("/api/chat/new")
    assert exc.value.status == 409
    with pytest.raises(ServerError) as exc:
        client.post("/api/chat/switch", {"path": "/tmp/x.jsonl"})
    assert exc.value.status == 409
    with pytest.raises(ServerError) as exc:
        client.post("/api/chat/model", {"provider": "p", "modelId": "m"})
    assert exc.value.status == 409
    with pytest.raises(ServerError) as exc:
        client.post("/api/chat/session/name", {"name": "x"})
    assert exc.value.status == 409


@pytest.fixture()
def server_with_agent(tmp_path, monkeypatch):
    """A server with a fake Pi agent attached."""
    from http.server import ThreadingHTTPServer
    from mi.server.agent import RpcAgent

    scaffold.create(tmp_path / "one", "one")
    app = App(roots=[tmp_path], allow_write=True, actor="tester")
    # Point PI_CODING_AGENT_DIR at a tmp directory so session listing works.
    pi_dir = tmp_path / "pi-agent"
    pi_dir.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi_dir))
    fake = Path(__file__).resolve().parent / "fixtures" / "fake_pi.py"
    command = f"{sys.executable} {fake}"
    agent = RpcAgent(command, tmp_path, bus=app.bus, timeout=10)
    app.agent = agent
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{port}"), app, tmp_path, pi_dir
    finally:
        httpd.shutdown()
        app.queue.stop()
        agent.close()
        httpd.server_close()


def test_chat_state_with_agent(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.get("/api/chat/state")
    assert data["connected"] is True
    assert data["model"]["id"] == "fake-model-1"
    assert data["session"]["id"] == "fake-session-id"
    assert len(data["messages"]) == 2
    assert data["stats"]["tokens"]["total"] == 150


def test_chat_messages_normalization(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.get("/api/chat/messages")
    msgs = data["messages"]
    assert len(msgs) == 2
    # First message: user with text block content.
    assert msgs[0]["role"] == "user"
    assert msgs[0]["text"] == "hello"
    assert msgs[0]["toolCalls"] == []
    assert msgs[0]["toolResult"] is None
    # Second message: assistant with stopReason "length".
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["text"] == "echo: hello"
    assert msgs[1]["stopReason"] == "length"


def test_chat_models_with_agent(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.get("/api/chat/models")
    assert len(data["models"]) == 2
    assert data["models"][0]["id"] == "fake-model-1"
    assert data["models"][0]["contextWindow"] == 128000


def test_chat_set_model_with_agent(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.post("/api/chat/model", {"provider": "fake-provider", "modelId": "fake-model-2"})
    assert data["model"]["id"] == "fake-model-2"


def test_chat_new_session_with_agent(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.post("/api/chat/new")
    assert data["ok"] is True


def test_chat_set_session_name_with_agent(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    data = client.post("/api/chat/session/name", {"name": "my-session"})
    assert data["ok"] is True


def test_chat_sessions_lists_files(server_with_agent):
    client, _app, _tmp, pi_dir = server_with_agent
    # Create a fake session file under the agent's session dir.
    import json as _json
    cwd = _tmp
    slug = "--" + str(cwd).lstrip("/").replace("/", "-") + "--"
    sess_dir = pi_dir / "sessions" / slug
    sess_dir.mkdir(parents=True)
    sess_file = sess_dir / "2024-01-01T00-00-00_uuid-123.jsonl"
    header = {"type": "session", "version": 3, "id": "uuid-123",
              "timestamp": "2024-01-01T00:00:00Z", "cwd": str(cwd)}
    sess_file.write_text(_json.dumps(header) + "\n")
    data = client.get("/api/chat/sessions")
    assert len(data["sessions"]) == 1
    assert data["sessions"][0]["id"] == "uuid-123"
    assert data["sessions"][0]["bytes"] > 0


def test_chat_session_delete_refuses_escape(server_with_agent):
    client, _app, _tmp, _pi = server_with_agent
    with pytest.raises(ServerError) as exc:
        client.post("/api/chat/session/delete", {"path": "/etc/passwd"})
    assert exc.value.status == 400


def test_chat_session_delete_removes_file(server_with_agent):
    client, _app, _tmp, pi_dir = server_with_agent
    import json as _json
    cwd = _tmp
    slug = "--" + str(cwd).lstrip("/").replace("/", "-") + "--"
    sess_dir = pi_dir / "sessions" / slug
    sess_dir.mkdir(parents=True)
    sess_file = sess_dir / "2024-01-01T00-00-00_uuid-456.jsonl"
    header = {"type": "session", "version": 3, "id": "uuid-456",
              "timestamp": "2024-01-01T00:00:00Z", "cwd": str(cwd)}
    sess_file.write_text(_json.dumps(header) + "\n")
    assert sess_file.is_file()
    data = client.post("/api/chat/session/delete", {"path": str(sess_file)})
    assert data["ok"] is True
    assert not sess_file.is_file()


def test_message_normalization_string_content():
    """A string content field is valid and should be extracted as text."""
    from mi.server.http import _normalize_message
    msg = {"role": "user", "content": "plain text"}
    result = _normalize_message(msg)
    assert result["text"] == "plain text"
    assert result["role"] == "user"


def test_message_normalization_text_blocks():
    """An array of text blocks should be concatenated."""
    from mi.server.http import _normalize_message
    msg = {"role": "assistant", "content": [
        {"type": "text", "text": "part 1 "},
        {"type": "text", "text": "part 2"},
    ]}
    result = _normalize_message(msg)
    assert result["text"] == "part 1 part 2"


def test_message_normalization_tool_call_and_result():
    """A toolCall block and a toolResult message should be extracted."""
    from mi.server.http import _normalize_message
    # Assistant message with a tool call.
    msg1 = {"role": "assistant", "content": [
        {"type": "text", "text": "Let me check."},
        {"type": "toolCall", "name": "bash", "arguments": {"cmd": "ls"}, "id": "tc-1"},
    ]}
    r1 = _normalize_message(msg1)
    assert r1["text"] == "Let me check."
    assert len(r1["toolCalls"]) == 1
    assert r1["toolCalls"][0]["name"] == "bash"
    assert r1["toolCalls"][0]["id"] == "tc-1"
    # Tool result message.
    msg2 = {"role": "toolResult", "toolName": "bash", "toolCallId": "tc-1",
            "content": [{"type": "text", "text": "file1\nfile2"}], "isError": False}
    r2 = _normalize_message(msg2)
    assert r2["toolResult"]["name"] == "bash"
    assert r2["toolResult"]["text"] == "file1\nfile2"
    assert r2["toolResult"]["isError"] is False


# ---------------------------------------------------------------- todo


def test_todo_is_empty_on_a_fresh_project(server):
    client, _app, _tmp = server
    assert client.get("/api/todo") == {"items": [], "total": 0}


def test_todo_counts_only_pending_proposals(server):
    from mi import proposal as proposal_mod

    client, _app, tmp = server
    root = tmp / "one"
    proposal_mod.write(root, proposal_mod.Proposal(
        project="one", id="pending", title="dG_H: NiFe", metric="dG_H"))
    proposal_mod.write(root, proposal_mod.Proposal(
        project="one", id="approved", title="dG_H: NiCu", metric="dG_H",
        status="approved"))

    data = client.get("/api/todo")
    assert [i["kind"] for i in data["items"]] == ["proposal"]
    item = data["items"][0]
    assert item["severity"] == "attention"
    assert item["count"] == 1
    assert item["link"] == {"pane": "proposals"}
    assert "dG_H: NiFe" in item["detail"]
    assert "dG_H: NiCu" not in item["detail"]
    assert data["total"] == sum(i["count"] for i in data["items"])


def test_todo_counts_dropped_curate_rows(server):
    client, _app, tmp = server
    root = tmp / "one"
    dropped = root / "runs" / "exp" / "curate" / "report.json"
    dropped.parent.mkdir(parents=True)
    dropped.write_text(json.dumps({"dropped": 2}))
    clean = root / "runs" / "clean" / "curate" / "report.json"
    clean.parent.mkdir(parents=True)
    clean.write_text(json.dumps({"dropped": 0}))

    data = client.get("/api/todo")
    assert [i["kind"] for i in data["items"]] == ["curate"]
    item = data["items"][0]
    assert item["severity"] == "info"
    assert item["count"] == 2
    assert item["link"] == {"pane": "run"}
    assert "exp: 2 行" in item["detail"]
    assert "clean" not in item["detail"]


def test_todo_reports_failed_jobs(server):
    client, app, tmp = server
    (tmp / "one" / "scripts" / "run.py").write_text("raise SystemExit(3)\n")
    job = app.queue.submit("one", "run", ["x"], {})

    deadline = time.time() + 20
    while time.time() < deadline:
        if app.queue.get(job.id).status in ("failed", "done"):
            break
        time.sleep(0.05)
    assert app.queue.get(job.id).status == "failed"

    data = client.get("/api/todo")
    items = [i for i in data["items"] if i["kind"] == "job"]
    assert len(items) == 1
    item = items[0]
    assert item["severity"] == "error"
    assert item["count"] >= 1
    assert item["link"] == {"pane": "jobs"}
    assert job.id in item["detail"]
    assert data["total"] == sum(i["count"] for i in data["items"])


def test_todo_orders_by_severity_and_sums_counts(server):
    from mi import proposal as proposal_mod

    client, _app, tmp = server
    root = tmp / "one"
    proposal_mod.write(root, proposal_mod.Proposal(
        project="one", id="p1", title="dG_H: NiFe", metric="dG_H"))
    proposal_mod.write(root, proposal_mod.Proposal(
        project="one", id="p2", title="dG_H: NiCo", metric="dG_H"))
    report = root / "runs" / "exp" / "curate" / "report.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"dropped": 4}))

    data = client.get("/api/todo")
    assert [i["severity"] for i in data["items"]] == ["attention", "info"]
    assert data["total"] == 6
    assert data["total"] == sum(i["count"] for i in data["items"])


# ---------------------------------------------------------------- brief


def test_brief_returns_records_markdown_and_no_failed_jobs(server):
    client, _app, tmp = server
    root = tmp / "one"
    for i in range(3):
        record = Record(
            project="one",
            record=f"run/exp/{i}",
            stage="run",
            params={"T_K": 300.0, "level": float(i)},
            metrics=[Metric("level", float(i), "unit")],
            exec_id="exp",
            env={"host": "test"},
        )
        target = root / "runs" / "run" / "exp" / f"run__exp__{i}"
        write_record(target, record)

    data = client.get("/api/brief")

    assert data["brief"]["records"] > 0
    assert data["brief"]["metrics"]
    assert data["markdown"]
    assert data["failed_jobs"] == 0


def test_brief_works_on_read_only_server(readonly_server):
    client, _app, _tmp = readonly_server

    data = client.get("/api/brief")

    assert "brief" in data
    assert "markdown" in data
    assert data["failed_jobs"] == 0


# ---------------------------------------------------------------- activity


def test_activity_empty_project_zero_filled(server):
    client, _app, _tmp = server
    data = client.get("/api/activity")
    assert data["window_days"] == 30
    assert len(data["days"]) == 30
    assert data["summary"] == {
        "active_days": 0, "runs": 0, "records": 0, "proposals": 0,
    }
    assert all(
        d["runs"] == 0 and d["records"] == 0 and d["proposals"] == 0
        for d in data["days"]
    )


def test_activity_counts_execution_and_records(server):
    from datetime import datetime, timezone

    from mi import registry

    client, app, _tmp = server
    project = app.project()
    today = datetime.now(timezone.utc).date().isoformat()
    db = registry.connect(project.root / ".mi" / "index.sqlite")
    db.execute(
        "INSERT INTO executions (id, project, started_at) VALUES (?,?,?)",
        ("e1", project.name, f"{today}T10:00:00+00:00"),
    )
    db.execute(
        "INSERT INTO records (id, project, exec_id) VALUES (?,?,?)",
        ("r1", project.name, "e1"),
    )
    db.commit()
    db.close()

    data = client.get("/api/activity")
    day = next(d for d in data["days"] if d["date"] == today)
    assert day["runs"] >= 1
    assert day["records"] >= 1
    assert data["summary"]["runs"] >= 1
    assert data["summary"]["records"] >= 1


def test_activity_days_are_clamped_and_bad_values_rejected(server):
    client, _app, _tmp = server
    assert client.get("/api/activity", days=0)["window_days"] == 1
    assert client.get("/api/activity", days=999)["window_days"] == 90
    with pytest.raises(ServerError) as exc:
        client.get("/api/activity", days="not-a-number")
    assert exc.value.status == 400
