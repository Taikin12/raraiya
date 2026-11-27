# Changelog

## [0.4.0] - 2026-11-27

### Rename: Cairn

A cairn is a stack of stones marking the path for whoever comes next; every
computed number leaves a marker with the evidence of how it was made.

The product is **Cairn**. The distribution is `mi-cairn` (the bare names were
taken on PyPI and npm), and the CLI, config file (`mi.toml`) and schema
(`mi.result/1`) keep the `mi` prefix so existing projects are untouched.

### Resident server

- `mi serve` now runs the server, not a read-only sidecar: API, job queue, event
  stream, and viewer in one long-lived process. The CLI and the agent are
  clients of the same API.
- `mi/server/events.py` — bounded-replay event bus (SSE, future webhooks).
- `mi/server/queue.py` — one worker by default (one GPU, one compute box);
  in-memory, because a job is a request and the record is the artifact.
- `mi/server/worker.py` — resolves, runs, streams the log tail, collects.
- `mi/server/http.py` — stdlib server; GET reads, POST jobs/promotions gated by
  `--allow-write` and an optional bearer token.
- Removed a `cmd_serve` that had been duplicated three times by earlier edits.

## [0.3.0] - 2026-11-27

### Ecosystem layer

- **Workspaces**: `mi.workspace.toml` lists member projects. `mi workspace` shows
  them with their status, `mi --member NAME <cmd>` targets one from the workspace
  root, and `mi serve` gets a project picker. Members stay independent, so each
  project is still usable on its own.
- **`mi new <name>`**: scaffolds a project that already runs — manifest, plugin
  stub, example stage, README. It uses the generic plugin by default so
  `mi run`, `mi ingest` and `mi report` work before any custom code is written.
- **`mi plugins`**: lists built-in and local plugins. A project plugin shadows a
  bundled one of the same name, so `her` can be forked locally.
- **`mi serve`**: a read-only web UI (no build step, DADS tokens, no external
  requests) with records, plots, proposals, and an empty state that says what to
  run next. Running and approving stay in the CLI.

### Fixes found by running against real data

- `mi propose` hung on 66 observations: the plugin's sample count was being
  passed the proposal count (`n*40` per proposal), and candidate de-duplication
  re-encoded every candidate inside an O(n²) loop.
- `mi records`/`report` mixed MLP models in one ranking. Added `--method` and
  `mi methods`; the UI defaults to the best-covered method instead of blending
  approximations.
- Replicate seeds are grouped (`NiMo25s3_111` → `NiMo25_111`) and reported as
  mean ± sample sd with n, which reproduces HER's `summary.csv` means exactly.
- Generic plugin used the directory name as the project name, so a project whose
  directory differed from `[project] name` appeared to have no records.
- `mi serve` shared one sqlite connection across request threads; it now opens
  one per request.
- The plugin cache was keyed by name only, so `MI_PLUGIN_PATH` could not shadow
  a bundled plugin that had already been loaded.

## [0.2.0] - 2026-11-27

### Bayesian optimisation

- `mi propose` fits a Gaussian process (RBF kernel, per-point noise) to recorded
  metrics and ranks unseen parameters by expected improvement. Pure Python, no
  numpy.
- Proposals are written to `proposals/<id>.json` with the `mi.proposal/1` schema,
  with a predicted value, its uncertainty, and the reason. They are **not**
  records: separate schema, directory, and code path, so an agent can create
  proposals freely and results not at all.
- `mi proposals` and `mi promote` list and decide them.
- The search space lives in the plugin (`features` / `candidates`). The default
  sampler is bounded by the observed box; the HER plugin varies dopant fractions
  only within measured binary families.
- Proposals report the objective (`pred |dG_H|=0.25`), not a signed metric, when
  the best value is zero.
- Pi tools: `mi_propose`, `mi_proposals`, `mi_promote`.

## [0.1.0] - 2026-11-26

Initial release.

### Core

- `mi.toml` manifest: stages, dependencies, targets (local / ssh / docker),
  declared cost.
- `mi.result/1` record contract, validated on read and write.
- Execution with provenance (`exec.json`: argv, git revision, host, exit code,
  timings), deterministic fingerprints, and idempotent re-runs.
- SQLite index that is disposable: `mi collect` rebuilds it from records.
- Plugin interface for project-specific parsing and validation, with a
  `generic` fallback and a bundled `her` plugin.
- Cost estimation and fingerprinted, time-limited approvals for heavy stages.
- Note and deck generation from records.

### Agent integration

- Pi extension with seven tools over the CLI.
- A gate that blocks direct compute (ssh/micromamba/pw.x/run_*.sh) so results
  cannot bypass the record contract.
- A `mi` skill describing the domain: Sabatier direction, known foundation-MLP
  failures, benchmark materials, seed spread.

### Example and tests

- `examples/her` with fixture data covering ingest, verify, collect, report.
- 57 tests, including a TypeScript smoke test that compiles the extension and
  exercises the gate without needing a model.
