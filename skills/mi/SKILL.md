---
name: mi
description: Work inside a materials-informatics project that uses the mi harness. Use when asked to screen alloys, check adsorption or diffusion results, run DFT/MLP stages, or write up computed results. Explains the record contract, what the numbers mean physically, and which failures are known artefacts.
license: MIT
---

# Working in an MI project

This project records every computed value as a **record** (`runs/**/result.json`,
schema `mi.result/1`). The SQLite index and every report are derived from those
files. That means:

- Never type a computed number into a document. Generate it with `mi report`,
  or read it from `mi_records` / `mi_record` and cite the record id.
- Never edit `result.json` by hand. Re-run the stage, or fix the parser in the
  project's plugin, then `mi collect`.
- Never run a calculation with `bash`, `ssh`, or a `run_*.sh` directly. Use
  `mi_plan` then `mi_run`, so provenance and policy apply. The extension blocks
  direct compute on purpose.

## The workflow

1. `mi_status` — which stages exist, how many records.
2. `mi_plan <stage>` — exact command, host, estimated minutes, whether approval
   is needed. **Always show the estimate to the user before running.**
3. If the plan says approval is required: ask the user, then `mi_approve`, then
   `mi_run`. Never approve on your own initiative.
4. `mi_records --metric <m>` — read what is already known. Check this before
   proposing new work; the answer may already be on disk.
5. `mi_report` — write the summary. Numbers come from records.

## Reading the numbers

Adsorption free energies (`dG_H`, `dG_OH`, `dG_H2O`) are **Sabatier
descriptors**: the best value is the one closest to zero, not the most negative.

- `|dG_H| > 1 eV`: suspect a bad geometry. In this workspace the known cause is
  a foundation MLP collapsing the slab during relaxation (UMA on pure bcc Fe
  gives `dE_H ≈ -7.6 eV`), or hydrogen migrating subsurface. Do not report such
  a value as a strong binder; verify the geometry.
- Pt, Au, Ag are **benchmarks**, not candidates. Pt's `dG_H* ≈ -0.09 eV` is the
  literature anchor that says the model is sane. Do not rank alloys against Pt
  as if Pt were an option.
- Random solid solutions stand in for amorphous alloys. Seed-to-seed spread is
  real heterogeneity, not noise to average away: report the median site and the
  standard deviation, not only the best site. A "best site" is biased toward a
  rare strong-binding configuration.
- HER in alkaline media cannot be ranked by `dG_H` alone. Water dissociation
  matters, so look at `dG_OH` too. Pt is near-zero for H but binds OH far too
  weakly to be a good alkaline catalyst — the two descriptors disagree, and that
  disagreement is the physics, not a bug.
- Foundation MLP errors are ~0.1–0.3 eV. MLP is for ranking; confirm the top few
  candidates with DFT before drawing conclusions.

## The cross-metric check

`mi verify` compares metrics across records, not just one record at a time. It
will tell you when the best H binder is not the best OH binder, or when the best
H binder is the worst OH binder. Treat those warnings as the main scientific
content of an alkaline HER question, not as an inconvenience: they are saying the
single-descriptor ranking is not enough.

## When results look wrong

Check, in this order:

1. Is the value inside the physically plausible range? The plugin rejects
   `|dG_H| > 1.5 eV`, `|dG_OH| > 3 eV`.
2. Is the spread (`sd`) comparable to the differences you are ranking? If so,
   the ranking is not meaningful.
3. Was the structure relaxed to convergence (`fmax`), or did it hit the step cap?
4. Is this a seed artefact? Re-run with another seed before believing an outlier.

If a record is genuinely wrong, the fix is in the stage (geometry, convergence,
parser), then `mi_run` again. Deleting the record hides the problem.

## Proposing the next experiment

`mi_propose` fits a GP to the recorded metrics and suggests candidates. Read the
result carefully:

- It reports **`pred |dG_H|`**, not `dG_H`. The model is fitted on distance from
  the optimum, so the sign is not predicted and must not be reported as if it
  were.
- The uncertainty (`±`) matters as much as the mean. Proposals with a large `±`
  are close to "unknown", not "promising".
- The search only moves inside the chemistry that was measured. A proposal for a
  new element or a new facet is not something the optimiser does; that is a
  deliberate batch, so raise it as a question instead of presenting it as the
  model's idea.
- A proposal is a suggestion. Say so, show the predicted value, and let the user
  decide. Do not chain `mi_propose` into `mi_run` without asking: approving a
  proposal and running a stage are separate decisions with separate costs.

## Writing up

Use `mi_report` for the table and the numbers. Your job is the interpretation:
why this composition, what it means mechanistically, what to try next. Keep the
distinction between "computed" and "measured" explicit — nothing here is an
experimental activity unless it came from an experiment record.
