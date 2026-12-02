"""Where a project's data lives, and whether those places are really there.

The harness assumes nothing about locality: ``result_dir`` and ``native_dir`` may
be absolute paths on a mounted filesystem (a NAS, a scratch volume). What goes
wrong in that setup is specific and expensive: when the mount is missing, the
directory still exists on the root filesystem, so writes quietly fill the system
disk instead of failing.

``require_mount`` is the opt-in answer. A project that sets it refuses to run or
ingest unless its configured directories are mount points. Projects that stay
local are unaffected.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .manifest import Project

DIRS = ("result_dir", "native_dir")


class StorageError(RuntimeError):
    pass


def resolve(project: Project, name: str) -> Path:
    """An absolute configured path stays absolute; a relative one is per-project."""
    value = getattr(project, name, "") or ""
    path = Path(value).expanduser()
    return path if path.is_absolute() else project.root / path


def _anchor(path: Path) -> Path:
    """The nearest existing directory at or above ``path``.

    A mount that is down leaves an empty directory behind, so we must test the
    anchor, not the leaf: if ``/mnt/nas`` is not mounted, ``/mnt/nas/her`` still
    "exists" on the root filesystem.
    """
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def describe(path: Path) -> dict:
    anchor = _anchor(path)
    entry = {
        "path": str(path),
        "anchor": str(anchor),
        "exists": path.exists(),
        "writable": os.access(anchor, os.W_OK),
        "mount": os.path.ismount(anchor),
        "free_bytes": None,
        "total_bytes": None,
    }
    try:
        usage = shutil.disk_usage(anchor)
        entry["free_bytes"] = usage.free
        entry["total_bytes"] = usage.total
    except OSError:
        pass
    return entry


def report(project: Project) -> dict:
    entries = []
    for name in DIRS:
        value = getattr(project, name, "") or ""
        if not value:
            continue
        entry = describe(resolve(project, name))
        entry["name"] = name
        entries.append(entry)

    problems: list[str] = []
    if getattr(project, "require_mount", False):
        for entry in entries:
            if not entry["mount"]:
                problems.append(
                    f"{entry['name']} ({entry['path']}) はマウントされていません"
                )
            elif not entry["writable"]:
                problems.append(f"{entry['name']} ({entry['path']}) に書き込めません")
    return {
        "project": project.name,
        "require_mount": bool(getattr(project, "require_mount", False)),
        "entries": entries,
        "problems": problems,
    }


def ensure(project: Project) -> None:
    """Raise when a project that requires a mount would write to the root disk."""
    result = report(project)
    if result["problems"]:
        raise StorageError("; ".join(result["problems"]))
