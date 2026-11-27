"""An agent process behind the chat pane.

The server does not embed an agent. It launches one as a child process and talks
to it over a line protocol, because:

* the agent's dependencies (Node, a model provider) should not decide whether the
  *server* can start;
* crashing the agent must not take the viewer down;
* swapping Pi for something else should be a command-line change, not a code
  change.

Pi happens to speak JSONL over stdin/stdout (``pi --mode rpc``), which makes it a
natural fit. This module does not assume Pi specifically: it speaks the small
subset it needs and degrades to "not connected" when the child dies.
"""

from __future__ import annotations

import json
import queue
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path


class AgentError(RuntimeError):
    pass


class RpcAgent:
    """A child process that accepts JSON lines and answers with JSON lines."""

    def __init__(self, command: str, root: Path, *, timeout: float = 300.0):
        self.command = command
        self.root = root
        self.timeout = timeout
        self._lock = threading.Lock()
        self._pending: dict[str, queue.Queue] = {}
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._last_error = ""

    # -------------------------------------------------- lifecycle

    def _ensure(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        argv = shlex.split(self.command)
        self._proc = subprocess.Popen(
            argv,
            cwd=self.root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True)
        self._reader.start()
        return self._proc

    def _read_loop(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = record.get("id")
            if rid and rid in self._pending:
                self._pending[rid].put(record)
        # child exited
        self._last_error = f"agent exited with {proc.poll()}"
        for channel in list(self._pending.values()):
            channel.put({"error": self._last_error})

    # -------------------------------------------------- protocol

    def _send(self, record: dict) -> queue.Queue:
        proc = self._ensure()
        assert proc.stdin is not None
        channel: queue.Queue = queue.Queue(maxsize=1)
        self._pending[record["id"]] = channel
        proc.stdin.write(json.dumps(record) + "\n")
        proc.stdin.flush()
        return channel

    def _call(self, record: dict, timeout: float | None = None) -> dict:
        channel = self._send(record)
        try:
            return channel.get(timeout=timeout or self.timeout)
        except queue.Empty:
            return {"error": "agent did not answer in time"}
        finally:
            self._pending.pop(record.get("id"), None)

    def send(self, message: str, *, project: str = "") -> dict:
        """Send one prompt and collect the text the agent produces.

        The response shape is deliberately small: the viewer needs a reply and,
        optionally, a few actions to show. Tool-call streaming can be added when
        the pane needs it; inventing a format now would be premature.
        """
        rid = f"req-{uuid.uuid4().hex[:8]}"
        with self._lock:
            try:
                first = self._call({"id": rid, "type": "prompt", "message": message})
                if "error" in first:
                    return {"reply": None, "error": first["error"]}
                # Collect assistant text emitted after the prompt was accepted.
                deadline = time.time() + self.timeout
                chunks: list[str] = []
                while time.time() < deadline:
                    try:
                        event = self._next_event(deadline - time.time())
                    except queue.Empty:
                        break
                    if event is None:
                        break
                    if event.get("type") in ("message", "assistant_message"):
                        text = event.get("text") or event.get("content")
                        if isinstance(text, str) and text:
                            chunks.append(text)
                    if event.get("type") == "agent_settled":
                        break
                return {"reply": "".join(chunks) or first.get("data", {}).get("disposition", "accepted")}
            except Exception as exc:  # noqa: BLE001 - report, do not crash the server
                return {"reply": None, "error": f"agent error: {exc}"}

    def _next_event(self, timeout: float):
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return None
        time.sleep(min(0.1, max(0.0, timeout)))
        return None

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
