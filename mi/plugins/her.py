"""HER: MLP screening of the hydrogen adsorption free energy.

Native output is ``mlp/screening[_oh|_h2o]/<model>__<surface>.json`` — one file
per (model, surface, adsorbate), containing every adsorption site. The record
grain is one file, because that is the unit a human reasons about ("what is
dG_H* on NiFe25?").

Two kinds of numbered knowledge live here rather than in the harness:

* ``dG`` is Sabatier-like, so |dG| -> 0 is best.
* adsorption free energies outside roughly ±1.5 eV are not credible for this
  chemistry; they usually mean the slab collapsed during relaxation or that H
  migrated subsurface. Those records are rejected with a reason, not silently
  dropped.
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

from ..plugin import ExecContext, Plugin
from ..record import Record, RecordError, Metric, digest, slug

ADS = {"H": ("screening", "dG_H"), "OH": ("screening_oh", "dG_OH"), "H2O": ("screening_h2o", "dG_H2O")}
BOUNDS = {"dG_H": (-1.5, 1.5), "dG_OH": (-3.0, 3.0), "dG_H2O": (-3.0, 3.0)}
ELEMENTS = ("Ni", "Co", "Mo", "Fe", "Cu", "W", "Cr", "Mn", "Pt", "Au", "Ag", "Pd", "Ru", "Rh", "Ir")


def parse_composition(name: str) -> dict[str, float]:
    base = name.split("_")[0]
    explicit: dict[str, float] = {}
    balance: str | None = None
    i = 0
    while i < len(base):
        el = base[i : i + 2]
        if el not in ELEMENTS:
            break
        i += 2
        j = i
        while j < len(base) and (base[j].isdigit() or base[j] == "."):
            j += 1
        if j > i:
            explicit[el] = float(base[i:j])
            i = j
        elif balance is None:
            balance = el
    if balance is not None:
        explicit[balance] = max(0.0, 100.0 - sum(explicit.values()))
    total = sum(explicit.values()) or 1.0
    return {k: v / total for k, v in explicit.items()}


def _pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    idx = (len(s) - 1) * q
    lo, hi = int(idx), min(int(idx) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


class HERPlugin(Plugin):
    name = "her"
    better = {"dG_H": "abs", "dG_OH": "abs", "dG_H2O": "abs", "Ea": "min", "D": "max"}
    bounds = BOUNDS

    #: Pt/Au are the textbook near-zero dG_H* references used to sanity-check
    #: the model. Reporting them as "best" would drown out the real question
    #: (which Ni alloy is best), so the report calls them out instead.
    references = {"pt", "au", "ag"}

    def split(self, ctx: ExecContext) -> list[Record]:
        records: list[Record] = []
        for path in ctx.native("mlp/screening/*.json", "mlp/screening_oh/*.json", "mlp/screening_h2o/*.json"):
            if path.name.startswith("_ref_"):
                continue
            try:
                data = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            adsorbate = data.get("adsorbate") or self._adsorbate_from_dir(path.parent.name)
            label = data.get("model") or path.name.split("__")[0]
            surface = data.get("surface") or path.stem.split("__")[-1]
            metric_name = ADS.get(adsorbate, ("screening", "dG_H"))[1]

            best = data.get("best") or {}
            sites = data.get("sites") or []
            values = [s.get("dG_H") for s in sites if isinstance(s.get("dG_H"), (int, float))]

            metrics = []
            if best.get("dE_H") is not None:
                metrics.append(Metric("dE_H", float(best["dE_H"]), "eV", method=label, site=best.get("site", "")))
            if best.get("dG_H") is not None:
                metrics.append(
                    Metric(metric_name, float(best["dG_H"]), "eV", method=label, site=best.get("site", ""))
                )
            if values:
                metrics += [
                    Metric(f"{metric_name}_p10", _pct(values, 0.10), "eV", method=label, site="distribution"),
                    Metric(f"{metric_name}_p50", statistics.median(values), "eV", method=label, site="distribution"),
                    Metric(f"{metric_name}_p90", _pct(values, 0.90), "eV", method=label, site="distribution"),
                    Metric("n_sites_scored", float(len(values)), "count", method=label),
                ]

            record = Record(
                project=ctx.project,
                record=f"{ctx.stage}/{label}/{surface}/{adsorbate}",
                stage=ctx.stage,
                params={
                    "model": label,
                    "surface": surface,
                    "adsorbate": adsorbate,
                    "facet": data.get("facet"),
                    "at_frac": parse_composition(surface),
                },
                metrics=metrics,
                artifacts=[
                    {
                        "name": path.name,
                        "path": str(path.relative_to(ctx.project_root)),
                        "sha256": digest(path.read_text(errors="replace"), length=64),
                    }
                ],
                env={**ctx.env, "exec": ctx.exec_id},
                exec_id=ctx.exec_id,
            )
            records.append(record)
        return records

    def _adsorbate_from_dir(self, name: str) -> str:
        return {"screening": "H", "screening_oh": "OH", "screening_h2o": "H2O"}.get(name, "H")

    def summary_params(self, record: Record) -> dict:
        return {"surface": record.params.get("surface"), "adsorbate": record.params.get("adsorbate")}

    def is_reference(self, record: Record) -> bool:
        surface = str(record.params.get("surface", "")).split("_")[0]
        return surface.lower() in self.references

    # -- composition search ---------------------------------------------

    #: elements the optimiser is allowed to vary. The base metal is the balance.
    dopants = ("Co", "Mo", "Fe", "Cu")

    def features(self, params: dict) -> list[float] | None:
        frac = params.get("at_frac") or {}
        if not frac or sum(frac.values()) <= 0:
            return None
        return [frac.get(el, 0.0) for el in self.dopants]

    def candidates(self, rows: list[dict], samples: int, rng) -> list[dict]:
        """Only move dopant fractions inside the binary families already measured.

        Two reasons this is not laziness:

        * A GP has no information far from its observations. Scanning the whole
          simplex would propose 98% Fe, where EI rewards ignorance (a large sd)
          rather than a genuinely promising composition.
        * Adding an element that was never measured is a different question
          (and different chemistry), so it belongs to a deliberate batch, not
          to an automatic proposal.
        """
        by_family: dict[tuple[str, str], list[float]] = {}
        for row in rows:
            frac = (row.get("params") or {}).get("at_frac") or {}
            pair = self._family(frac)
            if pair is None:
                continue
            by_family.setdefault(pair, []).append(frac[pair[1]])

        out: list[dict] = []
        for (major, minor), fracs in sorted(by_family.items()):
            lo = max(0.01, min(fracs) - 0.10)
            hi = min(0.90, max(fracs) + 0.10)
            for _ in range(max(samples // max(len(by_family), 1), 1)):
                f = rng.uniform(lo, hi)
                out.append(
                    {
                        "surface": f"{major}{minor}{round(f * 100)}_111",
                        "facet": 111,
                        "at_frac": {major: 1.0 - f, minor: f},
                    }
                )
        return out

    @staticmethod
    def group_key(params: dict) -> str | None:
        """Strip the ensemble seed: ``NiFe25s3_111`` and ``NiFe25s0_111`` are
        replicates of the same random solid solution, and the spread between
        them *is* the uncertainty (HER/NOTES.md warns about exactly this)."""
        surface = str(params.get("surface") or "")
        if not surface:
            return None
        return re.sub(r"s\d+_", "_", surface)

    @staticmethod
    def _family(frac: dict[str, float]) -> tuple[str, str] | None:
        els = [k for k, v in frac.items() if v > 0.01]
        if len(els) != 2:
            return None
        major, minor = sorted(els, key=lambda k: -frac[k])
        return major, minor

    def describe(self, params: dict) -> str:
        frac = params.get("at_frac") or {}
        return " ".join(f"{k}{round(v * 100)}" for k, v in sorted(frac.items(), key=lambda kv: -kv[1]))

    def cross_check(self, rows_by_metric: dict[str, list[dict]]) -> list[str]:
        notes: list[str] = []

        def best(metric: str):
            rows = [r for r in rows_by_metric.get(metric, []) if r.get("value") is not None]
            if len(rows) < 2:
                return None, None
            ordered = sorted(rows, key=lambda r: abs(r["value"]))
            return ordered[0], ordered[-1]

        h_best, _ = best("dG_H")
        oh_best, oh_worst = best("dG_OH")
        if h_best and oh_best:
            h_surface = str(h_best["params"].get("surface", ""))
            oh_surface = str(oh_best["params"].get("surface", ""))
            if h_surface != oh_surface:
                notes.append(
                    f"dG_H の最良は {h_surface}、dG_OH の最良は {oh_surface} で一致しない。"
                    "アルカリ HER は単一記述子で順位付けできない（水の解離と OH 吸着が効く）。"
                    "両方を見て判断すること。"
                )
            if oh_worst and h_surface == str(oh_worst["params"].get("surface", "")):
                notes.append(
                    f"{h_surface} は H 吸着が最良だが OH 吸着が最も弱い。"
                    "これは Pt に典型的なトレードオフで、アルカリでは不利になりうる。"
                )
        return notes

    def validate(self, record: Record) -> list[str]:
        warnings: list[str] = []
        for m in record.metrics:
            lo, hi = BOUNDS.get(m.name, (float("-inf"), float("inf")))
            if not (lo <= m.value <= hi):
                raise RecordError(
                    f"{record.record}: {m.name}={m.value:.3g} outside plausible range "
                    f"[{lo}, {hi}]; likely a collapsed slab or subsurface artefact"
                )
            if m.sd is not None and m.sd < 0:
                raise RecordError(f"{record.record}: negative sd on {m.name}")
        distribution = {m.name: m.value for m in record.metrics if m.site == "distribution"}
        if "dG_H_p50" in distribution and "dG_H" in {m.name: m.value for m in record.metrics}:
            best = next(m.value for m in record.metrics if m.name in ("dG_H", "dG_OH", "dG_H2O") and m.site != "distribution")
            if best < distribution.get("dG_H_p50", best) - 0.5:
                warnings.append(
                    f"{record.record}: best site is 0.5 eV stronger than the median site "
                    "— the ranking is dominated by a rare strong-binding site"
                )
        return warnings


PLUGIN = HERPlugin()
