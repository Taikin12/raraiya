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
        send({"type": "agent_end", "messages": [], "willRetry": False})
        send({"type": "agent_settled", "aborted": False})

    elif kind == "abort":
        send({"id": cmd.get("id"), "type": "response", "command": "abort", "success": True})
        send({"type": "agent_settled", "aborted": True})

    else:
        send({"id": cmd.get("id"), "type": "response", "command": kind,
              "success": True, "data": {}})
