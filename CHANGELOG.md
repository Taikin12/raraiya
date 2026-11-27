# Changelog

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
