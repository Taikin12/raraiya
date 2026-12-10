"""The HTTP server: API, SSE, and static files.

This is the whole product surface. The CLI and the Pi extension are clients of
the same endpoints, which is what keeps the three entry points from drifting:
there is one implementation of "what does this project contain", and it is here.

Deliberate choices:

* **stdlib only.** ``http.server`` + a thread per request is enough for a lab of
  a few people, and a zero-dependency install matters more than throughput.
* **one sqlite connection per request.** Connections are not shareable across
  threads, and a request-scoped connection is simpler than a pool.
* **writes are POST and explicit.** Reads are open; anything that spends compute
  or changes state is a POST to a named route, so a proxy or token can gate it.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import agentconfig as agentconfig_mod
from .. import brief as brief_mod
from .. import curate as curate_mod
from .. import literature as literature_mod
from .. import manifest as manifest_mod
from .. import optimize as optimize_mod
from .. import scaffold as scaffold_mod
from .. import storage as storage_mod
from .. import config as config_mod
from .. import identity as identity_mod
from .. import nodes as nodes_mod
from .. import notes as notes_mod
from .. import policy as policy_mod
from .. import proposal as proposal_mod
from .. import record as record_mod
from .. import registry, report, runner
from ..plugin import load as load_plugin
from .. import workspace as workspace_mod
from . import files as files_mod
from . import state as state_mod
from .events import Bus
from .queue import Queue
from .worker import Runner
from .workspaces import Root, WorkspaceError, Workspaces, load_root


class ReadOnly(RuntimeError):
    """Raised when a write is attempted on a server started without --allow-write."""


class NotFound(RuntimeError):
    """Raised when a named object (a proposal, a job) does not exist."""


class App:
    """Long-lived state: the opened workspaces, the bus, the queue, the worker."""

    def __init__(self, root: Path | None = None, *, roots: list[Path] | None = None,
                 workers: int = 1, allow_write: bool = False, token: str = "",
                 agent=None, actor: str = ""):
        self.bus = Bus()
        #: who owns actions that have no request behind them (queue worker,
        #: agent). Requests pass their own actor through.
        self.actor = identity_mod.resolve(explicit=actor)
        self.allow_write = allow_write
        self.token = token
        self.agent = agent
        if agent is not None and hasattr(agent, "attach"):
            agent.attach(self.bus)

        paths = list(roots or ([root] if root is not None else []))
        if not paths:
            raise WorkspaceError("at least one workspace root is required")
        self.spaces = Workspaces(paths)
        self.root = self.spaces.active.path

        self.runner = Runner(self, self.bus)
        self.queue = Queue(self.runner, workers=workers,
                           on_event=lambda kind, payload: self.bus.publish(kind, **payload))

    # -------------------------------------------------- workspace roots

    @property
    def active_root(self) -> Root:
        return self.spaces.active

    @property
    def name(self) -> str:
        return self.spaces.active.name

    @property
    def members(self) -> list[dict]:
        return self.spaces.active.members

    def workspaces(self) -> dict:
        return self.spaces.as_dict()

    def _remember(self) -> None:
        """Persist the active root so a restart comes back here."""
        try:
            state_mod.save(str(self.spaces.active.path),
                           [str(r.path) for r in self.spaces.all()],
                           [str(Path(p)) for p in getattr(self, "given_roots", [])])
        except Exception:
            pass    # never let bookkeeping break the request

    def activate_workspace(self, root_id: str) -> dict:
        self.spaces.activate(root_id)
        self._remember()
        self.bus.publish("workspace.activated", id=root_id)
        return self.workspaces()

    def reopen_workspace(self, root_id: str) -> dict:
        self.spaces.reopen(root_id)
        self._remember()
        self.bus.publish("workspace.reloaded", id=root_id)
        return self.workspaces()

    def browse(self, path: str = "") -> dict:
        """List subdirectories so the UI can navigate like a folder picker.

        Deliberately directories only, and only under a path the user typed:
        this is navigation, not a general filesystem reader. Files are served by
        /api/file once a root is open.
        """
        base = Path(path).expanduser() if path else Path.home()
        try:
            base = base.resolve()
        except OSError as exc:
            raise WorkspaceError(str(exc)) from exc
        if not base.is_dir():
            raise WorkspaceError(f"{base} is not a directory")
        try:
            children = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except PermissionError as exc:
            raise WorkspaceError(f"cannot read {base}") from exc

        entries = []
        for child in children:
            if child.name.startswith("."):
                continue
            # One unreadable entry (a root-owned directory in /tmp, a broken
            # mount) must not hide the rest of the list.
            try:
                if not child.is_dir():
                    continue
                manifest = (child / "mi.toml").is_file()
                wsp = (child / "mi.workspace.toml").is_file()
            except OSError:
                continue
            entries.append({
                "name": child.name,
                "path": str(child),
                "manifest": manifest or wsp,
                "workspace": wsp,
            })
        return {
            "path": str(base),
            "parent": str(base.parent) if base.parent != base else None,
            "entries": entries,
        }

    def open_workspace(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        path = (payload.get("path") or "").strip()
        if not path:
            return {"error": "path is required"}
        root = self.spaces.open(Path(path).expanduser())
        self._remember()
        self.bus.publish("workspace.opened", path=path, id=root.id)
        return self.workspaces()

    # -------------------------------------------------- projects

    def project(self, name: str = "", root_id: str = "") -> manifest_mod.Project:
        return self.spaces.project(root_id or self.spaces.active_id, name)

    def project_name(self, name: str, root_id: str = "") -> str:
        try:
            return self.project(name, root_id).name
        except (manifest_mod.ManifestError, WorkspaceError):
            try:
                return self.project("", root_id).name
            except (manifest_mod.ManifestError, WorkspaceError):
                return name or ""

    def conn(self, project: manifest_mod.Project):
        db = registry.connect(project.root / ".mi" / "index.sqlite")
        # A read-only mount leaves us with an in-memory index; fill it from the
        # records on disk so queries have something to answer with.
        try:
            empty = db.execute("SELECT COUNT(*) c FROM records").fetchone()["c"] == 0
        except Exception:
            empty = True
        if empty:
            try:
                registry.collect(project.root, project.result_dir, db)
            except Exception:
                pass
        return db

    # -------------------------------------------------- overview

    def overview(self, project_name: str = "", root_id: str = "") -> dict:
        """One call for the home screen: counts, recent items, next steps.

        Assembled server-side on purpose. The home screen is the first thing a
        new user sees and the last thing that should be slow; five round trips
        from the browser would make it feel unfinished even when it is not.
        """
        project = self.project(project_name, root_id)
        status = self.status(project_name, root_id)
        plugin = load_plugin(project.plugin)

        records = metrics = 0
        recent: list[dict] = []
        metric_names: list[dict] = []
        with closing(self.conn(project)) as db:
            records = db.execute("SELECT COUNT(*) c FROM records WHERE project=?",
                                 (project.name,)).fetchone()["c"]
            metrics = db.execute(
                "SELECT COUNT(DISTINCT m.name) c FROM metrics m JOIN records r ON r.id=m.record_id "
                "WHERE r.project=?", (project.name,)).fetchone()["c"]
            metric_names = [
                {"name": r["name"], "unit": r["unit"], "count": r["c"]}
                for r in db.execute(
                    "SELECT m.name, m.unit, COUNT(*) c FROM metrics m "
                    "JOIN records r ON r.id=m.record_id WHERE r.project=? "
                    "GROUP BY m.name, m.unit ORDER BY c DESC LIMIT 8", (project.name,))
            ]
            for row in db.execute(
                    "SELECT r.id, r.stage, r.params, r.path, r.collected_at, e.started_at AS exec_started "
                    "FROM records r LEFT JOIN executions e ON e.id = r.exec_id "
                    "WHERE r.project=? ORDER BY r.collected_at DESC LIMIT 8", (project.name,)):
                recent.append({
                    "record": row["id"],
                    "stage": row["stage"],
                    "params": json.loads(row["params"] or "{}"),
                    "when": registry.when(row["path"], row["exec_started"], row["collected_at"]),
                })

        proposals = self.proposals(project_name, root_id)
        pending = [p for p in proposals if p["status"] == "proposed"]
        notes = [n.as_dict() for n in notes_mod.discover(project.root)][:5]
        jobs = [j.as_dict() for j in self.queue.all(20)]
        running = [j for j in jobs if j["status"] in ("queued", "running")]

        return {
            "workspace": status["workspace"],
            "project": project.name,
            "root": status["root"],
            "stages": status["stages"],
            "records": records,
            "metrics": metrics,
            "metric_names": metric_names,
            "recent_records": recent,
            "notes": notes,
            "proposals": {
                "total": len(proposals),
                "pending": len(pending),
                "items": pending[:4],
            },
            "jobs": {"total": len(jobs), "running": len(running), "items": jobs[:6]},
            "agent": self.chat_status(),
            "writable": self.allow_write,
            "actor": status["actor"],
        }

    # -------------------------------------------------- files

    def tree(self, project_name: str = "", path: str = "", root_id: str = "") -> dict:
        project = self.project(project_name, root_id)
        return {
            "project": project.name,
            "root": str(project.root),
            "path": path,
            "entries": [e.as_dict() for e in files_mod.list_dir(project.root, path)],
        }

    def file(self, project_name: str, path: str, root_id: str = "") -> dict:
        project = self.project(project_name, root_id)
        return files_mod.read_file(project.root, path)

    # -------------------------------------------------- notes

    def notes(self, project_name: str = "", root_id: str = "") -> list[dict]:
        project = self.project(project_name, root_id)
        return [n.as_dict() for n in notes_mod.discover(project.root)]

    def note(self, project_name: str, note_id: str, *, rendered: bool = True, root_id: str = "") -> dict | None:
        project = self.project(project_name, root_id)
        note = notes_mod.load(project.root, note_id)
        if note is None:
            return None
        payload = note.as_dict()
        if rendered:
            plugin = load_plugin(project.plugin)
            with closing(self.conn(project)) as db:
                payload["rendered"] = notes_mod.resolve(note.body, db, project.name, plugin)
        return payload

    def create_note(self, payload: dict, actor: str = "") -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        title = (payload.get("title") or "").strip()
        if not title:
            return {"error": "title is required"}
        who = payload.get("author") or actor or self.actor.name
        note = notes_mod.create(project.root, title, body=payload.get("body", ""),
                                author=who, note_id=payload.get("id"))
        self.bus.publish("note.created", project=project.name, id=note.path.stem)
        return note.as_dict()

    def save_note(self, note_id: str, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        note = notes_mod.load(project.root, note_id)
        if note is None:
            return {"error": "not found"}
        saved = notes_mod.save(note, title=payload.get("title"), body=payload.get("body"))
        self.bus.publish("note.saved", project=project.name, id=saved.path.stem)
        return saved.as_dict()

    # -------------------------------------------------- settings

    def settings(self, project_name: str = "", root_id: str = "") -> dict:
        project = self.project(project_name, root_id)
        payload = config_mod.view(project.root)
        payload["plugins"] = _plugin_names()
        return payload

    def save_settings(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        sha = payload.get("sha256")
        kind = payload.get("kind")

        if kind == "raw":
            result = config_mod.write_raw(project.root, payload.get("raw", ""), expect_sha=sha)
        elif kind == "project":
            result = config_mod.set_project(project.root, payload.get("values", {}), expect_sha=sha)
        elif kind == "target":
            result = config_mod.set_target(project.root, payload["name"], payload.get("values", {}), expect_sha=sha)
        elif kind == "stage":
            result = config_mod.set_stage(project.root, payload["name"], payload.get("values", {}), expect_sha=sha)
        elif kind == "remove-stage":
            result = config_mod.remove_stage(project.root, payload["name"])
        elif kind == "remove-target":
            result = config_mod.remove_target(project.root, payload["name"])
        else:
            return {"error": f"unknown edit kind {kind!r}"}

        self.bus.publish("config.saved", project=project.name, edit=kind)
        # The root caches parsed manifests. Without this, a plan immediately
        # after saving still reports the old cost/approval state.
        try:
            self.spaces.reopen(self.spaces.active_id)
        except WorkspaceError:
            pass
        return {**config_mod.view(project.root), "changed": result.get("changed", True)}

    # -------------------------------------------------- workspace

    def add_member(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        root = self.active_root
        if root.workspace is None:
            return {"error": "this root is a single project, not a workspace"}
        name = (payload.get("name") or "").strip()
        if not name:
            return {"error": "name is required"}
        workspace_mod.add_member(root.path, name)
        self.spaces.reopen(root.id)
        self.bus.publish("workspace.changed", added=name)
        return {"members": self.members}

    def remove_member(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        root = self.active_root
        if root.workspace is None:
            return {"error": "not a workspace"}
        workspace_mod.remove_member(root.path, (payload.get("name") or "").strip())
        self.spaces.reopen(root.id)
        self.bus.publish("workspace.changed", removed=payload.get("name", ""))
        return {"members": self.members}

    # -------------------------------------------------- chat

    def chat(self, payload: dict) -> dict:
        """Start an agent run. Progress arrives on the event stream.

        Pretending to be an assistant is worse than saying "not wired": a
        plausible fake reply is exactly the failure this tool exists to prevent.
        So without an agent the endpoint says so, and without an answer it says
        that too.
        """
        message = (payload or {}).get("message", "").strip()
        if not message:
            return {"error": "message is required"}
        if self.agent is None:
            return {
                "error": (
                    "エージェントが未接続です。`mi serve --agent 'pi --mode rpc'` で起動すると"
                    "この欄から Pi に依頼できます。接続していない間も CLI からは同じ操作が"
                    "できます（mi records / mi propose / mi run）。"
                )
            }
        # The agent inherits the active project so its tools act on what the
        # user is looking at, not on whatever the process started in.
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        self._announce_context(project)
        return self.agent.prompt(message)

    def _announce_context(self, project: manifest_mod.Project) -> None:
        """Tell the agent which project the user is looking at, once per switch."""
        if self.agent is None:
            return
        marker = f"{self.active_root.id}:{project.name}"
        if getattr(self, "_context_marker", "") == marker:
            return
        self._context_marker = marker
        try:
            self.agent.prompt(
                f"[context] いま {project.name}（{project.root}）を開いています。"
                f"ワークスペースは {self.active_root.name}。この前提で作業してください。"
            )
        except Exception:  # noqa: BLE001 - context is best-effort
            pass

    def chat_status(self) -> dict:
        if self.agent is None:
            return {"connected": False, "command": "", "streaming": False,
                    "pending_approvals": 0, "error": ""}
        return self.agent.status()

    # -------------------------------------------------- agent config

    def agent_models(self) -> dict:
        """Ask the configured endpoint what models it serves.

        A 401 is a result (ok False with the status), not an exception: the
        point of pressing the button is to find out.
        """
        from .. import agentconfig as agentconfig_mod
        return agentconfig_mod.probe(models=True)

    def agent_config(self) -> dict:
        """The agent's model choice, plus the presets the UI needs to render.

        The key never leaves the server: ``AgentConfig.public()`` only reports
        whether one exists. The probe is a cheap reachability check, not a
        login — cloud providers cannot be probed without a real request.
        """
        try:
            cfg = agentconfig_mod.load()
        except agentconfig_mod.AgentConfigError as exc:
            return {
                "config": agentconfig_mod.AgentConfig().public(),
                "probe": {"ok": False, "error": str(exc)},
                "cloud": _cloud_presets(),
                "local": _local_presets(),
                "agent": self.chat_status(),
            }
        return {
            "config": cfg.public(),
            "probe": agentconfig_mod.probe(),
            "cloud": _cloud_presets(),
            "local": _local_presets(),
            "agent": self.chat_status(),
            # Hints only: the screen lists what is kept so a provider can be
            # switched without re-typing a key that is already stored.
            "keys": agentconfig_mod.list_keys(),
        }

    def save_agent_config(self, payload: dict) -> dict:
        """Apply one action to the agent config and return the new state.

        The browser never writes files: each action is a verb, not a patch.
        That keeps the key off the wire (it is stored 0600 on disk, passed to
        the agent via env) and makes the UI's intent obvious in the logs.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        action = (payload.get("action") or "").strip()
        if not action:
            raise agentconfig_mod.AgentConfigError("action is required")

        try:
            cfg = agentconfig_mod.load()
        except agentconfig_mod.AgentConfigError:
            cfg = agentconfig_mod.AgentConfig()

        if action == "clear":
            agentconfig_mod.clear_key()
            cfg = agentconfig_mod.AgentConfig()
            agentconfig_mod.save(cfg)
        elif action == "clear-key":
            agentconfig_mod.clear_key()
        elif action == "key":
            key = (payload.get("key") or "").strip()
            if not key:
                raise agentconfig_mod.AgentConfigError("key is required")
            agentconfig_mod.set_key(key)
        elif action == "model":
            model = (payload.get("model") or "").strip()
            if not model:
                raise agentconfig_mod.AgentConfigError("model is required")
            cfg.model = model
            agentconfig_mod.save(cfg)
        elif action == "local":
            cfg.kind = "local"
            cfg.model = (payload.get("model") or "").strip()
            cfg.base_url = (payload.get("base_url") or "").strip()
            cfg.api = (payload.get("api") or "openai-completions").strip()
            cfg.provider = ""
            key = (payload.get("key") or "").strip()
            if key:
                agentconfig_mod.set_key(key)
            agentconfig_mod.save(cfg)
        elif action == "cloud":
            cfg.kind = "cloud"
            cfg.provider = (payload.get("provider") or "").strip()
            cfg.model = (payload.get("model") or "").strip()
            cfg.base_url = (payload.get("base_url") or "").strip()
            preset = agentconfig_mod.CLOUD_PROVIDERS.get(cfg.provider, {})
            cfg.api = (payload.get("api") or preset.get("api") or "openai-completions").strip()
            key = (payload.get("key") or "").strip()
            if key:
                agentconfig_mod.set_key(key)
            agentconfig_mod.save(cfg)
        elif action == "apply":
            agentconfig_mod.apply_to_pi()
        else:
            raise agentconfig_mod.AgentConfigError(f"unknown action {action!r}")

        # Reload so the returned state reflects what is now on disk.
        try:
            cfg = agentconfig_mod.load()
        except agentconfig_mod.AgentConfigError:
            cfg = agentconfig_mod.AgentConfig()
        self.bus.publish(
            "agent.configured",
            agent_kind=cfg.kind,
            provider=cfg.provider,
            model=cfg.model,
            applied_ok=cfg.public()["applied"]["ok"],
        )
        return self.agent_config()

    def chat_answer(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        if self.agent is None:
            return {"error": "no agent attached"}
        ok = self.agent.answer(
            payload.get("id", ""),
            confirmed=payload.get("confirmed"),
            value=payload.get("value"),
        )
        return {"ok": ok}

    def chat_abort(self) -> dict:
        if self.agent is None:
            return {"error": "no agent attached"}
        return self.agent.abort()

    # -------------------------------------------------- chat: state / sessions / models

    def chat_state(self) -> dict:
        """Aggregate state for the chat UI: model, session, messages, stats.

        When no agent is attached, returns ``connected: false`` with empty
        lists — not an error. The UI renders the same shape either way.
        """
        if self.agent is None:
            return {
                "connected": False,
                "model": None,
                "session": None,
                "streaming": False,
                "messages": [],
                "stats": {},
            }
        try:
            state = self.agent.state()
        except Exception:  # noqa: BLE001
            state = {}
        try:
            msgs = self.agent.messages()
        except Exception:  # noqa: BLE001
            msgs = []
        try:
            stats = self.agent.session_stats()
        except Exception:  # noqa: BLE001
            stats = {}
        model = state.get("model") or {}
        return {
            "connected": True,
            "model": {
                "provider": model.get("provider", ""),
                "id": model.get("id", ""),
                "name": model.get("name", ""),
            } if model else None,
            "session": {
                "file": state.get("sessionFile", ""),
                "id": state.get("sessionId", ""),
                "name": state.get("sessionName", ""),
            },
            "streaming": bool(state.get("isStreaming")),
            "messages": [_normalize_message(m) for m in msgs],
            "stats": stats,
        }

    def chat_messages(self) -> dict:
        """Normalized messages for the UI."""
        if self.agent is None:
            return {"messages": []}
        try:
            msgs = self.agent.messages()
        except Exception:  # noqa: BLE001
            msgs = []
        return {"messages": [_normalize_message(m) for m in msgs]}

    def chat_models(self) -> dict:
        """The models the agent knows about, normalized for the UI."""
        if self.agent is None:
            return {"models": []}
        try:
            raw = self.agent.models()
        except Exception:  # noqa: BLE001
            raw = []
        out = []
        for m in raw:
            out.append({
                "provider": m.get("provider", ""),
                "id": m.get("id", ""),
                "name": m.get("name", ""),
                "contextWindow": m.get("contextWindow"),
            })
        return {"models": out}

    def chat_sessions(self) -> dict:
        """List Pi's on-disk sessions for the active root, plus the current one."""
        from . import sessions as sessions_mod
        root = self.active_root.path
        items = sessions_mod.list_for(root)
        current = ""
        if self.agent is not None:
            try:
                state = self.agent.state()
                current = state.get("sessionFile", "") or ""
            except Exception:  # noqa: BLE001
                current = ""
        return {"sessions": items, "current": current}

    def chat_new(self) -> dict:
        if self.agent is None:
            return {"error": "agent not attached"}
        self.agent.new_session()
        return {"ok": True}

    def chat_switch(self, payload: dict) -> dict:
        if self.agent is None:
            return {"error": "agent not attached"}
        path = (payload.get("path") or "").strip()
        if not path:
            return {"error": "path is required"}
        self.agent.switch_session(path)
        return {"ok": True}

    def chat_set_model(self, payload: dict) -> dict:
        if self.agent is None:
            return {"error": "agent not attached"}
        provider = (payload.get("provider") or "").strip()
        model_id = (payload.get("modelId") or "").strip()
        if not provider or not model_id:
            return {"error": "provider and modelId are required"}
        result = self.agent.set_model(provider, model_id)
        return {"model": {
            "provider": result.get("provider", ""),
            "id": result.get("id", ""),
            "name": result.get("name", ""),
        }}

    def chat_set_session_name(self, payload: dict) -> dict:
        if self.agent is None:
            return {"error": "agent not attached"}
        name = (payload.get("name") or "").strip()
        self.agent.set_session_name(name)
        return {"ok": True}

    def chat_delete_session(self, payload: dict) -> dict:
        """Delete a Pi session file. Not gated on --allow-write: the file is
        inside Pi's own agent directory, not the user's project tree."""
        from . import sessions as sessions_mod
        path = (payload.get("path") or "").strip()
        if not path:
            return {"error": "path is required"}
        root = self.active_root.path
        try:
            sessions_mod.delete(Path(path), root)
        except ValueError as exc:
            return {"error": str(exc)}
        return {"ok": True}

    def save_file(self, payload: dict) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        result = files_mod.write_file(
            project.root,
            payload["path"],
            payload.get("text", ""),
            expect_sha=payload.get("sha256"),
        )
        self.bus.publish("file.saved", project=project.name, path=result["path"])
        return result

    # -------------------------------------------------- reads

    def status(self, project_name: str = "", root_id: str = "", actor=None) -> dict:
        project = self.project(project_name, root_id)
        with closing(self.conn(project)) as db:
            records = db.execute("SELECT COUNT(*) c FROM records WHERE project=?",
                                 (project.name,)).fetchone()["c"]
            metrics = db.execute(
                "SELECT COUNT(DISTINCT m.name) c FROM metrics m JOIN records r ON r.id=m.record_id "
                "WHERE r.project=?", (project.name,)).fetchone()["c"]
            methods = [
                {"method": r["method"], "metrics": r["c"]}
                for r in db.execute(
                    "SELECT m.method, COUNT(*) c FROM metrics m JOIN records r ON r.id=m.record_id "
                    "WHERE r.project=? AND m.method != '' GROUP BY m.method ORDER BY c DESC",
                    (project.name,))
            ]
        return {
            "workspace": self.name,
            "workspaces": self.workspaces(),
            "project": project.name,
            "root": str(project.root),
            "members": self.members,
            "stages": sorted(project.stages),
            "records": records,
            "metrics": metrics,
            "methods": methods,
            "writable": self.allow_write,
            "actor": (actor.as_dict() if actor is not None else self.actor.as_dict()),
        }

    def metrics(self, project_name: str = "", root_id: str = "") -> list[dict]:
        project = self.project(project_name, root_id)
        with closing(self.conn(project)) as db:
            rows = db.execute(
                "SELECT m.name, m.unit, COUNT(*) c FROM metrics m JOIN records r ON r.id=m.record_id "
                "WHERE r.project=? GROUP BY m.name, m.unit ORDER BY c DESC",
                (project.name,)).fetchall()
        return [{"name": r["name"], "unit": r["unit"], "count": r["c"]} for r in rows]

    def series(self, metric: str, project_name: str = "", method: str = "", root_id: str = "") -> dict:
        project = self.project(project_name, root_id)
        plugin = load_plugin(project.plugin)
        with closing(self.conn(project)) as db:
            rows = registry.series(db, metric, project.name, method or None)
        return {
            "metric": metric,
            "method": method or None,
            "rows": rows,
            "grouped": report.group(rows, plugin),
            "direction": plugin.better_label(metric),
        }

    def record(self, record_id: str, project_name: str = "", root_id: str = "") -> dict | None:
        project = self.project(project_name, root_id)
        with closing(self.conn(project)) as db:
            return registry.record_detail(db, record_id)

    def proposals(self, project_name: str = "", root_id: str = "") -> list[dict]:
        project = self.project(project_name, root_id)
        plugin = None
        try:
            plugin = load_plugin(project.plugin)
        except Exception:
            pass
        out: list[dict] = []
        for _path, p in proposal_mod.discover(project.root):
            runnable = False
            if plugin is not None:
                try:
                    runnable = plugin.run_spec(p.params) is not None
                except Exception:
                    runnable = False
            out.append({
                "id": p.id, "title": p.title, "status": p.status, "metric": p.metric,
                "predicted": p.predicted, "params": p.params, "rationale": p.rationale,
                "proposed_by": p.proposed_by, "created_at": p.created_at,
                "runnable": runnable,
            })
        return out

    def _run_spec_for(self, project, params: dict) -> dict | None:
        return load_plugin(project.plugin).run_spec(params)

    def proposal_run_plan(self, proposal_id: str, project_name: str = "",
                          root_id: str = "") -> dict:
        """Dry-run view of turning a proposal into a job."""
        project = self.project(project_name, root_id)
        proposal = proposal_mod.load(project.root, proposal_id)
        if proposal is None:
            raise NotFound(f"no such proposal: {proposal_id}")
        spec = self._run_spec_for(project, proposal.params)
        if spec is None:
            raise proposal_mod.ProposalError(
                "このプロジェクトは提案から実行する方法を定義していません")
        stage_name = spec.get("stage")
        params = spec.get("params") or {}
        stage = project.stage(stage_name)
        fp = runner.fingerprint(project, stage, params, [])
        verdict = policy_mod.check(project, stage, fp, 1)
        return {
            "ok": True,
            "stage": stage_name,
            "params": params,
            "estimate_min": round(policy_mod.estimate_min(stage, 1), 1),
            "allowed": verdict.allowed,
            "reason": verdict.reason,
        }

    def proposal_run(self, proposal_id: str, payload: dict, actor: str = "") -> dict:
        """Submit an approved proposal through the normal job path.

        The server does not require ``status == "approved"``; the UI only offers
        the button in that state. A heavy stage still needs its approval via
        ``policy`` inside ``submit``.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        proposal = proposal_mod.load(project.root, proposal_id)
        if proposal is None:
            raise NotFound(f"no such proposal: {proposal_id}")
        spec = self._run_spec_for(project, proposal.params)
        if spec is None:
            raise proposal_mod.ProposalError(
                "このプロジェクトは提案から実行する方法を定義していません")
        workspace = payload.get("workspace") or self.active_root.id
        job = self.submit({
            "project": project.name,
            "workspace": workspace,
            "stage": spec.get("stage"),
            "params": spec.get("params") or {},
        }, actor=actor)
        updated = proposal_mod.set_status(
            project.root, proposal_id, "running", actor=actor or self.actor.name)
        self.bus.publish("proposal.running", id=updated.id, status=updated.status)
        return {"job": job, "proposal": updated.as_dict()}

    def todo(self, project_name: str = "", root_id: str = "") -> dict:
        """What the human still has to act on, from state that already exists.

        v1 is deliberately cheap: pending proposals, failed jobs, and curate
        reports. A verify scan is not included because it can be slow; the
        on-demand path for that remains ``mi verify``.
        """
        project = self.project(project_name, root_id)
        items: list[dict] = []

        failed = [j for j in self.queue.all(50) if j.status == "failed"]
        if failed:
            items.append({
                "kind": "job",
                "severity": "error",
                "title": "失敗したジョブ",
                "count": len(failed),
                "detail": "、".join(
                    f"{j.id} ({j.stage}) exit {j.exit_code}" for j in failed[:3]
                ),
                "link": {"pane": "jobs"},
            })

        pending = [p for p in self.proposals(project_name, root_id)
                   if p["status"] == "proposed"]
        if pending:
            items.append({
                "kind": "proposal",
                "severity": "attention",
                "title": "承認待ちの提案",
                "count": len(pending),
                "detail": "、".join(p["title"] for p in pending[:3]),
                "link": {"pane": "proposals"},
            })

        dropped = 0
        examples: list[str] = []
        runs = project.root / "runs"
        if runs.is_dir():
            for report_path in sorted(runs.glob("*/curate/report.json")):
                try:
                    data = json.loads(report_path.read_text())
                except (OSError, json.JSONDecodeError):
                    continue
                raw = data.get("dropped", 0)
                count = raw if isinstance(raw, int) else len(raw) if isinstance(raw, list) else 0
                if count > 0:
                    dropped += count
                    examples.append(f"{report_path.parent.parent.name}: {count} 行")
        if dropped:
            items.append({
                "kind": "curate",
                "severity": "info",
                "title": "取り込みで除外された行",
                "count": dropped,
                "detail": "、".join(examples[:3]),
                "link": {"pane": "run"},
            })

        return {"items": items, "total": sum(item["count"] for item in items)}

    def brief(self, project_name: str = "", root_id: str = "") -> dict:
        """The deterministic planning brief plus its Markdown rendering.

        Failed jobs come from the same queue snapshot ``todo`` uses, so the
        agent sees the number the UI already shows.
        """
        project = self.project(project_name, root_id)
        failed = [j for j in self.queue.all(50) if j.status == "failed"]
        with closing(self.conn(project)) as db:
            data = brief_mod.build(project, db, failed_jobs=len(failed))
        return {
            "brief": data,
            "markdown": brief_mod.render(data),
            "failed_jobs": len(failed),
        }

    def activity(self, days: int = 30, project_name: str = "", root_id: str = "") -> dict:
        """Daily runs / records / proposals for the heatmap.

        The window ends today (UTC) and is zero-filled so the UI can render a
        fixed strip without knowing which days had no activity.
        """
        project = self.project(project_name, root_id)
        days = max(1, min(int(days), 90))
        today = datetime.now(timezone.utc).date()
        start = today - timedelta(days=days - 1)
        labels = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        counts = {label: {"runs": 0, "records": 0, "proposals": 0} for label in labels}
        start_s = start.isoformat()
        with closing(self.conn(project)) as db:
            for row in db.execute(
                "SELECT substr(started_at,1,10) d, COUNT(*) c FROM executions "
                "WHERE project=? AND started_at >= ? GROUP BY d",
                (project.name, start_s),
            ):
                if row["d"] in counts:
                    counts[row["d"]]["runs"] = row["c"]
            for row in db.execute(
                "SELECT substr(e.started_at,1,10) d, COUNT(*) c FROM records r "
                "JOIN executions e ON e.id=r.exec_id "
                "WHERE r.project=? AND e.started_at >= ? GROUP BY d",
                (project.name, start_s),
            ):
                if row["d"] in counts:
                    counts[row["d"]]["records"] = row["c"]
        for _path, proposal in proposal_mod.discover(project.root):
            day = (proposal.created_at or "")[:10]
            if day in counts:
                counts[day]["proposals"] += 1
        series = [{"date": label, **counts[label]} for label in labels]
        summary = {
            "active_days": sum(1 for day in series if day["runs"] or day["records"] or day["proposals"]),
            "runs": sum(day["runs"] for day in series),
            "records": sum(day["records"] for day in series),
            "proposals": sum(day["proposals"] for day in series),
        }
        return {"days": series, "summary": summary, "window_days": days}

    # -------------------------------------------------- plugins / nodes / plan

    def storage(self, project_name: str = "", root_id: str = "") -> dict:
        project = self.project(project_name, root_id)
        return storage_mod.report(project)

    def plugins(self) -> dict:
        """List the plugins the harness can load.

        Mirrors ``mi plugins``: a flat list of names plus each plugin's ``better``
        map so the UI can render direction labels without a second call.
        """
        names = _plugin_names()
        out: list[dict] = []
        for name in names:
            plugin = load_plugin(name)
            entry: dict = {"name": plugin.name}
            if plugin.better:
                entry["better"] = dict(plugin.better)
            out.append(entry)
        return {"plugins": out}

    def nodes(self) -> dict:
        """The compute-node registry, mirroring ``mi nodes``."""
        registry_nodes = nodes_mod.load()
        default = nodes_mod.default_node()
        allocator = nodes_mod.GpuAllocator()
        return {
            "path": str(nodes_mod.nodes_path()),
            "default": default,
            "nodes": [
                {**n.as_dict(), "default": n.name == default, "held_gpus": allocator.held(n)}
                for n in registry_nodes.values()
            ],
        }

    def plan(self, stages: list[str], *, items: int = 1, params: dict | None = None,
             project_name: str = "", root_id: str = "") -> list[dict]:
        """Dry-run: what would run, and may it? No execution, no side effects.

        Mirrors ``mi plan``. The caller sees the same verdict the runner would
        produce, including dependency expansion, so the UI can surface "this
        needs approval" before the user presses run.
        """
        project = self.project(project_name, root_id)
        params = params or {}
        ordered = manifest_mod.order(project, stages)
        out: list[dict] = []
        for name in ordered:
            stage = project.stage(name)
            fp = runner.fingerprint(project, stage, params, [])
            verdict = policy_mod.check(project, stage, fp, items)
            argv = runner.build_argv(project, stage, project.targets[stage.target], params)
            out.append({
                "stage": name,
                "target": stage.target,
                "argv": argv,
                "estimated_min": round(policy_mod.estimate_min(stage, items), 1),
                **verdict.as_dict(),
            })
        return out

    def collect(self, project_name: str = "", root_id: str = "") -> dict:
        """Rebuild the records index from disk. Write-gated: the index is state."""
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(project_name, root_id)
        db = registry.connect(project.root / ".mi" / "index.sqlite")
        try:
            result = registry.collect(project.root, project.result_dir, db)
        finally:
            db.close()
        return {"project": project.name, **result}

    def verify(self, plugin_name: str = "", project_name: str = "", root_id: str = "") -> dict:
        """Check every record on disk against the plugin's rules.

        Mirrors ``mi verify``: per-record validation plus a cross-check over
        each metric's series. Returns counts and lists, never raises on a bad
        record — the caller wants the list, not an exception.
        """
        project = self.project(project_name, root_id)
        plugin = load_plugin(plugin_name or project.plugin)
        found = record_mod.discover(project.root, project.result_dir)
        errors: list[dict] = []
        warnings: list[str] = []
        for path, record in found:
            try:
                warnings.extend(plugin.validate(record))
            except record_mod.RecordError as exc:
                errors.append({"path": str(path), "error": str(exc)})
        by_metric: dict[str, list[dict]] = {}
        db = registry.connect(project.root / ".mi" / "index.sqlite")
        try:
            for name in {m.name for _p, rec in found for m in rec.metrics}:
                by_metric[name] = registry.series(db, name, project.name)
        finally:
            db.close()
        warnings.extend(plugin.cross_check(by_metric))
        return {
            "project": project.name,
            "checked": len(found),
            "errors": errors,
            "warnings": warnings,
        }

    def curate(self, payload: dict, project_name: str = "", root_id: str = "") -> dict:
        """Normalise a raw CSV into records, with a report of what was flagged.

        ``source`` is resolved relative to the active project root and must stay
        inside it — a CSV path is a file path, and file paths have to be
        contained. Mirrors ``mi curate``.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(project_name, root_id)
        source_rel = (payload.get("source") or "").strip()
        if not source_rel:
            return {"error": "source is required"}
        try:
            normalised = files_mod.normalise(source_rel)
        except files_mod.PathError as exc:
            raise files_mod.PathError(str(exc)) from exc
        source = (project.root / normalised).resolve()
        # Containment: even a path that normalise accepts must still live under
        # the project root after symlink resolution.
        try:
            source.relative_to(project.root.resolve())
        except ValueError:
            raise files_mod.PathError(f"{source_rel!r} escapes the project root")
        if not source.is_file():
            return {"error": f"no such file: {source}"}

        plugin = load_plugin(project.plugin)
        bounds = dict(getattr(plugin, "bounds", None) or {}) or None
        raw_bounds = payload.get("bounds") or []
        if raw_bounds:
            bounds = {}
            for pair in raw_bounds:
                if "=" not in pair:
                    return {"error": f"--bounds expects metric=lo,hi, got {pair!r}"}
                name, rng = pair.split("=", 1)
                lo, _, hi = rng.partition(",")
                try:
                    bounds[name.strip()] = (float(lo), float(hi))
                except ValueError:
                    return {"error": f"bounds for {name!r} must be numeric"}

        targets: dict[str, str] = {}
        for pair in payload.get("unit") or []:
            if "=" not in pair:
                return {"error": f"unit expects name=unit, got {pair!r}"}
            name, unit = pair.split("=", 1)
            targets[name.strip()] = unit.strip()

        try:
            rows, report_obj = curate_mod.curate(
                source, plugin=plugin, unit_targets=targets, bounds=bounds)
        except curate_mod.CurateError as exc:
            return {"error": str(exc)}

        if payload.get("dry_run"):
            return {"rows": len(rows), "report": report_obj.as_dict()}

        stage = payload.get("stage") or "curated"
        written = curate_mod.write_curated(
            project.root, rows, report_obj, stage=stage, project=project.name)
        # Rebuild the index so the new records are immediately visible.
        db = registry.connect(project.root / ".mi" / "index.sqlite")
        try:
            registry.collect(project.root, project.result_dir, db)
        finally:
            db.close()
        written["project"] = project.name
        return written

    # -------------------------------------------------- writes

    def submit(self, payload: dict, actor: str = "") -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        stage_name = payload.get("stage") or ""
        if not stage_name:
            return {"error": "stage is required"}
        stage = project.stage(stage_name)  # raises if unknown
        storage_mod.ensure(project)
        params = payload.get("params") or {}
        try:
            argv = runner_argv(project, stage, params)
        except PermissionError as exc:
            # A refusal is exactly the moment a human wants to hear about it.
            self.bus.publish("policy.blocked", project=project.name,
                             stage=stage_name, reason=str(exc))
            raise
        job = self.queue.submit(project.name, stage_name, argv, params,
                                workspace=self.active_root.id,
                                actor=actor or self.actor.name)
        return job.as_dict()

    def cancel(self, job_id: str) -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server")
        return {"cancelled": self.queue.cancel(job_id)}

    def proposals_promote(self, payload: dict, actor: str = "") -> dict:
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""))
        proposal = proposal_mod.set_status(
            project.root, payload["id"], payload["status"],
            actor=actor or self.actor.name,
        )
        self.bus.publish("proposal.promoted", id=proposal.id, status=proposal.status)
        return {"id": proposal.id, "status": proposal.status}

    # -------------------------------------------------- project creation

    def create_project(self, payload: dict) -> dict:
        """Scaffold a new project under the active workspace root.

        ``path`` is relative to the active root (lexical containment check),
        mirroring how ``mi new`` resolves its argument. If omitted the project
        lands at ``<root>/<name>``. When the active root is a workspace the new
        project is also registered as a member, so the UI sees it immediately.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        name = (payload.get("name") or "").strip()
        if not name:
            return {"error": "name is required"}
        plugin = (payload.get("plugin") or "").strip() or None
        rel = (payload.get("path") or "").strip()
        root = self.active_root.path
        if rel:
            try:
                normalised = files_mod.normalise(rel)
            except files_mod.PathError as exc:
                raise files_mod.PathError(str(exc)) from exc
            target = (root / normalised).resolve()
            try:
                target.relative_to(root.resolve())
            except ValueError:
                raise files_mod.PathError(f"{rel!r} escapes the workspace root")
        else:
            target = (root / name).resolve()
        if (target / "mi.toml").is_file():
            raise config_mod.ConfigError(f"{target} already has a mi.toml")
        written = scaffold_mod.create(target, name, plugin=plugin)
        if self.active_root.workspace is not None:
            workspace_mod.add_member(root, name)
            self.spaces.reopen(self.active_root.id)
        self.bus.publish("project.created", project=name, root=str(target))
        return {
            "project": name,
            "root": str(target),
            "files": [str(p) for p in written],
            "members": self.members,
        }

    # -------------------------------------------------- approve / propose / cite

    def approve(self, payload: dict) -> dict:
        """Grant approval for a stage (and its deps) to run.

        Mirrors ``mi approve``: order the stage with its deps, fingerprint each,
        write the approval file. A subsequent ``plan`` for the same fingerprint
        then reports ``needs_approval: false``.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        stage_name = (payload.get("stage") or "").strip()
        if not stage_name:
            return {"error": "stage is required"}
        params = payload.get("params") or {}
        minutes = float(payload.get("minutes", 30) or 30)
        ordered = manifest_mod.order(project, [stage_name])
        approved: list[dict] = []
        for name in ordered:
            stage = project.stage(name)
            fp = runner.fingerprint(project, stage, params, [])
            path = policy_mod.grant(project, fp, minutes=minutes)
            approved.append({"stage": name, "fingerprint": fp, "path": str(path)})
        self.bus.publish("policy.approved", project=project.name,
                         stage=stage_name, count=len(approved))
        return {"approved": approved}

    def propose(self, payload: dict) -> dict:
        """Generate GP-based proposals for the next measurement.

        Mirrors ``mi propose``: pick a metric from what the project has recorded,
        fit a GP to the series, write ``proposals/<id>.json`` for each candidate.
        Insufficient data is a 422 (ProposalError), not a 500.
        """
        if not self.allow_write:
            raise ReadOnly("read-only server (start with --allow-write)")
        project = self.project(payload.get("project", ""), payload.get("workspace", ""))
        plugin = load_plugin(project.plugin)
        with closing(self.conn(project)) as db:
            available = [
                r["name"] for r in db.execute(
                    "SELECT DISTINCT name FROM metrics m "
                    "JOIN records r ON r.id=m.record_id WHERE r.project=?",
                    (project.name,),
                )
            ]
            metric = report.pick_metric(available, payload.get("metric"))
            if not metric:
                raise proposal_mod.ProposalError("no metrics collected; run `mi collect` first")
            method = payload.get("method") or ""
            rows = [
                r for r in registry.series(db, metric, project.name, method or None)
                if r.get("value") is not None
            ]
            try:
                found = optimize_mod.propose(
                    plugin, rows, metric,
                    n=int(payload.get("n", 5) or 5),
                    seed=int(payload.get("seed", 0) or 0),
                )
            except ValueError as exc:
                raise proposal_mod.ProposalError(f"cannot propose: {exc}") from exc

            label = plugin.better_label(metric)
            target = f"|{metric}|" if plugin.better.get(metric, "abs") == "abs" else metric
            written: list[str] = []
            proposals_out: list[dict] = []
            dry_run = bool(payload.get("dry_run"))
            for cand in found:
                params = {k: v for k, v in cand.params.items() if not k.startswith("_")}
                description = (plugin.describe(params) if hasattr(plugin, "describe")
                               else str(params))
                prop = proposal_mod.Proposal(
                    project=project.name,
                    id=proposal_mod.make_id(params, metric),
                    title=f"{metric}: {description}",
                    rationale=(
                        f"観測 {len(rows)} 点で GP (RBF, noise=1.5·sd) を学習。"
                        f"期待改善量 EI={cand.ei:.4f}、予測 {target} = {cand.predicted:.3f} "
                        f"± {cand.sd:.3f}。探索は測定済みの範囲内に限定（外挿しない）。"
                    ),
                    params=params,
                    predicted={metric: cand.predicted, "sd": cand.sd, "ei": cand.ei},
                    metric=metric,
                    kind="bo",
                    proposed_by="mi propose",
                    model="GP-RBF (stdlib)",
                )
                proposals_out.append({"title": prop.title, "predicted": prop.predicted})
                if not dry_run:
                    path = proposal_mod.write(project.root, prop)
                    written.append(str(path))
        self.bus.publish("proposals.generated", project=project.name,
                         metric=metric, count=len(proposals_out))
        return {
            "project": project.name,
            "metric": metric,
            "direction": label,
            "observations": len(rows),
            "proposals": proposals_out,
            "written": written,
        }

    def cite(self, text: str, project_name: str = "", root_id: str = "") -> dict:
        """Resolve ``{{cite:KEY}}`` markers against the literature cache.

        Read-only: the cache is loaded from disk, no Zotero network call unless
        a key is missing *and* a backend is reachable. With no key at all we
        simply report ``backend_available=false``.
        """
        project = self.project(project_name, root_id)
        cache = literature_mod.load_cache(project.root)
        zotero = literature_mod.Zotero() if text else None
        available = zotero.available() if zotero is not None else False
        resolution = literature_mod.resolve(text or "", zotero=zotero, cache=cache)
        return {
            **resolution.as_dict(),
            "backend_available": available,
        }


def _start_recovery(app) -> None:
    """Adopt runs that outlived a previous server process.

    Only the active root: a workspace of many projects should not spawn a
    watcher thread per member for runs nobody is looking at. Switching roots
    re-reads the exec directories anyway, so nothing is lost.
    """
    from . import recovery as recovery_mod

    try:
        project = app.project()
    except Exception:  # noqa: BLE001 - recovery is best effort
        return
    watch = recovery_mod.Watch(project, app.bus)
    watch.start()
    app.recovery = watch


def _start_notifier(app) -> None:
    """Follow the bus and forward the three notification kinds.

    Off by default: no ~/.mi-harness/notifications.json means no thread and no
    requests. A missing file is a working configuration.
    """
    import threading
    from . import notify as notify_mod

    try:
        notifier = notify_mod.Notifier.from_config()
    except notify_mod.NotifyError as exc:
        print(f"notifier disabled: {exc}", file=sys.stderr)
        return
    if not notifier.enabled:
        return
    thread = threading.Thread(
        target=notify_mod.listen, args=(app.bus, notifier), name="mi-notify", daemon=True)
    thread.start()
    app.notifier_thread = thread
    print(f"notifier: {len(notifier.targets)} webhook(s)")


def _plugin_names() -> list[str]:
    from importlib import resources
    names = set()
    try:
        base = resources.files("mi").joinpath("plugins")
        for entry in base.iterdir():
            if entry.name.endswith(".py") and entry.name != "__init__.py":
                names.add(entry.name[:-3])
    except (ModuleNotFoundError, FileNotFoundError):
        pass
    names.add("generic")
    return sorted(names)


def _cloud_presets() -> list[dict]:
    """The cloud provider list the UI renders, without leaking anything secret."""
    return [
        {"id": pid, "label": p["label"], "env": p["env"], "api": p["api"]}
        for pid, p in agentconfig_mod.CLOUD_PROVIDERS.items()
    ]


def _local_presets() -> list[dict]:
    """The local-server presets the UI offers in its dropdown."""
    return [
        {"id": pid, "label": p["label"], "baseUrl": p["baseUrl"]}
        for pid, p in agentconfig_mod.LOCAL_PRESETS.items()
    ]


def runner_argv(project, stage, params) -> list[str]:
    from .. import runner
    from .. import policy
    fp = runner.fingerprint(project, stage, params, [])
    verdict = policy.check(project, stage, fp, 1)
    if not verdict.allowed:
        raise PermissionError(verdict.reason)
    return runner.build_argv(project, stage, project.targets[stage.target], params)


def _normalize_message(msg: dict) -> dict:
    """Flatten an AgentMessage into the shape the UI expects.

    The UI must not need to know about AgentMessage's content-block structure.
    We concatenate text blocks into ``text``, extract tool calls and tool
    results into their own fields, and surface ``stopReason`` for assistant
    messages. A string ``content`` is also valid (older messages).
    """
    role = msg.get("role", "")
    content = msg.get("content")
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    tool_result = None

    if isinstance(content, str):
        text_parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type", "")
            if btype == "text":
                text_parts.append(block.get("text", ""))
            elif btype == "toolCall":
                tool_calls.append({
                    "name": block.get("name", ""),
                    "arguments": block.get("arguments"),
                    "id": block.get("id", ""),
                })
    # Tool results arrive as a message with role "toolResult".
    if role == "toolResult":
        tool_result = {
            "name": msg.get("toolName", ""),
            "text": _extract_text(content),
            "isError": bool(msg.get("isError")),
        }
    stop = msg.get("stopReason") or None
    if stop in ("pending", "deferred"):
        stop = None
    return {
        "role": role,
        "text": "".join(text_parts),
        "toolCalls": tool_calls,
        "toolResult": tool_result,
        "stopReason": stop,
    }


def _extract_text(content) -> str:
    """Best-effort text extraction from a content field (string or list)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "".join(parts)
    return ""


def make_handler(app: App):
    web_root = resources.files("mi").joinpath("web")

    class Handler(BaseHTTPRequestHandler):
        server_version = "raraiya"

        def log_message(self, fmt, *args):
            pass  # quiet; the event bus is the log

        # ---------------------------------------------- helpers

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, status=200):
            self._send(status, json.dumps(payload, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            if not app.token:
                return True
            header = self.headers.get("Authorization", "")
            return header == f"Bearer {app.token}"

        def _identity(self):
            return identity_mod.resolve(
                headers={k: self.headers.get(k) for k in identity_mod.PROXY_HEADERS},
            )

        def _actor(self) -> str:
            return self._identity().name

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return {}

        # ---------------------------------------------- routing

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            project = query.get("project", "")
            root_id = query.get("root", "")

            try:
                if path == "/api/overview":
                    return self._json(app.overview(project, root_id))
                if path == "/api/status":
                    return self._json(app.status(project, root_id, self._identity()))
                if path == "/api/metrics":
                    return self._json(app.metrics(project, root_id))
                if path == "/api/series":
                    metric = query.get("metric")
                    if not metric:
                        return self._json({"error": "metric is required"}, 400)
                    return self._json(app.series(metric, project, query.get("method", ""), root_id))
                if path == "/api/proposals":
                    return self._json(app.proposals(project, root_id))
                if path.startswith("/api/proposals/") and path.endswith("/run"):
                    proposal_id = unquote(path[len("/api/proposals/"):-len("/run")])
                    return self._json(app.proposal_run_plan(proposal_id, project, root_id))
                if path == "/api/todo":
                    return self._json(app.todo(project, root_id))
                if path == "/api/activity":
                    try:
                        days = int(query.get("days", "30") or 30)
                    except ValueError:
                        return self._json({"error": "days must be an integer"}, 400)
                    return self._json(app.activity(days, project, root_id))
                if path == "/api/brief":
                    return self._json(app.brief(project, root_id))
                if path.startswith("/api/record/"):
                    detail = app.record(unquote(path[len("/api/record/"):]), project, root_id)
                    return self._json(detail or {"error": "not found"},
                                      200 if detail else 404)
                if path == "/api/workspaces":
                    return self._json(app.workspaces())
                if path == "/api/workspaces/browse":
                    return self._json(app.browse(query.get("path", "")))
                if path == "/api/settings":
                    return self._json(app.settings(project, root_id))
                if path == "/api/chat":
                    return self._json(app.chat_status())
                if path == "/api/chat/state":
                    return self._json(app.chat_state())
                if path == "/api/chat/messages":
                    return self._json(app.chat_messages())
                if path == "/api/chat/models":
                    return self._json(app.chat_models())
                if path == "/api/chat/sessions":
                    return self._json(app.chat_sessions())
                if path == "/api/agent":
                    return self._json(app.agent_config())
                if path == "/api/agent/models":
                    return self._json(app.agent_models())
                if path == "/api/notes":
                    return self._json(app.notes(project, root_id))
                if path.startswith("/api/notes/"):
                    note_id = unquote(path[len("/api/notes/"):])
                    note = app.note(project, note_id, root_id=root_id)
                    return self._json(note or {"error": "not found"}, 200 if note else 404)
                if path == "/api/tree":
                    return self._json(app.tree(project, query.get("path", ""), root_id))
                if path == "/api/file":
                    return self._json(app.file(project, query.get("path", ""), root_id))
                if path == "/api/jobs":
                    return self._json([j.as_dict() for j in app.queue.all()])
                if path.startswith("/api/jobs/"):
                    job = app.queue.get(unquote(path.rsplit("/", 1)[-1]))
                    return self._json(job.as_dict() if job else {"error": "not found"},
                                      200 if job else 404)
                if path == "/api/events/last-id":
                    return self._json({"last_id": app.bus.last_id})
                if path == "/api/events":
                    # EventSource reconnects send Last-Event-ID; fall back to it
                    # when the query string is absent. Without this, a proxy
                    # that strips the query on reconnect would replay the
                    # whole history.
                    last_id = query.get("last_id") or self.headers.get("Last-Event-ID") or 0
                    return self._sse(int(last_id), query)
                if path == "/api/storage":
                    return self._json(app.storage(project, root_id))
                if path == "/api/plugins":
                    return self._json(app.plugins())
                if path == "/api/nodes":
                    return self._json(app.nodes())
                if path == "/api/plan":
                    stage_param = query.get("stage", "")
                    if not stage_param:
                        return self._json({"error": "stage is required"}, 400)
                    try:
                        items = int(query.get("items", "1") or 1)
                    except ValueError:
                        return self._json({"error": "items must be an integer"}, 400)
                    stages = [s.strip() for s in stage_param.split(",") if s.strip()]
                    params = {k: v for k, v in (p.split("=", 1) for p in (query.get("params", "") or "").split(",") if "=" in p)}
                    return self._json(app.plan(stages, items=items, params=params,
                                               project_name=project, root_id=root_id))
                if path == "/api/verify":
                    return self._json(app.verify(query.get("plugin", ""), project, root_id))
                if path == "/api/cite":
                    return self._json(app.cite(query.get("text", ""), project, root_id))
            except proposal_mod.ProposalError as exc:
                return self._json({"error": str(exc)}, 422)
            except NotFound as exc:
                return self._json({"error": str(exc)}, 404)
            except manifest_mod.ManifestError as exc:
                return self._json({"error": str(exc)}, 404)
            except files_mod.PathError as exc:
                return self._json({"error": str(exc)}, 400)
            except storage_mod.StorageError as exc:
                return self._json({"error": str(exc)}, 409)
            except config_mod.ConfigError as exc:
                return self._json({"error": str(exc)}, 422)
            except ReadOnly as exc:
                return self._json({"error": str(exc)}, 403)
            except WorkspaceError as exc:
                return self._json({"error": str(exc)}, 404)
            except WorkspaceError as exc:
                return self._json({"error": str(exc)}, 404)

            self._static(path)

        def do_POST(self):
            if not self._authorized():
                return self._json({"error": "unauthorized"}, 401)
            path = urlparse(self.path).path
            body = self._body()
            try:
                if path == "/api/file":
                    return self._json(app.save_file(body))
                if path == "/api/workspaces/activate":
                    return self._json(app.activate_workspace(body.get("id", "")))
                if path == "/api/workspaces/reopen":
                    return self._json(app.reopen_workspace(body.get("id", "")))
                if path == "/api/workspaces/open":
                    return self._json(app.open_workspace(body))
                if path == "/api/settings":
                    return self._json(app.save_settings(body))
                if path == "/api/notes":
                    return self._json(app.create_note(body, self._actor()))
                if path.startswith("/api/notes/"):
                    return self._json(app.save_note(unquote(path[len("/api/notes/"):]), body))
                if path == "/api/workspace/members":
                    return self._json(app.add_member(body))
                if path == "/api/chat":
                    return self._json(app.chat(body))
                if path == "/api/agent":
                    return self._json(app.save_agent_config(body))
                if path == "/api/chat/answer":
                    return self._json(app.chat_answer(body))
                if path == "/api/chat/abort":
                    return self._json(app.chat_abort())
                if path == "/api/chat/new":
                    result = app.chat_new()
                    if "error" in result:
                        return self._json(result, 409)
                    return self._json(result)
                if path == "/api/chat/switch":
                    result = app.chat_switch(body)
                    if "error" in result:
                        return self._json(result, 409 if result["error"] == "agent not attached" else 400)
                    return self._json(result)
                if path == "/api/chat/model":
                    result = app.chat_set_model(body)
                    if "error" in result:
                        return self._json(result, 409 if result["error"] == "agent not attached" else 400)
                    return self._json(result)
                if path == "/api/chat/session/name":
                    result = app.chat_set_session_name(body)
                    if "error" in result:
                        return self._json(result, 409)
                    return self._json(result)
                if path == "/api/chat/session/delete":
                    result = app.chat_delete_session(body)
                    if "error" in result:
                        status = 400
                        return self._json(result, status)
                    return self._json(result)
                if path == "/api/jobs":
                    return self._json(app.submit(body, self._actor()))
                if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                    job_id = path.split("/")[-2]
                    return self._json(app.cancel(job_id))
                if path.startswith("/api/workspace/members/") and path.endswith("/remove"):
                    return self._json(app.remove_member({"name": unquote(path.split("/")[-2])}))
                if path == "/api/proposals/promote":
                    return self._json(app.proposals_promote(body, self._actor()))
                if path.startswith("/api/proposals/") and path.endswith("/run"):
                    proposal_id = unquote(path[len("/api/proposals/"):-len("/run")])
                    return self._json(app.proposal_run(proposal_id, body, self._actor()))
                if path == "/api/plan":
                    stages = body.get("stage") or []
                    if isinstance(stages, str):
                        stages = [stages]
                    if not stages:
                        return self._json({"error": "stage is required"}, 400)
                    try:
                        items = int(body.get("items", 1) or 1)
                    except (TypeError, ValueError):
                        return self._json({"error": "items must be an integer"}, 400)
                    query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    return self._json(app.plan(
                        stages, items=items, params=body.get("params") or {},
                        project_name=query.get("project", "") or body.get("project", ""),
                        root_id=query.get("root", "") or body.get("workspace", ""),
                    ))
                if path == "/api/collect":
                    query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    return self._json(app.collect(
                        project_name=query.get("project", "") or body.get("project", ""),
                        root_id=query.get("root", "") or body.get("workspace", ""),
                    ))
                if path == "/api/curate":
                    query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    return self._json(app.curate(
                        body,
                        project_name=query.get("project", "") or body.get("project", ""),
                        root_id=query.get("root", "") or body.get("workspace", ""),
                    ))
                if path == "/api/projects":
                    return self._json(app.create_project(body))
                if path == "/api/approve":
                    return self._json(app.approve(body))
                if path == "/api/propose":
                    return self._json(app.propose(body))
            except manifest_mod.ManifestError as exc:
                return self._json({"error": str(exc)}, 404)
            except files_mod.PathError as exc:
                return self._json({"error": str(exc)}, 400)
            except PermissionError as exc:
                return self._json({"error": str(exc)}, 403)
            except proposal_mod.ProposalError as exc:
                return self._json({"error": str(exc)}, 422)
            except NotFound as exc:
                return self._json({"error": str(exc)}, 404)
            except storage_mod.StorageError as exc:
                return self._json({"error": str(exc)}, 409)
            except config_mod.ConfigError as exc:
                return self._json({"error": str(exc)}, 422)
            except agentconfig_mod.AgentConfigError as exc:
                return self._json({"error": str(exc)}, 422)
            except ReadOnly as exc:
                return self._json({"error": str(exc)}, 403)
            except WorkspaceError as exc:
                return self._json({"error": str(exc)}, 404)
            return self._json({"error": "not found"}, 404)

        # ---------------------------------------------- SSE

        def _sse(self, last_id: int, query: dict):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            sub = app.bus.subscribe(last_id)
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                # Heartbeat: proxies (Cloudflare, Nginx) close idle streams
                # after ~100s. A comment line every 15s keeps the connection
                # alive without being visible to the EventSource parser.
                heartbeat_interval = 15.0
                while True:
                    event = sub.get(timeout=heartbeat_interval)
                    if event is None:
                        # Timeout: send a heartbeat comment and keep waiting.
                        try:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            break
                        continue
                    self.wfile.write(event.sse().encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                sub.close()

        # ---------------------------------------------- static

        def _static(self, path: str):
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = web_root.joinpath(*rel.split("/"))
            try:
                data = target.read_bytes()
            except (FileNotFoundError, IsADirectoryError, ValueError):
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            self._send(200, data, ctype)

    return Handler


def restore_last_workspace(app, given: list[str] | None = None) -> None:
    """Make the root remembered from the previous run active, if it still exists.

    It is added alongside any ``-w`` roots rather than replacing them, so the
    unit's default stays available if the user wants it back.

    Restoration only applies when the process was started with the same ``-w``
    roots as the run that saved the state. Otherwise an ad-hoc
    ``mi serve -w /tmp/x`` would silently open the resident service's workspace.
    """
    saved = state_mod.load()
    if [str(Path(p)) for p in (given or [])] != [str(Path(p)) for p in (saved.get("given") or [])]:
        return
    remembered = state_mod.remembered()
    if remembered is None:
        return
    try:
        root = app.spaces.open(remembered)
        app.spaces.activate(root.id)
    except WorkspaceError:
        return


def serve(root: Path | None = None, *, roots: list[Path] | None = None,
          host: str = "127.0.0.1", port: int = 8099,
          workers: int = 1, allow_write: bool = False, token: str = "",
          agent_command: str = "", restore: bool = True) -> None:
    agent = None
    if agent_command:
        from .agent import RpcAgent
        first = (roots[0] if roots else root) or Path.cwd()
        # The agent needs the bus, otherwise its chat events would have no way
        # to reach the browser.
        agent = _AgentProxy(agent_command, first)
    app = App(root, roots=roots, workers=workers, allow_write=allow_write,
              token=token, agent=agent)
    given_roots = [str(Path(p)) for p in (roots or [])]
    app.given_roots = given_roots
    if restore:
        restore_last_workspace(app, given_roots)
    # Record the root we actually started on, so the file is authoritative even
    # if the user never opens another folder.
    app._remember()
    _start_notifier(app)
    _start_recovery(app)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    mode = "read/write" if allow_write else "read-only"
    names = ", ".join(r.name for r in app.spaces.all())
    print(f"Raraiya serve {mode}: http://{host}:{port}/  ({names})")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("  listening beyond loopback: put this behind an authenticating proxy,",
              "or pass --token", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        app.queue.stop()
        if getattr(app, "recovery", None) is not None:
            app.recovery.stop()
        if getattr(app, "agent", None) is not None:
            try:
                app.agent.close()
            except Exception:
                pass
        httpd.server_close()


class _AgentProxy:
    """Construct the agent once the App (and therefore the bus) exists."""

    def __init__(self, command: str, root: Path):
        self._command = command
        self._root = root
        self._agent = None

    def _real(self):
        if self._agent is None:
            from .agent import RpcAgent
            # The bus is injected by App right after construction.
            self._agent = RpcAgent(self._command, self._root, bus=self._bus)
        return self._agent

    def attach(self, bus) -> None:
        self._bus = bus

    def __getattr__(self, name):
        return getattr(self._real(), name)
