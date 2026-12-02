---
name: mi-planning
description: Plan the next experiments in an MI project from the deterministic brief. Use when asked "what should we measure next", to design a screening or optimisation campaign, or to write a plan before running anything. Not for executing runs (use mi_plan / mi_run).
license: MIT
---

# Planning the next experiments

A plan is an argument about **what to measure next and why**. It is not a
result, and it contains no measurement that did not come from a record.

## Read the brief first

Run `mi brief` (or read `/api/brief`). Use only the numbers it contains:
record and metric counts, ranges, medians, standard deviations, factor levels,
replicate group sizes, pending proposals, failed jobs, `budget_min`, and
`heavy_stages`.

- Never invent a measurement, a fitted value, a yield, or an error bar.
- Never quote a number you did not read from the brief, `mi records`,
  `mi_record`, or `mi_propose`.
- If the brief shows a factor with `distinct == 1`, say that **first**: it
  never varied, so nothing can be attributed to it yet.

## What a plan must contain

1. **Factors to vary and why** — one sentence of mechanism per factor. If a
   factor is untested (`missing > 0` or `distinct == 1`), say so explicitly.
2. **Design** — screening first, then optimisation. With several untested
   factors prefer a factorial or Plackett–Burman screening; state the
   confound you accept (e.g. "main effects only, interactions confounded").
   Move to response-surface / BO-guided optimisation only after screening.
3. **Sample size per condition** and **replicates**. Size this against the
   replicate spread the brief already shows, not against a guess.
4. **Acceptance criteria** — the range a confirmed result must fall in, and
   what would falsify the hypothesis.
5. **Estimated cost in minutes**, using `budget_min` as the ceiling. Name the
   `heavy_stages`; they need `mi approve` before `mi run`.

## Do not re-plan what `mi propose` answers

`mi propose` suggests **points** inside the observed region (GP + expected
improvement, no extrapolation). Planning is about the **campaign**: which
factors, which design, how many replicates, what would change your mind. Use
both, but do not write a plan whose whole content is "run the next BO point".

## Constraints

- Facts come from records; uncertainty comes from replicate spread.
- Heavy or over-budget runs require `mi approve`. State the estimate before
  asking.
- Keep the search inside observed factor ranges unless the plan explicitly
  justifies an extrapolation and its cost.

## Output

Write a Markdown plan and save it with `mi note` (tool `mi_note`). A note is
prose, not evidence.

- Do **not** create a proposal unless the plan names a single concrete
  parameter set; then a proposal is fine (`mi propose` output is acceptable).
- Do **not** write metrics, records, or `result.json`. Records come only from
  runs; the agent writes prose and proposals, never results.

The rule that never bends: **the agent writes prose and proposals; records
come only from runs.**
