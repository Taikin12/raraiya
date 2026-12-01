# Adding a project

`mi` works for any folder that has a `mi.toml`. A project needs three things:

1. **stages** — the commands that produce results
2. **a plugin** — how to turn native output into records (only if the output is
   not already one-JSON-per-result)
3. **a target** — where the command runs (local, ssh, docker)

## 1. Start from an example

```bash
cp -r examples/screening my-project
cd my-project
```

Edit `mi.toml`:

```toml
[project]
name = "my-project"
plugin = "generic"     # switch to a custom plugin later
result_dir = "runs"

[targets.machine]
kind = "ssh"
host = "compute"        # an ssh alias from ~/.ssh/config
workdir = "~/my-project"
prefix = ["bash", "-lc"]

[stages.calculate]
cmd = "python scripts/run.py --input {input}"
target = "machine"
est_min_per_item = 5
```

## 2. Describe the cost honestly

`est_min_per_item` is per item, not per invocation, and it is what the policy
uses to decide whether a run needs human approval. If a DFT relaxation takes an
hour, say so:

```toml
[stages.dft]
cmd = "bash scripts/run_dft.sh {targets}"
target = "machine"
heavy = true
est_min_per_item = 60
```

Stage parameters are available as `{name}` placeholders in `cmd`. Offsets are
also pulled from the project where possible (`{targets}` becomes the surface or
input names found on disk), and `--set key=value` overrides anything at the
command line.

## 3. Plugins, only when needed

If one execution produces one result file with a flat set of numbers, the
`generic` plugin is enough: every numeric field becomes a metric.

If one execution produces many results (a batch screening run), or if you need
to reject physically impossible values, write a plugin:

```python
from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record, RecordError

class MyPlugin(Plugin):
    name = "mine"
    better = {"energy": "min", "yield": "max"}

    def split(self, ctx: ExecContext) -> list[Record]:
        return [
            Record(
                project=ctx.project_root.name,
                record=f"{ctx.stage}/{path.stem}",
                stage=ctx.stage,
                params={"source": str(path)},
                metrics=[Metric("energy", value, "eV")],
                exec_id=ctx.exec_id,
            )
            for path in ctx.native("out/*.json")
        ]

    def validate(self, record: Record) -> list[str]:
        for m in record.metrics:
            if m.name == "energy" and m.value < -1000:
                raise RecordError(f"{record.record}: energy is implausible")
        return []

PLUGIN = MyPlugin()
```

Drop it at `<project>/plugins/mine.py` and set `plugin = "mine"`. The harness
imports it at run time; it does not need to be installed.

## 4. Import what already exists

Adopting the harness does not require re-running anything:

```bash
mi ingest calculate       # parse native files into records
mi verify                 # check every record against the plugin's rules
mi collect                # rebuild the index
mi records --metric energy
mi report --metric energy --out note.md
```

Records land under `runs/<stage>/<exec>/…/result.json`. Commit them: they are
the durable truth. The index (`.mi/index.sqlite`) is disposable and can be
rebuilt at any time with `mi collect`.
