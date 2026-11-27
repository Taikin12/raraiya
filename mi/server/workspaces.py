"""Several workspaces, one server.

code-server lets you open any folder; that is not safe here, because the file
API would then read anything the process can read. Instead the server is started
with a list of *allowed* roots and the UI switches between them. Adding a root
is a deliberate act (a flag, or an edit to the server's config), not a click.

A workspace here is either a directory with ``mi.workspace.toml`` (several
projects) or a single project directory with ``mi.toml``. Both behave the same
from the UI's point of view: a set of projects you can switch between.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .. import manifest as manifest_mod
from .. import workspace as workspace_mod


class WorkspaceError(RuntimeError):
    pass


@dataclass
class Root:
    """One opened root directory."""

    id: str
    path: Path
    name: str
    members: list[dict] = field(default_factory=list)
    workspace: workspace_mod.Workspace | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.members)

    def as_dict(self, active: str) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "path": str(self.path),
            "active": self.id == active,
            "ok": self.ok,
            "error": self.error,
            "members": self.members,
        }


def _ident(path: Path) -> str:
    """Stable, readable id from the directory name; disambiguate by suffix."""
    return path.name or "root"


def load_root(path: Path) -> Root:
    path = path.resolve()
    try:
        ws = workspace_mod.load(path)
        members = [
            {"name": m.name, "path": str(m.path), "ok": m.ok, "error": m.error,
             "plugin": m.project.plugin if m.ok else ""}
            for m in ws.members
        ]
        return Root(id=_ident(path), path=path, name=ws.name, members=members, workspace=ws)
    except manifest_mod.ManifestError:
        pass
    try:
        project = manifest_mod.load(path)
        members = [{"name": project.name, "path": str(project.root), "ok": True,
                    "error": "", "plugin": project.plugin}]
        return Root(id=_ident(path), path=path, name=project.name, members=members)
    except manifest_mod.ManifestError as exc:
        return Root(id=_ident(path), path=path, name=path.name, error=str(exc))


class Workspaces:
    def __init__(self, paths: list[Path]):
        if not paths:
            raise WorkspaceError("at least one root is required")
        self._roots: dict[str, Root] = {}
        for raw in paths:
            root = load_root(Path(raw))
            if root.id in self._roots:  # same directory name; keep both
                index = 2
                while f"{root.id}-{index}" in self._roots:
                    index += 1
                root.id = f"{root.id}-{index}"
            self._roots[root.id] = root
        self._active = next(iter(self._roots))

    # -------------------------------------------------- queries

    @property
    def active(self) -> Root:
        return self._roots[self._active]

    @property
    def active_id(self) -> str:
        return self._active

    def all(self) -> list[Root]:
        return list(self._roots.values())

    def get(self, root_id: str) -> Root | None:
        return self._roots.get(root_id)

    def as_dict(self) -> dict:
        return {
            "active": self._active,
            "roots": [r.as_dict(self._active) for r in self._roots.values()],
        }

    # -------------------------------------------------- mutation

    def activate(self, root_id: str) -> Root:
        if root_id not in self._roots:
            raise WorkspaceError(f"unknown workspace {root_id!r}")
        root = self._roots[root_id]
        if not root.ok:
            raise WorkspaceError(f"{root.name}: {root.error}")
        self._active = root_id
        return root

    def open(self, path: Path) -> Root:
        """Add a root. Only allowed paths are reachable, by construction."""
        root = load_root(Path(path))
        if not root.ok:
            raise WorkspaceError(f"{root.path}: {root.error}")
        if root.id in self._roots:
            self._roots[root.id] = root
        else:
            self._roots[root.id] = root
        return root

    def reopen(self, root_id: str) -> Root:
        """Re-read a root after its files changed on disk."""
        root = self._roots.get(root_id)
        if root is None:
            raise WorkspaceError(f"unknown workspace {root_id!r}")
        fresh = load_root(root.path)
        fresh.id = root_id
        self._roots[root_id] = fresh
        return fresh

    def project(self, root_id: str, project_name: str = "") -> manifest_mod.Project:
        root = self._roots.get(root_id) or self.active
        if not root.ok:
            raise WorkspaceError(f"{root.name}: {root.error}")
        if root.workspace is not None:
            if not project_name:
                first = next((m for m in root.workspace.members if m.ok), None)
                if first is None:
                    raise WorkspaceError(f"{root.name}: no usable project")
                return first.project
            member = root.workspace.get(project_name)
            if member is None or not member.ok:
                raise WorkspaceError(f"{root.name}: unknown project {project_name!r}")
            return member.project
        return manifest_mod.load(root.path)
