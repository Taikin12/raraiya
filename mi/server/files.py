"""File access scoped to a project.

This is the part of the server that hands out source files, so the rules are
explicit rather than clever:

* **Paths are lexical.** A request path is joined to the project root and
  normalised without resolving symlinks. That keeps the identity of a path
  stable ("data" stays "data") and makes the containment check a plain string
  check on normalised paths.
* **Reads may follow a symlink out of the tree.** Sharing a data directory
  between projects is a normal layout. The link itself must live inside the
  project.
* **Writes may not.** A write is refused if the target is a symlink or if its
  real location is outside the project, so a stray link cannot turn "save in the
  editor" into an arbitrary file write.
* Binary and oversized files are reported as errors, not streamed.
"""

from __future__ import annotations

import hashlib
import mimetypes
import posixpath
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".mi", "execs", ".mypy_cache", ".ruff_cache",
}
SKIP_SUFFIXES = {".pyc", ".pyo", ".hdf5", ".save", ".npy", ".npz", ".wfc1", ".wfc2"}


class PathError(RuntimeError):
    pass


@dataclass
class Entry:
    name: str
    path: str          # lexical path relative to the project root
    kind: str          # "dir" | "file"
    size: int = 0
    editable: bool = False
    link: bool = False

    def as_dict(self) -> dict:
        return {
            "name": self.name, "path": self.path, "kind": self.kind,
            "size": self.size, "editable": self.editable, "link": self.link,
        }


def normalise(rel: str) -> str:
    """Normalise a request path to a clean, relative POSIX path."""
    rel = (rel or "").replace("\\", "/").strip()
    rel = rel.lstrip("/")
    if not rel:
        return ""
    normalised = posixpath.normpath(rel)
    if normalised in ("", "."):
        return ""
    if normalised.startswith("../") or normalised == "..":
        raise PathError(f"{rel!r} escapes the project root")
    return normalised


def inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def resolve_read(root: Path, rel: str) -> Path:
    rel = normalise(rel)
    lexical = root / rel if rel else root
    if not inside(root, lexical.parent if lexical.parent.exists() else root):
        raise PathError(f"{rel!r} escapes the project root")
    if lexical.is_symlink() and not inside(root, lexical.parent):
        raise PathError(f"{rel!r} escapes the project root")
    return lexical


def resolve_write(root: Path, rel: str) -> Path:
    rel = normalise(rel)
    if not rel:
        raise PathError("a file path is required")
    lexical = root / rel
    if lexical.is_symlink():
        raise PathError("refusing to write through a symlink")
    real = lexical.parent.resolve() / lexical.name if lexical.parent.exists() else lexical
    if not inside(root, real):
        raise PathError(f"{rel!r} escapes the project root")
    return lexical


def is_editable(path: Path) -> bool:
    if path.suffix.lower() in SKIP_SUFFIXES:
        return False
    try:
        return path.is_file() and path.stat().st_size <= MAX_BYTES
    except OSError:
        return False


def list_dir(root: Path, rel: str = "") -> list[Entry]:
    rel = normalise(rel)
    directory = root / rel if rel else root
    if not directory.is_dir():
        raise PathError(f"{rel!r} is not a directory")

    entries: list[Entry] = []
    for child in sorted(directory.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if child.name in SKIP_DIRS or child.name.startswith("."):
            continue
        entry_rel = f"{rel}/{child.name}" if rel else child.name
        link = child.is_symlink()
        if child.is_dir():
            entries.append(Entry(child.name, entry_rel, "dir", link=link))
        elif child.is_file():
            if child.suffix.lower() in SKIP_SUFFIXES:
                continue
            try:
                size = child.stat().st_size
            except OSError:
                continue
            entries.append(Entry(child.name, entry_rel, "file", size, is_editable(child), link))
        # broken symlink or special file: not shown
    return entries


def read_file(root: Path, rel: str) -> dict:
    path = resolve_read(root, rel)
    if not path.is_file():
        raise PathError(f"{rel!r} is not a file")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise PathError(f"{rel!r} is {size} bytes (limit {MAX_BYTES})")
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        raise PathError(f"{rel!r} looks binary")
    return {
        "path": normalise(rel),
        "text": data.decode("utf-8", errors="replace"),
        "size": size,
        "editable": is_editable(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "mime": mimetypes.guess_type(path.name)[0] or "text/plain",
    }


def write_file(root: Path, rel: str, text: str, *, expect_sha: str | None = None) -> dict:
    """Write a file, optionally only if it is unchanged since it was read.

    The sha check is the cheap version of "do not clobber someone else's edit":
    it catches a stale editor buffer without pretending to be a lock.
    """
    path = resolve_write(root, rel)
    if path.exists():
        if not path.is_file():
            raise PathError(f"{rel!r} is not a regular file")
        current = hashlib.sha256(path.read_bytes()).hexdigest()
        if expect_sha and expect_sha != current:
            raise PathError("file changed since it was read; reload before saving")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode()
    path.write_bytes(data)
    return {
        "path": normalise(rel),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
