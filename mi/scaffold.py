"""Create a project that a human can fill in.

``mi new`` exists so that joining the ecosystem costs one command and produces
something that already runs: a manifest, a plugin stub, a README that says what
to edit, and a passing ``mi status``. An empty-but-valid project is a much better
starting point than a document describing one.
"""

from __future__ import annotations

from pathlib import Path

MANIFEST = '''# {name} — mi.toml
# See https://github.com/Taikin12/mi-harness for the schema.

[project]
name = "{name}"
# Start with the generic plugin so `mi run` / `mi ingest` work immediately.
# Once you need custom parsing, set plugin = "{plugin}" and fill in
# plugins/{plugin}.py.
plugin = "generic"
result_dir = "runs"

[targets.local]
kind = "local"

[stages.run]
cmd = "python3 scripts/run.py"
est_min_per_item = 1
params = {{ outputs = ["out/*.json"] }}
'''

PLUGIN = '''"""Parsing and validation for {name}.

Two hooks matter:

* ``split`` turns one execution's native output into records.
* ``validate`` rejects values that are physically impossible, with a reason.

Until you write them, ``mi ingest run`` imports JSON files one-to-one via the
generic plugin, which is enough to try the rest of the harness.
"""

from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record


class {cls}(Plugin):
    name = "{plugin}"

    #: which direction is best for each metric: "abs" (|x| -> 0), "min", "max"
    better = {{}}

    def split(self, ctx: ExecContext) -> list[Record]:
        return []

    def validate(self, record: Record) -> list[str]:
        return []


PLUGIN = {cls}()
'''

SCRIPT = '''#!/usr/bin/env python3
"""Placeholder stage. Replace with the real computation.

Whatever it does, write small JSON results: the harness turns them into records
(one file per result for the generic plugin; many-to-one via a custom plugin).
"""
import json
import pathlib

out = pathlib.Path("out")
out.mkdir(exist_ok=True)
(out / "example.json").write_text(json.dumps({"example_metric": 1.0}, indent=2) + "\\n")
print("wrote out/example.json")
'''

README = '''# {name}

A mi-harness project. Start by reading `mi.toml`, then:

```bash
mi status
mi plan run
mi run run            # replace scripts/run.py first
mi ingest run         # or import existing output without running
mi records
mi report --out note.md
```

Edit `plugins/{plugin}.py` to control how native output becomes records and what
counts as a plausible value, then set `plugin = "{plugin}"` in `mi.toml`.
'''


def _cls(plugin: str) -> str:
    return "".join(part.capitalize() for part in plugin.replace("-", "_").split("_")) + "Plugin"


def create(root: Path, name: str, *, plugin: str | None = None, force: bool = False) -> list[Path]:
    plugin = plugin or name
    root = root.resolve()
    manifest = root / "mi.toml"
    if manifest.exists() and not force:
        raise FileExistsError(f"{manifest} already exists")

    written: list[Path] = []
    files = {
        "mi.toml": MANIFEST.format(name=name, plugin=plugin),
        f"plugins/{plugin}.py": PLUGIN.format(name=name, plugin=plugin, cls=_cls(plugin)),
        "scripts/run.py": SCRIPT,
        "README.md": README.format(name=name, plugin=plugin),
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        written.append(path)

    (root / "runs").mkdir(exist_ok=True)
    (root / "out").mkdir(exist_ok=True)
    (root / ".gitignore").write_text("**/out/\n.mi/\nexecs/\n")
    written.append(root / ".gitignore")
    return written
