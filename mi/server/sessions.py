"""List and delete Pi's on-disk sessions for a working directory.

Pi stores sessions as JSONL files under ``$PI_CODING_AGENT_DIR/sessions/``
(default ``~/.pi/agent/sessions/``). Each file's first line is a header with
``type``, ``version``, ``id``, ``timestamp``, and ``cwd``. The rest of the
file is the conversation.

The server uses this to populate the session picker in the UI and to delete
sessions the user no longer wants. We deliberately only read the first line
(the header) and rely on ``stat()`` for size/mtime — parsing the whole JSONL
would be wasteful and fragile.

Slug format (from Pi's session-format.md): drop the leading ``/``, replace
``/``, ``\\``, and ``:`` with ``-``, then wrap in ``--…--``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def agent_dir() -> Path:
    """The root of Pi's on-disk state: ``$PI_CODING_AGENT_DIR`` or ``~/.pi/agent``."""
    env = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".pi" / "agent"


def _slug(cwd: Path) -> str:
    """Pi's slug for a working directory: ``--<munged-path>--``."""
    text = str(cwd)
    if text.startswith("/"):
        text = text[1:]
    for ch in ("/", "\\", ":"):
        text = text.replace(ch, "-")
    return f"--{text}--"


def session_dir(cwd: Path) -> Path:
    """The per-cwd directory that holds session JSONL files."""
    return agent_dir() / "sessions" / _slug(cwd)


def list_for(cwd: Path) -> list[dict]:
    """List every session file for ``cwd``, newest first.

    Each entry is ``{id, path, name, started_at, updated_at, bytes, cwd}``.
    ``name`` is always ``""`` for v3 headers (the name is set via RPC and only
    available for the *current* session through ``get_state``). Unparsable
    files are skipped rather than raising — a corrupt session must not hide
    the rest of the list.
    """
    base = session_dir(cwd)
    if not base.is_dir():
        return []
    out: list[dict] = []
    for entry in base.iterdir():
        if not entry.is_file() or entry.suffix != ".jsonl":
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        header = _read_header(entry)
        if header is None:
            continue
        # The filename format is ``<timestamp>_<id>.jsonl``. Extract the id
        # from the stem so the UI can use it as a stable key.
        stem = entry.stem
        sid = stem.split("_", 1)[-1] if "_" in stem else stem
        out.append({
            "id": header.get("id") or sid,
            "path": str(entry),
            "name": "",  # v3 headers have no name; RPC get_state carries it
            "started_at": header.get("timestamp", ""),
            "updated_at": _iso(stat.st_mtime),
            "bytes": stat.st_size,
            "cwd": header.get("cwd", str(cwd)),
        })
    out.sort(key=lambda e: e["updated_at"], reverse=True)
    return out


def _read_header(path: Path) -> dict | None:
    """Read only the first line of a session JSONL and return it as a dict."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            first = fh.readline(4096)
    except OSError:
        return None
    if not first.strip():
        return None
    try:
        record = json.loads(first)
    except json.JSONDecodeError:
        return None
    if record.get("type") != "session":
        return None
    return record


def _iso(ts: float) -> str:
    """Format a POSIX timestamp as ISO 8601 (UTC)."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def delete(path: Path, cwd: Path) -> None:
    """Delete a session file after verifying it lives inside ``session_dir(cwd)``.

    A path that escapes the session directory raises ``ValueError`` — the UI
    passes user input here, so containment is a security boundary, not a
    courtesy. ``unlink(missing_ok=True)`` makes the call idempotent.
    """
    target = Path(path).resolve()
    base = session_dir(cwd).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"{path} is not inside {base}") from exc
    target.unlink(missing_ok=True)
