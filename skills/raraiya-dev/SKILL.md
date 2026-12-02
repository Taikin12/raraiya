---
name: raraiya-dev
description: Change the Raraiya harness itself (the `mi` package in this repository). Use when asked to add or fix a command, an API route, a web UI pane, a plugin hook, or a test. Covers the invariants that must not break, how to run the tests, and what must never be committed to this public repository.
license: MIT
---

# Developing Raraiya

This repository *is* the harness. A change here affects every project that uses
`mi`, so the rules below are about not breaking other people's records.

## Invariants

1. **Records are the truth.** `runs/**/result.json` (`mi.result/1`) is the
   source; `.mi/index.sqlite` is a disposable cache rebuilt by `mi collect`.
   Never make the index authoritative, and never delete a record to "fix" a
   count.
2. **Execution and record are separate.** One run (model load included) can
   produce many records. Splitting and physical validation belong in the
   project's plugin, not the harness.
3. **The agent writes proposals, never metrics.** Any code path that creates a
   record must come from `run`, `ingest` or `curate`. Do not add an API that
   lets a caller post a metric.
4. **Do not extrapolate.** Sampling stays inside the observed box unless a
   dimension declares explicit bounds *and* the caller opts in. Expected
   improvement rewards ignorance (large variance), so this is a correctness
   rule, not a preference.
5. **Approvals are fingerprinted.** A heavy stage needs a file containing the
   run's fingerprint and an expiry. Do not add a bypass.
6. **The harness knows no domain.** Column names, phases, metric vocabulary and
   feasibility rules belong to the project (plugin hooks), not to `mi/`.

## Layout

| Path | Responsibility |
| --- | --- |
| `mi/manifest.py` | `mi.toml` → Project / Stage / Target |
| `mi/runner.py` | argv, provenance, fingerprint, idempotency |
| `mi/policy.py` | cost estimate, limits, approvals |
| `mi/record.py` | `mi.result/1` validation |
| `mi/registry.py` | SQLite index (disposable) |
| `mi/plugin.py` | plugin interface (`split`, `validate`, `features`, `candidates`, `aliases`, `descriptive`, `bounds`, `constraints`, `group_key`, `cross_check`) |
| `mi/optimize.py` | GP, EI, Pareto, constrained EI |
| `mi/curate.py` | CSV → records |
| `mi/workspace.py`, `mi/scaffold.py` | multi-project, `mi new` |
| `mi/mixed.py` | log/ratio/one-hot/integer search spaces |
| `mi/server/` | HTTP API, job queue, worker, recovery, watchdog, notify |
| `mi/web/` | static UI (no build step, DADS tokens, no external requests) |
| `extensions/mi.ts` | Pi tools + the compute gate |

## Running the tests

```bash
.venv/bin/python -m pytest tests -q            # ~460 tests
node --check mi/web/app.js
npx tsc --noEmit -p tsconfig.json
```

If the checkout is running inside a container whose image lacks `python3`
(the Paseo container does), the venv's interpreter link is broken even though
the files are fine. Use the host interpreter with the venv's site-packages:

```bash
PYTHONPATH=$PWD/.venv/lib/python3.12/site-packages \
  /path/to/any/python3.11+ -m pytest tests -q
```

Some tests run `python3` as a subprocess and fail with exit 127 when it is
missing; prepend a shim directory containing a `python3` symlink for those.

## Verifying a test actually tests something

Assertions that pass for the wrong reason are worse than none. For a fix, try
the mutation: disable the new line, confirm the test fails, restore it. Do this
for at least the central assertion. A test that still passes with the fix
removed is not yet a test.

## Public repository rule

`Taikin12/raraiya` is public. Never put in code, samples, docs or commit
messages:

- real hostnames or LAN addresses (use `gpu-box`, `192.0.2.10`),
- absolute home paths (use repo-relative paths or `~/project`),
- a combination of specific research topics that describes one lab.

Samples use synthetic data and generic names (`alpha`, `beta`, `gamma`).

## Workflow

- Read the surrounding code before adding a parallel mechanism; this codebase
  already has a hook for most things.
- Do not leave a function nobody calls. A helper with no caller reads as a
  feature and hides the gap.
- Keep the diff minimal; explain non-obvious decisions in one short comment.
- Do not commit or push unless asked. When you do, write what problem the
  change solves, not a list of files.
