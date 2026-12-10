"""Content-addressed references to the files a record came from.

A record has to survive the machine that produced it. A path alone cannot do
that: it says nothing about whether the file is still the one behind the
numbers, and an absolute path breaks the moment the project moves or lives on a
mounted volume.

So an artifact is ``{name, path, sha256, bytes}``. ``path`` is project-relative
when the file is inside the project (empty when it is not), and the hash is the
identity. Nothing here is required for old records: an empty ``artifacts`` list
is valid.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

CHUNK = 1 << 20


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def describe(path: Path, root: Path) -> dict | None:
    """Describe a file, or None when it is not a regular file.

    ``path`` is relative to ``root`` when possible. A file outside the project is
    still described by name and hash; a relative path with ``..`` would be an
    escape in the record, so it is left empty.
    """
    path = Path(path)
    if not path.is_file():
        return None
    try:
        relative = path.resolve().relative_to(Path(root).resolve())
        rel = relative.as_posix()
    except (OSError, ValueError):
        rel = ""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    return {"name": path.name, "path": rel, "sha256": sha256(path), "bytes": size}


def verify(project_root: Path, wanted: dict) -> str:
    """Return a problem description for a stored artifact, or "" when fine."""
    rel = (wanted or {}).get("path") or ""
    digest = (wanted or {}).get("sha256") or ""
    if not rel or not digest:
        return "artifact has no path or hash"
    target = Path(project_root) / rel
    if not target.is_file():
        return f"artifact missing: {rel}"
    try:
        actual = sha256(target)
    except OSError as exc:
        return f"artifact unreadable: {rel} ({exc})"
    if actual != digest:
        return f"artifact changed: {rel}"
    return ""
