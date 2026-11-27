"""A client for a running Raraiya server.

The server owns the things that need to be long-lived: the job queue, the event
stream, the agent. The CLI owns everything that can be local. This module is the
bridge for the first group, so ``mi jobs`` works whether or not a server is
localhost.

Design rules:

* **stdlib only**, same as the rest of the package.
* **Explicit target.** The base URL comes from ``--server``, then
  ``MI_SERVER``, then ``http://127.0.0.1:8099``. No discovery magic: a CLI that
  silently talks to a different machine is a debugging trap.
* **Same shapes as the HTTP API.** This is a thin adapter, not a second model.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

DEFAULT = "http://127.0.0.1:8099"


class ServerError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


@dataclass
class Client:
    base: str = ""
    token: str = ""

    def __post_init__(self):
        self.base = (self.base or os.getenv("MI_SERVER", "") or DEFAULT).rstrip("/")
        self.token = self.token or os.getenv("MI_SERVER_TOKEN", "")

    # -------------------------------------------------- plumbing

    def _request(self, method: str, path: str, *, body: dict | None = None,
                 timeout: float = 30.0) -> dict | list:
        url = f"{self.base}{path}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            try:
                detail = json.loads(payload).get("error") or payload.decode()
            except (json.JSONDecodeError, UnicodeDecodeError):
                detail = payload.decode(errors="replace") or str(exc)
            raise ServerError(detail, exc.code) from exc
        except urllib.error.URLError as exc:
            raise ServerError(
                f"cannot reach {self.base} ({exc.reason}); is `mi serve` running?",
                status=0,
            ) from exc
        return json.loads(raw) if raw else {}

    def get(self, endpoint: str, **query) -> dict | list:
        if query:
            clean = {k: v for k, v in query.items() if v not in (None, "")}
            if clean:
                endpoint = f"{endpoint}?{urllib.parse.urlencode(clean)}"
        return self._request("GET", endpoint)

    def post(self, path: str, body: dict | None = None) -> dict | list:
        return self._request("POST", path, body=body or {})

    # -------------------------------------------------- availability

    def alive(self) -> bool:
        try:
            self.get("/api/status", timeout=3)
            return True
        except ServerError:
            return False

    def status(self) -> dict:
        return self.get("/api/status")

    # -------------------------------------------------- jobs

    def jobs(self) -> list[dict]:
        return self.get("/api/jobs")

    def job(self, job_id: str) -> dict:
        return self.get(f"/api/jobs/{urllib.parse.quote(job_id)}")

    def submit(self, stage: str, *, project: str = "", workspace: str = "",
               params: dict | None = None) -> dict:
        return self.post("/api/jobs", {
            "stage": stage, "project": project, "workspace": workspace,
            "params": params or {},
        })

    def cancel(self, job_id: str) -> dict:
        return self.post(f"/api/jobs/{urllib.parse.quote(job_id)}/cancel", {})

    # -------------------------------------------------- files

    def tree(self, path: str = "", *, project: str = "", workspace: str = "") -> dict:
        return self.get("/api/tree", path=path, project=project, root=workspace)

    def read(self, path: str, *, project: str = "", workspace: str = "") -> dict:
        return self.get("/api/file", path=path, project=project, root=workspace)

    def write(self, path: str, text: str, *, sha256: str | None = None,
              project: str = "", workspace: str = "") -> dict:
        return self.post("/api/file", {
            "path": path, "text": text, "sha256": sha256,
            "project": project, "workspace": workspace,
        })

    # -------------------------------------------------- chat

    def chat_status(self) -> dict:
        return self.get("/api/chat")

    def chat(self, message: str, *, project: str = "", workspace: str = "") -> dict:
        return self.post("/api/chat", {
            "message": message, "project": project, "workspace": workspace,
        })

    def answer(self, request_id: str, *, confirmed: bool | None = None,
               value: str | None = None) -> dict:
        body: dict = {"id": request_id}
        if confirmed is not None:
            body["confirmed"] = confirmed
        if value is not None:
            body["value"] = value
        return self.post("/api/chat/answer", body)

    def abort(self) -> dict:
        return self.post("/api/chat/abort", {})

    # -------------------------------------------------- settings / workspaces

    def settings(self, *, project: str = "", workspace: str = "") -> dict:
        return self.get("/api/settings", project=project, root=workspace)

    def save_settings(self, payload: dict) -> dict:
        return self.post("/api/settings", payload)

    def workspaces(self) -> dict:
        return self.get("/api/workspaces")

    def activate(self, root_id: str) -> dict:
        return self.post("/api/workspaces/activate", {"id": root_id})

    # -------------------------------------------------- events

    def events_last_id(self) -> int:
        """The id of the newest event, so a watcher can start from now."""
        try:
            data = self.get("/api/events/last-id")
            return int(data.get("last_id", 0))
        except (ServerError, TypeError, ValueError):
            return 0

    def events(self, last_id: int = 0):
        """Yield events from the SSE stream.

        A generator, because a caller wants to react to each event rather than
        receive a batch. Stops when the server closes the connection.
        """
        url = f"{self.base}/api/events?last_id={last_id}"
        request = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
        try:
            response = urllib.request.urlopen(request, timeout=None)
        except urllib.error.URLError as exc:
            raise ServerError(f"cannot reach {self.base} ({exc.reason})") from exc
        with response:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    yield json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
