---
name: mi-project
description: Set up or operate a computational project that uses the mi harness. Use when asked to start a project, write or fix mi.toml, implement a project plugin, import existing output, curate a CSV of measurements, or explain why a run was refused. Covers the manifest schema, the plugin hooks, and the approval rules.
license: MIT
---

# Working in a mi project

A project is a directory with `mi.toml`. Every computed value becomes a
**record** (`runs/**/result.json`, schema `mi.result/1`); the SQLite index and
every report are derived from those files.

```text
mi.toml --plan--> runner --ssh/local--> your compute
   |                  |
   |                  +-- exec.json (argv, git rev, host, exit)
   v
runs/<id>/result.json        <- the record. commit this.
   +-- mi collect --> index.sqlite (disposable) --> records / report
```

## Start a project

```bash
mi new myproj              # scaffold: manifest, plugin stub, script, README
cd myproj
mi status
mi plan run                # dry run: command, target, estimated minutes, allowed
mi run run                 # execute and collect
mi records
```

`mi new` uses the generic plugin on purpose, so `run` / `ingest` / `report`
work before any custom parsing exists.

## mi.toml

```toml
[project]
name = "myproj"
plugin = "generic"          # or a plugin from plugins/<name>.py
result_dir = "runs"
native_dir = "native"       # where raw output lands, if your scripts write it

[targets.local]
kind = "local"

[targets.gpu-box]           # a node registered with `mi nodes --add`
kind = "ssh"
host = "gpu-box"
workdir = "~/project"
prefix = ["bash", "-lc"]

[stages.compute]
cmd = "python3 scripts/run.py --input {input}"
target = "gpu-box"
deps = ["prepare"]          # DAG order; `mi plan` resolves it
est_min_per_item = 12.0     # cost estimate, per item
gpu = 1
params = { input = "data/in.csv" }
outputs = ["out/*.json"]    # globs used by ingest/verify bookkeeping
```

Fields that change behaviour:

| field | effect |
| --- | --- |
| `heavy = true` | needs a fingerprinted approval (same as `est_min_per_item` above `MI_BUDGET_MIN`, default 120) |
| `gpu >= 2` | also needs approval |
| `deps` | ordering; `mi plan x` shows the whole chain |
| `target` | which `[targets.*]` runs it |
| `plugin` | overrides the project's plugin for this stage |

## Writing a plugin

Put it in `plugins/<name>.py`, set `plugin = "<name>"` in `mi.toml`. No install
step: a project plugin also shadows a bundled one of the same name.

| hook | purpose |
| --- | --- |
| `split(ctx)` | native output → `list[Record]` |
| `validate(record)` | return warnings; raise `ValueError` to reject |
| `better` | per metric: `"abs"` (distance to zero), `"min"`, `"max"` |
| `features(params)` | encode parameters for the optimiser; `None` when unusable |
| `candidates(rows, samples, rng)` | propose parameter dicts inside the observed region |
| `group_key(params)` | group replicates so they are not treated as separate points |
| `aliases` | CSV column names this project accepts |
| `descriptive` | canonical columns that describe a sample (go to `params`, not `metrics`) |
| `bounds` | physically plausible range per metric |
| `constraints` | feasibility predicates for the optimiser |
| `cross_check(rows)` | project-level consistency checks across metrics |
| `run_spec(params)` | map a proposal to a stage run: `{"stage": ..., "params": ...}` or `None` |

Project vocabulary lives **here**, not in the harness: column names, phases,
metric ranges.

## Importing existing data

- `mi ingest <stage>` — parse native output already on disk (uses `split`).
- `mi curate data.csv` — measurements from a spreadsheet. Aliases and unit
  conversion are applied; a value outside `bounds` is dropped from the records
  **and kept in the report**. Nothing vanishes silently.

```bash
mi curate activity.csv --stage exp --bounds 'dG_H=-1.5,1.5'
```

## Approvals

```bash
mi plan dft --items 4      # NO ... 承認が必要（推定 240 分 > 予算 120 分）
mi approve dft             # writes a fingerprinted, expiring approval
mi run dft --items 4
```

Change a parameter and the fingerprint changes, so the approval stops applying.
`MI_BUDGET_MIN` moves the default budget.

## Proposals

```bash
mi propose --metric dG_H --n 3
mi propose --objectives dG_H,ecsa_cm2,retention --n 5   # Pareto, no single winner
mi proposals
mi promote <id> approved
```

Proposals are written to `proposals/<id>.json` (`mi.proposal/1`). They are not
results: an agent may write them freely and may never write a record.

Search stays inside the observed region. If a project needs a wider box, declare
it explicitly and pass an opt-in; do not widen the default.

## Common refusals

| symptom | cause | fix |
| --- | --- | --- |
| `mi plan` says NO | approval needed (heavy / budget / GPUs) | `mi approve <stage>` |
| still NO after approving | parameters changed the fingerprint | approve again |
| `mi run` refused | attempts or cumulative budget exhausted | `mi plan`, check limits |
| `mi records` empty | index not built | `mi collect` |
| record missing a metric | curate dropped it as out of range | read the report |
| CSV columns ignored | not in the global table | add them to the plugin's `aliases` |
