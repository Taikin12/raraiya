"""A workspace is a set of projects.

Without this, the harness knows exactly one project at a time: the one whose
``mi.toml`` is above the current directory. That is fine for a single study and
useless for an ecosystem, where the questions are "what projects exist", "which
ones have stale results", and "who is proposing what".

A workspace is a directory containing ``mi.workspace.toml``::

    [workspace]
    name = "materials"
    members = ["alpha", "hydrogenEmbrittlement", "gamma"]

Members are directories with their own ``mi.toml``. They stay independent — no
shared state, no ordering, no inheritance — so a project can be used on its own
and still show up here.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import manifest
from .manifest import ManifestError, Project

WORKSPACE_FILE = "mi.workspace.toml"


@dataclass
class Member:
    path: Path
    project: Project | None = None
    error: str = ""

    @property
    def name(self) -> str:
        if self.project:
            return self.project.name
        return self.path.name

    @property
    def ok(self) -> bool:
        return self.project is not None


@dataclass
class Workspace:
    root: Path
    name: str
    members: list[Member] = field(default_factory=list)

    def get(self, name: str) -> Member | None:
        """Look up by directory name first, then by declared project name."""
        for member in self.members:
            if member.path.name == name:
                return member
        for member in self.members:
            if member.name == name:
                return member
        return None


def find(start: Path | str | None = None) -> Path | None:
    env = os.getenv("MI_WORKSPACE")
    if env:
        path = Path(env).expanduser().resolve()
        return path if (path / WORKSPACE_FILE).is_file() else None
    cur = Path(start or os.getcwd()).expanduser().resolve()
    for path in (cur, *cur.parents):
        if (path / WORKSPACE_FILE).is_file():
            return path
    return None


def load(path: Path | str | None = None) -> Workspace:
    root = Path(path).resolve() if path else find()
    if root is None:
        raise ManifestError(f"no {WORKSPACE_FILE} found")
    file = root / WORKSPACE_FILE
    if not file.is_file():
        raise ManifestError(f"{file} not found")
    with file.open("rb") as fh:
        data = tomllib.load(fh)
    section = data.get("workspace") or {}
    name = section.get("name") or root.name
    members = section.get("members") or []
    if not isinstance(members, list) or not members:
        raise ManifestError(f"{file} needs a non-empty [workspace] members list")

    workspace = Workspace(root=root, name=name)
    for entry in members:
        member_path = (root / str(entry)).resolve()
        if not member_path.is_dir():
            workspace.members.append(Member(path=member_path, error="directory not found"))
            continue
        try:
            workspace.members.append(Member(path=member_path, project=manifest.load(member_path)))
        except ManifestError as exc:
            workspace.members.append(Member(path=member_path, error=str(exc)))
    return workspace


def add_member(root: Path, name: str) -> Path:
    ws = load(root)
    names = [m.path.name for m in ws.members]
    if name in names:
        raise ManifestError(f"{name} is already a member")
    candidate = root / name
    if not (candidate / "mi.toml").is_file():
        raise ManifestError(f"{candidate}/mi.toml not found")
    # Two members with the same [project] name would make every lookup
    # ambiguous (which alpha?), so refuse rather than pick one silently.
    try:
        incoming = manifest.load(candidate)
    except ManifestError as exc:
        raise ManifestError(f"{name}: {exc}") from exc
    taken = {m.name: m.path.name for m in ws.members}
    if incoming.name in taken:
        raise ManifestError(
            f"{name} declares project name {incoming.name!r}, already used by "
            f"{taken[incoming.name]!r}; rename it in {name}/mi.toml"
        )
    return write(root, ws.name, [*names, name])


def remove_member(root: Path, name: str) -> Path:
    ws = load(root)
    names = [m.path.name for m in ws.members if m.path.name != name]
    if len(names) == len(ws.members):
        raise ManifestError(f"{name} is not a member")
    if not names:
        raise ManifestError("a workspace needs at least one member")
    return write(root, ws.name, names)


def set_name(root: Path, name: str) -> Path:
    ws = load(root)
    return write(root, name, [m.path.name for m in ws.members])


def write(path: Path, name: str, members: list[str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    file = path / WORKSPACE_FILE
    lines = ["[workspace]", f'name = "{name}"', "members = ["]
    lines += [f'  "{m}",' for m in members]
    lines += ["]", ""]
    file.write_text("\n".join(lines))
    return file
