# Changelog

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
- 34 tests, including a TypeScript smoke test that compiles the extension and
  exercises the gate without needing a model.
