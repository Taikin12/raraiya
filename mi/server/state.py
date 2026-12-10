"""Remember the workspace the user last opened.

Opened roots live in memory, so a restart dropped them and the viewer came back
on whatever ``-w`` said. Persisting one path is the smallest thing that makes
"come back where I was" true: it is the user's own directory, it contains no
records, and losing it is merely annoying.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..nodes import CONFIG_DIR

STATE_FILE = "server-state.json"


def path() -> Path:
    return CONFIG_DIR / STATE_FILE


def load() -> dict:
    try:
        return json.loads(path().read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save(active: str, roots: list[str], given: list[str] | None = None) -> None:
    """Write atomically; a read-only home must not break the server.

    ``given`` records the roots the process was started with (-w). Restoring is
    only correct for the same service: a one-off `mi serve -w /tmp/x` must not
    inherit the workspace remembered by the resident unit.
    """
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        target = path()
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"active": active, "roots": list(roots),
                        "given": list(given or [])}, ensure_ascii=False, indent=1) + "\n"
        )
        os.replace(tmp, target)
    except OSError:
        pass


def remembered() -> Path | None:
    """The last active root, if it still exists."""
    active = (load().get("active") or "").strip()
    if not active:
        return None
    candidate = Path(active).expanduser()
    try:
        return candidate if candidate.is_dir() else None
    except OSError:
        return None
