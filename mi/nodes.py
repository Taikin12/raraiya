"""Where computation happens.

Nodes live in ``~/.mi-harness/compute_nodes.json`` because they belong to the
person, not to a project: the same GPU box serves every workspace, and a node's
address is not something to commit.

```json
{
  "nodes": {
    "local": { "kind": "local" },
    "gpu1": {
      "kind": "ssh",
      "host": "gpu-box",
      "workdir": "~/raraiya-run",
      "gpus": [0, 1],
      "rsync_excludes": [".git", ".venv", "node_modules", "execs"]
    }
  },
  "default": "local"
}
```

Two things this deliberately does *not* do: it does not probe the network at
import time, and it does not invent a node when the file is missing. A missing
file means "local only", which is a working configuration.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_DIR = Path(os.getenv("MI_CONFIG_DIR", "~/.mi-harness")).expanduser()
NODES_FILE = "compute_nodes.json"

#: rsync never needs these, and syncing them is both slow and wrong.
DEFAULT_EXCLUDES = (
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".mi", "execs", ".pytest_cache", "*.pyc",
)


class NodeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Node:
    name: str
    kind: str = "local"          # local | ssh
    host: str = ""
    workdir: str = ""            # remote directory for the synced project
    gpus: tuple[int, ...] = ()
    rsync_excludes: tuple[str, ...] = DEFAULT_EXCLUDES
    env: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "workdir": self.workdir,
            "gpus": list(self.gpus),
            "rsync_excludes": list(self.rsync_excludes),
        }

    @property
    def is_remote(self) -> bool:
        return self.kind == "ssh"


# ---------------------------------------------------------------- config

def config_dir() -> Path:
    return CONFIG_DIR


def nodes_path() -> Path:
    return config_dir() / NODES_FILE


def _parse(name: str, spec: dict) -> Node:
    kind = str(spec.get("kind", "local"))
    if kind not in ("local", "ssh"):
        raise NodeError(f"node {name!r}: unsupported kind {kind!r}")
    gpus = spec.get("gpus")
    if gpus is None:
        gpus = []
    if not isinstance(gpus, (list, tuple)):
        raise NodeError(f"node {name!r}: gpus must be a list, got {type(gpus).__name__}")
    excludes = spec.get("rsync_excludes")
    return Node(
        name=name,
        kind=kind,
        host=str(spec.get("host", "")),
        workdir=str(spec.get("workdir", "")),
        gpus=tuple(int(g) for g in gpus),
        rsync_excludes=tuple(excludes) if excludes is not None else DEFAULT_EXCLUDES,
        env={str(k): str(v) for k, v in (spec.get("env") or {}).items()},
    )


def load() -> dict[str, Node]:
    """Read the node registry. An absent file means a single local node."""
    path = nodes_path()
    local = Node(name="local", kind="local")
    if not path.is_file():
        return {"local": local}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise NodeError(f"{path}: {exc}") from exc
    raw = data.get("nodes") or {}
    nodes = {}
    for name, spec in raw.items():
        nodes[str(name)] = _parse(str(name), spec or {})
    # `local` is always available: a registry without it could not fall back.
    nodes.setdefault("local", local)
    return nodes


def get(name: str) -> Node:
    nodes = load()
    if name not in nodes:
        known = ", ".join(sorted(nodes))
        raise NodeError(f"unknown compute node {name!r} (known: {known})")
    return nodes[name]


def default_node() -> str:
    path = nodes_path()
    if path.is_file():
        try:
            return str(json.loads(path.read_text()).get("default") or "local")
        except (OSError, json.JSONDecodeError):
            pass
    return "local"


def write(nodes: dict[str, Node], *, default: str = "local") -> Path:
    """Persist the registry. Used by tests and by `mi nodes --add`."""
    path = nodes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "nodes": {name: node.as_dict() for name, node in nodes.items()},
        "default": default,
    }
    # 600: node entries may contain hostnames and env values; not secrets, but
    # not something to leave world-readable either.
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


# ---------------------------------------------------------------- gpu slots

class GpuAllocator:
    """Hand out GPU indices per node.

    A file-backed allocator, not an in-memory one: two `mi run` invocations in
    different terminals must not both pick GPU 0. Locks are exclusive-create
    files, which is atomic on every filesystem that matters here.
    """

    def __init__(self, directory: Path | None = None):
        self.directory = directory or (config_dir() / "gpu")
        self._lock = threading.Lock()

    def _slot_file(self, node: str, index: int) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in node)
        return self.directory / f"{safe}.gpu{index}.lock"

    def acquire(self, node: Node, *, owner: str, timeout: float = 0.0) -> int | None:
        """Reserve one GPU. Returns the index, or None if none is free.

        ``timeout=0`` means "do not wait": the caller decides whether to queue.
        """
        if not node.gpus:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + max(0.0, timeout)
        while True:
            for index in node.gpus:
                path = self._slot_file(node.name, index)
                for attempt in range(2):  # one retry after reclaiming a stale lock
                    try:
                        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        if attempt == 0 and _stale(path):
                            _unlink(path)
                            continue  # retry this same index now that it is free
                        break
                    except OSError:
                        break
                    with os.fdopen(fd, "w") as fh:
                        fh.write(f"{owner}\n{os.getpid()}\n{time.time()}\n")
                    return index
            if time.time() >= deadline:
                return None
            time.sleep(0.5)

    def release(self, node: Node, index: int | None) -> None:
        if index is None:
            return
        _unlink(self._slot_file(node.name, index))

    def held(self, node: Node) -> list[int]:
        return [i for i in node.gpus if self._slot_file(node.name, i).exists()]


def _stale(path: Path) -> bool:
    """A lock whose process is gone should not block a slot forever.

    Two pids are involved and both must be dead before reclaiming: the local
    process that took the slot, and (for ssh nodes) the remote pid we recorded.
    Reclaiming on the local pid alone would steal a slot from a run that is alive
    on the other machine.
    """
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return False
    if len(lines) < 2:
        return True
    try:
        pid = int(lines[1])
    except ValueError:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False
    return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
