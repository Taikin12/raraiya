"""An embedded agent process.

The server does not link an agent library; it supervises a child process and
speaks Pi's JSONL RPC. Three reasons that is the right shape here:

* the agent's dependencies (Node, a model provider, credentials) should not
  decide whether the *server* starts, or whether records can be read;
* a crashing or rate-limited agent must not take the viewer down;
* swapping Pi for another agent is a command-line change, not a code change.

Everything the agent does is republished on the event bus, so the browser sees
text deltas, tool calls and approval prompts through the same SSE stream as job
events. There is no second streaming mechanism.

Pi specifics this relies on (docs: rpc.md, json.md, rpc-extension-ui.md):

* commands go to stdin as ``{"id", "type", ...}``, one JSON object per line
* the reply to a command is ``{"id", "type": "response", "success", ...}``
* session events (``message_update`` etc.) arrive asynchronously, without an id
* ``extension_ui_request`` blocks until answered with ``extension_ui_response``
"""

from __future__ import annotations

import json
import queue
import shlex
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


class AgentError(RuntimeError):
    pass


@dataclass
class Approval:
    """A blocking question from the agent (a confirm/select dialog)."""

    id: str
    method: str
    title: str = ""
    message: str = ""
    options: list[str] = field(default_factory=list)
    answer: queue.Queue = field(default_factory=queue.Queue)


class RpcAgent:
    """A supervised child process speaking JSONL.

    State that matters:

    * ``_pending`` — command id → queue for its ``response``
    * ``_approvals`` — extension UI request id → :class:`Approval`
    * ``bus`` — where text/tool/approval events are published
    """

    def __init__(self, command: str, root: Path, bus=None, *, timeout: float = 600.0):
        self.command = command
        self.root = root
        self.bus = bus
        self.timeout = timeout
        self._lock = threading.Lock()
        self._pending: dict[str, queue.Queue] = {}
        self._approvals: dict[str, Approval] = {}
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._streaming = False
        self._last_error = ""
        self._stderr_tail: list[str] = []

    # -------------------------------------------------- process

    def status(self) -> dict:
        proc = self._proc
        running = proc is not None and proc.poll() is None
        base = {
            "connected": running,
            "command": self.command,
            "streaming": self._streaming,
            "pending_approvals": len(self._approvals),
            "error": self._last_error if not running else "",
        }
        # Report model/session only when the process is already alive —
        # status() is polled, so we must not spawn the agent just to answer it.
        if not running:
            base["model"] = None
            base["session"] = None
            return base
        try:
            state = self._state_snapshot()
        except Exception:  # noqa: BLE001 - status must not raise
            state = None
        if state is None:
            base["model"] = None
            base["session"] = None
        else:
            model = state.get("model") or {}
            base["model"] = {
                "provider": model.get("provider", ""),
                "id": model.get("id", ""),
                "name": model.get("name", ""),
            } if model else None
            base["session"] = {
                "file": state.get("sessionFile", ""),
                "id": state.get("sessionId", ""),
                "name": state.get("sessionName", ""),
            }
        return base

    def _state_snapshot(self) -> dict | None:
        """Fetch get_state without spawning the process.

        Returns None if the agent is not running or the call fails.
        """
        if self._proc is None or self._proc.poll() is not None:
            return None
        try:
            return self.rpc("get_state", _timeout=5.0)
        except AgentError:
            return None
        except Exception:  # noqa: BLE001
            return None

    def _ensure(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        argv = shlex.split(self.command)
        # The agent needs the API key, and it must not be in argv (visible in
        # `ps`) or in models.json. agentconfig puts it in the child environment.
        from .. import agentconfig

        env = agentconfig.agent_env()
        try:
            self._proc = subprocess.Popen(
                argv,
                cwd=self.root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )
        except FileNotFoundError as exc:
            self._last_error = f"agent command not found: {argv[0]}"
            raise AgentError(self._last_error) from exc
        self._reader = threading.Thread(target=self._read_stdout, args=(self._proc,), daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_stderr, args=(self._proc,), daemon=True).start()
        self._emit("agent.started", command=self.command)
        return self._proc

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._dispatch(record)
        self._on_exit(proc)

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            text = line.rstrip()
            if text:
                self._stderr_tail = [*self._stderr_tail[-40:], text]

    def _on_exit(self, proc: subprocess.Popen) -> None:
        # EOF on stdout can arrive before the child is reaped, so poll() may
        # still report None here. Wait briefly for the real status: reporting
        # "exited (None)" hides the exit code the caller is waiting for.
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = proc.poll()
        tail = "\n".join(self._stderr_tail[-8:])
        self._last_error = f"agent exited ({code})" + (f": {tail}" if tail else "")
        self._streaming = False
        for channel in list(self._pending.values()):
            channel.put({"error": self._last_error})
        for approval in list(self._approvals.values()):
            approval.answer.put(None)
        self._emit("agent.exited", code=code, error=self._last_error)

    # -------------------------------------------------- dispatch

    def _dispatch(self, record: dict) -> None:
        kind = record.get("type")

        if kind == "response":
            channel = self._pending.get(record.get("id", ""))
            if channel is not None:
                channel.put(record)
            return

        if kind == "extension_ui_request":
            self._on_ui_request(record)
            return

        self._on_event(record)

    def _on_event(self, record: dict) -> None:
        kind = record.get("type")

        if kind == "message_update":
            event = record.get("assistantMessageEvent") or {}
            etype = event.get("type")
            if etype == "text_delta" and event.get("delta"):
                self._emit("chat.delta", text=event["delta"])
            elif etype == "toolcall_start":
                self._emit("chat.tool", phase="start", name=event.get("toolName", ""), id=event.get("id", ""))
            elif etype == "toolcall_end":
                call = event.get("toolCall") or {}
                self._emit("chat.tool", phase="end", name=call.get("name", ""), id=call.get("id", ""))
            return

        if kind == "message_end":
            message = record.get("message") or {}
            if message.get("role") == "assistant":
                error = message.get("errorMessage") or ""
                if error:
                    self._emit("chat.error", message=str(error))
                # The UI needs to distinguish a normal stop from a truncation
                # (output limit reached) or an abort. stopReason is always set
                # on assistant message_end: "stop", "length", "aborted",
                # "error", "toolUse".
                stop = message.get("stopReason") or ""
                if stop:
                    self._emit("chat.stop", reason=stop, error=error)
            return

        if kind == "turn_end":
            self._emit("chat.turn")
            return

        if kind == "agent_end":
            self._emit("chat.agent_end", will_retry=bool(record.get("willRetry")))
            return

        if kind == "agent_settled":
            self._streaming = False
            self._emit("chat.done", aborted=bool(record.get("aborted")))
            return

    def _on_ui_request(self, record: dict) -> None:
        method = record.get("method", "")
        request_id = record.get("id", "")

        if method == "confirm":
            approval = Approval(
                id=request_id,
                method="confirm",
                title=record.get("title", ""),
                message=record.get("message", ""),
            )
        elif method == "select":
            approval = Approval(
                id=request_id,
                method="select",
                title=record.get("title", ""),
                options=list(record.get("options") or []),
            )
        elif method == "input":
            approval = Approval(id=request_id, method="input", title=record.get("title", ""))
        else:
            # notify / setStatus / setWidget: informational, nothing to answer
            self._emit("chat.notice", method=method, message=record.get("message", ""))
            return

        self._approvals[request_id] = approval
        self._emit(
            "chat.approval",
            id=approval.id,
            method=approval.method,
            title=approval.title,
            message=approval.message,
            options=approval.options,
        )

    def answer(self, request_id: str, *, confirmed: bool | None = None,
               value: str | None = None) -> bool:
        """Answer a pending approval. Returns False if it is not pending."""
        approval = self._approvals.get(request_id)
        if approval is None:
            return False
        response: dict = {"type": "extension_ui_response", "id": request_id}
        if approval.method == "confirm":
            response["confirmed"] = bool(confirmed)
        elif approval.method in ("select", "input"):
            if value is None:
                response["cancelled"] = True
            else:
                response["value"] = value
        self._write(response)
        approval.answer.put(response)
        self._approvals.pop(request_id, None)
        return True

    # -------------------------------------------------- commands

    def _emit(self, kind: str, **payload) -> None:
        if self.bus is not None:
            self.bus.publish(kind, **payload)

    def _write(self, record: dict) -> None:
        proc = self._ensure()
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(record, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _call(self, record: dict, timeout: float | None = None) -> dict:
        channel: queue.Queue = queue.Queue(maxsize=1)
        self._pending[record["id"]] = channel
        try:
            self._write(record)
            return channel.get(timeout=timeout or 30.0)
        except queue.Empty:
            return {"error": "agent did not acknowledge in time"}
        finally:
            self._pending.pop(record.get("id", ""), None)

    def prompt(self, message: str, *, images: list | None = None) -> dict:
        """Start a run. Returns immediately; progress arrives on the bus."""
        request_id = f"req-{uuid.uuid4().hex[:8]}"
        record = {"id": request_id, "type": "prompt", "message": message}
        if images:
            record["images"] = images
        if self._streaming:
            record["streamingBehavior"] = "followUp"
        try:
            response = self._call(record, timeout=self.timeout)
        except AgentError as exc:
            return {"ok": False, "error": str(exc)}
        if not response.get("success"):
            return {"ok": False, "error": response.get("error") or "prompt rejected"}
        self._streaming = True
        self._emit("chat.prompt", id=request_id)
        return {"ok": True, "id": request_id,
                "disposition": (response.get("data") or {}).get("disposition", "started")}

    def abort(self) -> dict:
        try:
            return self._call({"id": f"req-{uuid.uuid4().hex[:8]}", "type": "abort"}, timeout=15)
        except AgentError as exc:
            return {"error": str(exc)}

    # -------------------------------------------------- generic command

    def rpc(self, type: str, *, _timeout: float | None = None, **fields) -> dict:
        """Send one command and wait for its response.

        Raises :class:`AgentError` when the reply has ``success: false``.
        Returns the ``data`` field of the response (or an empty dict when the
        response carries no data). Reuses the existing ``_pending`` mechanism
        that ``prompt()`` uses, so correlation is identical.
        """
        request_id = f"req-{uuid.uuid4().hex[:8]}"
        record = {"id": request_id, "type": type, **fields}
        response = self._call(record, timeout=_timeout or 30.0)
        if response.get("error") and not response.get("success"):
            raise AgentError(response["error"])
        if response.get("success") is False:
            err = response.get("error") or f"{type} failed"
            raise AgentError(err)
        return response.get("data") or {}

    def state(self) -> dict:
        """``get_state``: model, session, streaming flag, message counts."""
        return self.rpc("get_state")

    def messages(self) -> list[dict]:
        """``get_messages``: the full conversation as AgentMessage objects."""
        data = self.rpc("get_messages")
        return data.get("messages") or []

    def models(self) -> list[dict]:
        """``get_available_models``: every model the agent knows about."""
        data = self.rpc("get_available_models")
        return data.get("models") or []

    def set_model(self, provider: str, model_id: str) -> dict:
        """``set_model``: switch to a specific provider/model pair."""
        return self.rpc("set_model", provider=provider, modelId=model_id)

    def session_stats(self) -> dict:
        """``get_session_stats``: tokens, cost, context usage, counts."""
        return self.rpc("get_session_stats")

    def new_session(self) -> dict:
        """``new_session``: start a fresh session. Returns ``{cancelled: bool}``."""
        return self.rpc("new_session")

    def switch_session(self, path: str) -> dict:
        """``switch_session``: load a different session file by path."""
        return self.rpc("switch_session", sessionPath=path)

    def set_session_name(self, name: str) -> dict:
        """``set_session_name``: give the current session a display name."""
        return self.rpc("set_session_name", name=name)

    def close(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        self._streaming = False
