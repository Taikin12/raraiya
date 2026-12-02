#!/usr/bin/env python3
"""A stand-in for `pi --mode rpc`, for testing the supervisor.

It implements the subset of the protocol the server uses, so the plumbing
(command/response correlation, streaming deltas, blocking approval, exit) can be
tested without a model, an API key, or Node.
"""
import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


STATE = {
    "model": {
        "id": "fake-model-1",
        "name": "Fake Model One",
        "provider": "fake-provider",
        "contextWindow": 128000,
    },
    "sessionFile": "/tmp/fake-session.jsonl",
    "sessionId": "fake-session-id",
    "sessionName": "fake-session",
    "isStreaming": False,
    "messageCount": 2,
}

MESSAGES = [
    {
        "role": "user",
        "content": [{"type": "text", "text": "hello"}],
    },
    {
        "role": "assistant",
        "content": [{"type": "text", "text": "echo: hello"}],
        "stopReason": "length",
    },
]

MODELS = [
    {
        "id": "fake-model-1",
        "name": "Fake Model One",
        "provider": "fake-provider",
        "contextWindow": 128000,
    },
    {
        "id": "fake-model-2",
        "name": "Fake Model Two",
        "provider": "fake-provider",
        "contextWindow": 32000,
    },
]

STATS = {
    "tokens": {"input": 100, "output": 50, "total": 150},
    "cost": 0.01,
    "contextUsage": {"tokens": 150, "contextWindow": 128000, "percent": 0.1},
    "userMessages": 1,
    "assistantMessages": 1,
    "toolCalls": 0,
}


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    cmd = json.loads(line)
    kind = cmd.get("type")

    if kind == "prompt":
        message = cmd.get("message", "")
        send({"id": cmd.get("id"), "type": "response", "command": "prompt",
              "success": True, "data": {"disposition": "started"}})
        send({"type": "agent_start"})
        send({"type": "message_update",
              "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0,
                                        "delta": "echo: "}})
        send({"type": "message_update",
              "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0,
                                        "delta": message[:40]}})
        if "approve" in message:
            # a blocking dialog, exactly like pi's ctx.ui.confirm
            send({"type": "extension_ui_request", "id": "ui-1", "method": "confirm",
                  "title": "Run the stage?", "message": "about 13 minutes"})
            answer = json.loads(sys.stdin.readline())
            send({"type": "message_update",
                  "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0,
                                            "delta": " [approved]" if answer.get("confirmed")
                                            else " [declined]"}})
        # Truncation test: emit a message_end with stopReason:"length" when the
        # prompt contains the word "truncate".
        stop_reason = "stop"
        if "truncate" in message:
            stop_reason = "length"
        send({"type": "message_end",
              "message": {"role": "assistant", "stopReason": stop_reason}})
        send({"type": "agent_end", "messages": [], "willRetry": False})
        send({"type": "agent_settled", "aborted": False})

    elif kind == "abort":
        send({"id": cmd.get("id"), "type": "response", "command": "abort", "success": True})
        send({"type": "agent_settled", "aborted": True})

    elif kind == "get_state":
        send({"id": cmd.get("id"), "type": "response", "command": "get_state",
              "success": True, "data": STATE})

    elif kind == "get_messages":
        send({"id": cmd.get("id"), "type": "response", "command": "get_messages",
              "success": True, "data": {"messages": MESSAGES}})

    elif kind == "get_available_models":
        send({"id": cmd.get("id"), "type": "response", "command": "get_available_models",
              "success": True, "data": {"models": MODELS}})

    elif kind == "set_model":
        send({"id": cmd.get("id"), "type": "response", "command": "set_model",
              "success": True, "data": {
                  "id": cmd.get("modelId", ""),
                  "provider": cmd.get("provider", ""),
                  "name": cmd.get("modelId", ""),
              }})

    elif kind == "get_session_stats":
        send({"id": cmd.get("id"), "type": "response", "command": "get_session_stats",
              "success": True, "data": STATS})

    elif kind == "new_session":
        send({"id": cmd.get("id"), "type": "response", "command": "new_session",
              "success": True, "data": {"cancelled": False}})

    elif kind == "switch_session":
        send({"id": cmd.get("id"), "type": "response", "command": "switch_session",
              "success": True, "data": {"cancelled": False}})

    elif kind == "set_session_name":
        send({"id": cmd.get("id"), "type": "response", "command": "set_session_name",
              "success": True, "data": {}})

    else:
        send({"id": cmd.get("id"), "type": "response", "command": kind,
              "success": True, "data": {}})
