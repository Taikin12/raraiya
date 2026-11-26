# mi-harness

A small harness for computational research. You declare the stages that produce
results, run them locally or over SSH, and every result becomes a **record**: a
small JSON file with its numbers, its parameters, and the evidence of how it was
produced.

It was built for materials-informatics projects (DFT, machine-learned potentials,
continuum models on a GPU box) but contains nothing specific to those. If you can
write a shell command, you can describe it in a `mi.toml`.

```
mi.toml ──plan──> runner ──ssh/─docker──> your compute
   │                 │
   │                 └─ exec.json (argv, git rev, host, exit)
   ▼
runs/<id>/result.json   ← the record. commit this.
   │
   └─ mi collect ──> index.sqlite (disposable) ──> mi records / mi report
```

## Why

Three failure modes this is designed against:

1. **"Which number is current?"** — results are scattered across JSON, CSV,
   notebooks, and chat. Here every value lives in a record with a stable id and
   a content hash.
2. **"Could you reproduce that?"** — a record points at an execution that
   captured the argv, the git revision, the host, and the environment.
3. **"The agent ran a 12-hour job without asking."** — cost is declared in the
   manifest, and heavy runs require a time-limited, fingerprinted approval.

## Install

```bash
pip install -e .          # or: uv tool install .
mi --version
```

For the Pi agent integration, install the repository as a Pi package:

```bash
pi install ./            # local
# or, once published:
pi install git:github.com/Taikin12/mi-harness@v0.1.0
```

## Use

```bash
cd my-project/            # a directory with mi.toml
mi status
mi plan screen            # what would run, cost, approval needed?
mi run screen             # execute, collect records
mi records --metric dG_H
mi report --metric dG_H --out note.md --deck deck.md
```

Adopting an existing project does not require re-running anything:

```bash
mi ingest screen          # parse native output into records
mi verify                 # reject implausible values
mi collect                # build the index
```

## What it looks like

```console
$ mi status
her  (/home/naoko/HER)
  stages: dft, place, screen, surfaces
  records: 228  metrics: 31  executions: 47

$ mi plan screen
ok surfaces        0.5 min  軽量（推定 0 分）
     $ micromamba run -n mlp python scripts/build_surfaces.py --facets 111
ok place           0.5 min  軽量（推定 0 分）
     $ micromamba run -n mlp python scripts/place_h.py
ok screen         13.0 min  軽量（推定 13 分）
     $ ssh win11 cd '~/HER' && wsl.exe -d Ubuntu -- bash -lc 'micromamba run -n mlp python scripts/screen_batch.py --model uma --targets "NiMo25_111 Ni_111"'
total ≈ 14 min

$ mi plan dft --items 4
NO dft           240.0 min  承認が必要（推定 240 分 > 予算 120 分）
     $ ssh win11 cd '~/HER' && wsl.exe -d Ubuntu -- bash -lc 'bash scripts/run_dft.sh "…"'
```

The `NO` is the whole design: the agent cannot run 240 minutes of DFT because
it decided to. A human approves that exact configuration first.

## The record

```json
{
  "schema": "mi.result/1",
  "project": "her",
  "record": "screen/uma/NiMo25_111/H",
  "params": {"model": "uma", "surface": "NiMo25_111", "at_frac": {"Ni": 0.75, "Mo": 0.25}},
  "metrics": [{"name": "dG_H", "value": -0.462, "unit": "eV", "method": "uma"}],
  "exec": "20261126T152030-screen-a1b2c3d4e5",
  "env": {"host": "win11", "git": "d3f387d"}
}
```

Records are the source of truth. `runs/**/result.json` is meant to be committed;
`.mi/index.sqlite` is a cache you can delete and rebuild with `mi collect`.

## Execution vs record

One execution often produces many results — loading a 6 GB potential once and
screening forty surfaces is one execution and forty records. The harness keeps
them separate: the runner records the execution, and the project's **plugin**
splits the native output into records.

## Project-specific knowledge lives in a plugin

The harness knows nothing about adsorption energies. A plugin does two things:

- `split(ctx)` — native output → records
- `validate(record)` — reject physically impossible values, with a reason

and declares which direction is "better" per metric. See
[`examples/her`](examples/her) and [`prompts/new-project.md`](prompts/new-project.md).

This split is what makes the same code usable across projects: the core never
needs editing, only the manifest and (sometimes) the plugin.

## Policy

```toml
[stages.dft]
cmd = "bash scripts/run_dft.sh \"{targets}\""
target = "machine"
heavy = true
est_min_per_item = 60
```

A stage that is marked `heavy`, estimates above `MI_BUDGET_MIN` (default 120), or
requests two or more GPUs is refused until approved:

```bash
mi plan dft --items 4      # exits 0, says "承認が必要"
mi approve dft --set ...   # grant 30 min for this exact fingerprint
mi run dft --items 4
```

The approval is a file containing the run's fingerprint and an expiry. Change a
parameter and the fingerprint changes, so the approval no longer applies.

## The agent integration

The Pi extension in [`extensions/mi.ts`](extensions/mi.ts) registers seven tools
that are thin wrappers over the CLI:

| tool | side effects |
| --- | --- |
| `mi_status`, `mi_records`, `mi_record` | none |
| `mi_plan` | none (dry run) |
| `mi_propose`-style reporting via `mi_report` | writes a Markdown file |
| `mi_run` | executes, with a confirmation dialog |
| `mi_approve` | grants one bounded approval |

It also installs a **gate**: if the agent tries `ssh` to the compute box,
`micromamba`, `pw.x`, or a `run_*.sh` directly, the call is blocked and the agent
is told to use `mi_plan` / `mi_run`. Provenance is not optional, and the agent
cannot bypass it by being creative with the shell.

The domain knowledge an agent needs (what a `dG_H` of `-0.46` means, which
failures are known artefacts) lives in [`skills/mi/SKILL.md`](skills/mi/SKILL.md)
as prose, versioned with the code.

## Commands

| command | purpose |
| --- | --- |
| `mi status` | stages, record and metric counts |
| `mi plan <stage...>` | dry run: command, target, cost, approval |
| `mi run <stage...>` | execute and collect |
| `mi approve <stage>` | grant a bounded approval |
| `mi ingest <stage>` | import existing native output |
| `mi verify` | check records against the plugin |
| `mi collect` | rebuild the index |
| `mi records [--metric M]` | list records or a metric series |
| `mi record <id>` | one record with provenance |
| `mi report [--metric M]` | generate a note / deck |

All commands accept `--json` for machine-readable output and `-C` to point at a
project root.

## Repository layout

```
mi/                  Python package (stdlib only, no numpy)
  manifest.py        mi.toml → Project/Stage/Target
  runner.py          argv building, provenance, idempotency
  policy.py          cost estimation and approvals
  record.py          mi.result/1 validation
  registry.py        SQLite index (disposable)
  report.py          notes and decks
  plugin.py          the plugin interface
  plugins/           bundled plugins (generic, her)
extensions/mi.ts     Pi extension
skills/mi/           domain guidance for the agent
prompts/             reusable prompts
examples/her/        a working example with fixture data
tests/               pytest, including a TypeScript smoke test
```

## Development

```bash
python3 -m pytest tests -q      # 34 tests
npm install                     # for the extension smoke test + tsc
npx tsc --noEmit                # typecheck the extension
```

The Python package has no third-party dependencies; pytest and TypeScript are
only needed for development.

## License

MIT
