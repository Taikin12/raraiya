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
    """One opened root directory.

    ``kind`` is what the directory turned out to be:

    * ``workspace`` — has ``mi.workspace.toml`` (several projects)
    * ``project``   — has ``mi.toml`` (one project)
    * ``bare``      — neither. Opened as a plain folder, the way an editor opens
      any directory. Files and the editor work; records, stages and proposals
      are simply empty because there is no manifest to read.
    """

    id: str
    path: Path
    name: str
    kind: str = "project"
    members: list[dict] = field(default_factory=list)
    workspace: workspace_mod.Workspace | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        if self.error:
            return False
        return self.kind == "bare" or bool(self.members)

    def as_dict(self, active: str) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "path": str(self.path),
            "kind": self.kind,
            "active": self.id == active,
            "ok": self.ok,
            "error": self.error,
            "members": self.members,
        }


def _ident(path: Path) -> str:
    """Stable, readable id from the directory name; disambiguate by suffix."""
    return path.name or "root"


def load_root(path: Path, *, require_manifest: bool = False) -> Root:
    path = path.resolve()
    if not path.is_dir():
        return Root(id=_ident(path), path=path, name=path.name, error="directory not found")
    try:
        ws = workspace_mod.load(path)
        members = [
            {"name": m.name, "path": str(m.path), "ok": m.ok, "error": m.error,
             "plugin": m.project.plugin if m.ok else ""}
            for m in ws.members
        ]
        return Root(id=_ident(path), path=path, name=ws.name, kind="workspace",
                    members=members, workspace=ws)
    except manifest_mod.ManifestError:
        pass
    try:
        project = manifest_mod.load(path)
        members = [{"name": project.name, "path": str(project.root), "ok": True,
                    "error": "", "plugin": project.plugin}]
        return Root(id=_ident(path), path=path, name=project.name, kind="project",
                    members=members)
    except manifest_mod.ManifestError as exc:
        if require_manifest:
            return Root(id=_ident(path), path=path, name=path.name, error=str(exc))
        # Any directory can be opened as files, like an editor does. There is
        # just no manifest, so there are no stages or records to show.
        return Root(id=_ident(path), path=path, name=path.name, kind="bare")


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

    def open(self, path: Path, *, require_manifest: bool = False) -> Root:
        """Open a directory.

        Any existing directory can be opened, which is what makes "open folder"
        feel like an editor. ``require_manifest`` is for callers that need a
        real project (the member-add flow), not for the picker.
        """
        root = load_root(Path(path), require_manifest=require_manifest)
        if not root.ok:
            raise WorkspaceError(f"{root.path}: {root.error}")
        taken = root.id
        index = 2
        while taken in self._roots and self._roots[taken].path != root.path:
            taken = f"{root.id}-{index}"
            index += 1
        root.id = taken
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
        if root.kind == "bare":
            # A bare folder: files and editor work, there is just nothing
            # declared. A synthetic Project keeps the rest of the server from
            # special-casing "no manifest" in a dozen places.
            return manifest_mod.Project(
                name=root.name, root=root.path, result_dir="runs", native_dir="native",
                targets={"local": manifest_mod.Target(name="local")},
                stages={}, plugin="generic", raw={},
            )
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
