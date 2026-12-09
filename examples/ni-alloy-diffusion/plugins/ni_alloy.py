"""Ni-alloy hydrogen adsorption, insertion, migration, and permeation.

One native JSON file is one calculation grain: an adsorption site set, a bulk
solution energy, a NEB path, or a permeation prediction. ``split`` reads the
quantity from the file's keys so the same plugin can ingest all four stages.

The scientific point is that permeation is not adsorption. A surface with
``dG_H ~ 0`` is a good HER catalyst, not necessarily a good hydrogen barrier;
``P = D * S`` and the reversible trap inventory decide the latter.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path

from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record, RecordError, digest

STAGE_QUANTITY = {
    "adsorb": "adsorption",
    "insert": "insertion",
    "migrate": "migration",
    "permeate": "permeation",
}

BOUNDS = {
    "dG_H": (-1.5, 1.5),
    "dE_H": (-2.0, 1.0),
    "E_sol": (-1.0, 2.5),
    "E_mig": (0.05, 2.0),
    "E_abs": (-1.0, 2.5),
    "D_rel": (1e-12, 1e3),
    "S_rel": (1e-12, 1e3),
    "P_rel": (1e-24, 1e3),
    "RF": (1e-6, 1e12),
    "D_eff_rel": (1e-12, 1e3),
    "E_seg": (-2.0, 2.0),
    "E_mix": (-0.5, 0.5),
    "trap_E_b": (0.0, 1.0),
}


def _number(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    idx = (len(ordered) - 1) * q
    lo, hi = int(idx), min(int(idx) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)


def _clean(params: dict) -> dict:
    return {key: value for key, value in params.items() if value is not None}


class NiAlloyDiffusionPlugin(Plugin):
    name = "ni_alloy"

    better = {
        "dG_H": "abs",
        "dE_H": "abs",
        "E_sol": "max",
        "E_mig": "max",
        "E_abs": "max",
        "D_rel": "min",
        "S_rel": "min",
        "P_rel": "min",
        "RF": "max",
        "D_eff_rel": "min",
        "E_seg": "max",
        "E_mix": "min",
        "trap_E_b": "max",
    }

    bounds = BOUNDS

    #: Ni is the balance; these are the substitutional solutes worth testing.
    dopants = ("Co", "Fe", "Mo", "W", "Cr", "Cu", "Mn")

    def split(self, ctx: ExecContext) -> list[Record]:
        expected = STAGE_QUANTITY.get(str(ctx.stage).lower())
        if expected is None:
            return []

        paths = ctx.native(
            f"native/{ctx.stage}/*.json",
            f"native/{ctx.stage}/**/*.json",
        )
        records: list[Record] = []
        for path in paths:
            try:
                data = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            if self._quantity(data) != expected:
                continue
            try:
                record = self._make_record(ctx, path, data, expected)
            except (TypeError, ValueError):
                continue
            if record is not None:
                records.append(record)
        return records

    # -- split helpers ---------------------------------------------------

    @staticmethod
    def _quantity(data: dict) -> str | None:
        best = data.get("best")
        if isinstance(best, dict):
            if _number(best.get("dG_H")) is not None or _number(best.get("dE_H")) is not None:
                return "adsorption"
        if "e_sol" in data:
            return "insertion"
        if "e_mig" in data:
            return "migration"
        if any(str(key).lower() == "p_rel" for key in data):
            return "permeation"
        return None

    @staticmethod
    def _p_value(data: dict) -> float | None:
        for key, value in data.items():
            if str(key).lower() == "p_rel":
                return _number(value)
        return None

    def _make_record(
        self, ctx: ExecContext, path: Path, data: dict, quantity: str
    ) -> Record | None:
        label = data.get("model") or path.stem.split("__")[0]
        surface = data.get("surface") or path.stem.split("__")[-1]
        material = data.get("material") or str(surface).split("_")[0]
        at_frac = data.get("at_frac")
        method = str(label)

        common = {
            "material": material,
            "at_frac": at_frac,
            "method": method,
            "quantity": quantity,
        }

        if quantity == "adsorption":
            record_id = f"{ctx.stage}/{label}/{surface}/{data.get('adsorbate') or 'H'}"
        else:
            record_id = f"{ctx.stage}/{label}/{material}"

        metrics: list[Metric] = []
        params: dict = {}

        if quantity == "adsorption":
            best = data.get("best") or {}
            sites = data.get("sites") or []
            site = best.get("site", "")
            params = _clean(
                {
                    "surface": surface,
                    "facet": data.get("facet"),
                    "adsorbate": data.get("adsorbate") or "H",
                    "site": site,
                }
            )
            d_e = _number(best.get("dE_H"))
            d_g = _number(best.get("dG_H"))
            e_abs = _number(data.get("e_abs"))
            if d_e is not None:
                metrics.append(Metric("dE_H", d_e, "eV", method=method, site=site))
            if d_g is not None:
                metrics.append(Metric("dG_H", d_g, "eV", method=method, site=site))
            if e_abs is not None:
                metrics.append(Metric("E_abs", e_abs, "eV", method=method))
            values = [
                value
                for value in (_number(s.get("dG_H")) for s in sites if isinstance(s, dict))
                if value is not None
            ]
            if values:
                metrics += [
                    Metric("dG_H_p10", _pct(values, 0.10), "eV", method=method, site="distribution"),
                    Metric("dG_H_p50", statistics.median(values), "eV", method=method, site="distribution"),
                    Metric("dG_H_p90", _pct(values, 0.90), "eV", method=method, site="distribution"),
                    Metric("n_sites_scored", float(len(values)), "count", method=method),
                ]

        elif quantity == "insertion":
            params = _clean(
                {
                    "e_sol_sd": _number(data.get("e_sol_sd")),
                    "n_configs": data.get("n_configs"),
                }
            )
            e_sol = _number(data.get("e_sol"))
            if e_sol is not None:
                metrics.append(
                    Metric("E_sol", e_sol, "eV", sd=_number(data.get("e_sol_sd")), method=method)
                )
            e_seg = _number(data.get("e_seg"))
            if e_seg is not None:
                metrics.append(Metric("E_seg", e_seg, "eV", method=method))
            e_mix = _number(data.get("e_mix"))
            if e_mix is not None:
                metrics.append(Metric("E_mix", e_mix, "eV", method=method))
            n_configs = _number(data.get("n_configs"))
            if n_configs is not None:
                metrics.append(Metric("n_configs", n_configs, "count", method=method))

        elif quantity == "migration":
            params = _clean(
                {
                    "path": data.get("path"),
                    "images": data.get("images"),
                    "e_mig_sd": _number(data.get("e_mig_sd")),
                }
            )
            e_mig = _number(data.get("e_mig"))
            if e_mig is not None:
                metrics.append(
                    Metric("E_mig", e_mig, "eV", sd=_number(data.get("e_mig_sd")), method=method)
                )
            n_images = _number(data.get("images"))
            if n_images is not None:
                metrics.append(Metric("n_images", n_images, "count", method=method))

        else:  # permeation
            trap = data.get("trap") if isinstance(data.get("trap"), dict) else {}
            trap_e = _number(trap.get("E_b_eV"))
            trap_n = _number(trap.get("N_t_fraction"))
            params = _clean(
                {
                    "T_K": data.get("T_K"),
                    "thickness_um": data.get("thickness_um"),
                    "trap_E_b": trap_e,
                    "trap_N": trap_n,
                }
            )
            for name, value in (
                ("D_rel", _number(data.get("D_rel"))),
                ("S_rel", _number(data.get("S_rel"))),
                ("P_rel", self._p_value(data)),
                ("RF", _number(data.get("RF"))),
                ("D_m2_s", _number(data.get("D_m2_s"))),
                ("D_eff_rel", _number(data.get("D_eff_rel"))),
            ):
                if value is None:
                    continue
                unit = "m^2/s" if name == "D_m2_s" else ""
                metrics.append(Metric(name, value, unit, method=method))
            if trap_e is not None:
                metrics.append(Metric("trap_E_b", trap_e, "eV", method=method))
            if trap_n is not None:
                metrics.append(Metric("trap_N", trap_n, "fraction", method=method))

        record = Record(
            project=ctx.project,
            record=record_id,
            stage=ctx.stage,
            params={**_clean(common), **params},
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
        return record

    # -- validation ------------------------------------------------------

    def validate(self, record: Record) -> list[str]:
        warnings: list[str] = []

        for metric in record.metrics:
            if not math.isfinite(metric.value):
                raise RecordError(f"{record.record}: {metric.name} is not finite")
            if metric.name in self.bounds:
                lo, hi = self.bounds[metric.name]
                if not (lo <= metric.value <= hi):
                    raise RecordError(
                        f"{record.record}: {metric.name}={metric.value:.3g} outside plausible "
                        f"range [{lo}, {hi}]; check the calculation and the units"
                    )

        frac = record.params.get("at_frac")
        if isinstance(frac, dict) and frac:
            try:
                total = sum(float(value) for value in frac.values())
            except (TypeError, ValueError):
                total = 1.0
            if abs(total - 1.0) > 0.02:
                raise RecordError(
                    f"{record.record}: at_frac sums to {total:.3f}, not 1 (tolerance 0.02)"
                )

        values = {metric.name: metric.value for metric in record.metrics}

        if "dG_H" in values and "dE_H" in values:
            expected = values["dE_H"] + 0.24
            if abs(values["dG_H"] - expected) > 0.02:
                warnings.append(
                    f"{record.record}: dG_H - (dE_H + 0.24) = "
                    f"{values['dG_H'] - expected:+.3f} eV; check ZPE/entropy convention"
                )

        if "E_sol" in values:
            if values.get("E_seg", 0.0) < -0.10:
                warnings.append(
                    f"{record.record}: E_seg={values['E_seg']:+.3f} eV < -0.10; dopant prefers "
                    "the surface, so the slab composition may be unrepresentative"
                )
            if values.get("E_mix", 0.0) > 0.05:
                warnings.append(
                    f"{record.record}: E_mix={values['E_mix']:+.3f} eV > +0.05; metastable, "
                    "plating may phase-separate"
                )

        if "P_rel" in values:
            if "D_rel" in values and "S_rel" in values:
                expected_p = values["D_rel"] * values["S_rel"]
                if expected_p != 0 and abs(values["P_rel"] - expected_p) > 0.25 * abs(expected_p):
                    warnings.append(
                        f"{record.record}: P_rel={values['P_rel']:.3g} is not within 25% of "
                        f"D_rel*S_rel={expected_p:.3g}; P = D*S is inconsistent"
                    )
            if values["P_rel"] != 0 and "RF" in values:
                expected_rf = 1.0 / values["P_rel"]
                if abs(values["RF"] - expected_rf) > 0.25 * abs(expected_rf):
                    warnings.append(
                        f"{record.record}: RF={values['RF']:.3g} is not within 25% of "
                        f"1/P_rel={expected_rf:.3g}"
                    )
            if "D_eff_rel" in values and "D_rel" in values and values["D_eff_rel"] > values["D_rel"]:
                warnings.append(
                    f"{record.record}: D_eff_rel={values['D_eff_rel']:.3g} exceeds "
                    f"D_rel={values['D_rel']:.3g}; traps cannot increase diffusivity"
                )

        if values.get("trap_E_b", 0.0) > 0.20:
            warnings.append(
                f"{record.record}: trap_E_b={values['trap_E_b']:.3g} eV > 0.20; a deep reversible "
                "trap lowers D_eff only until it saturates — report the inventory/saturation, "
                "not only D"
            )

        return warnings

    # -- composition search ---------------------------------------------

    def group_key(self, params: dict) -> str | None:
        for field in ("surface", "material"):
            value = params.get(field)
            if value:
                return re.sub(r"s\d+", "", str(value))
        return None

    def features(self, params: dict) -> list[float] | None:
        frac = params.get("at_frac") or {}
        if not frac:
            return None
        return [frac.get(element, 0.0) for element in self.dopants]

    def candidates(self, rows: list[dict], samples: int, rng) -> list[dict]:
        """Vary only binary Ni–M families that were actually measured.

        A GP has no information far from its observations, and an element that
        was never measured is a different chemistry. This deliberately does not
        extrapolate to unmeasured elements; those need a deliberate batch.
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
                fraction = rng.uniform(lo, hi)
                name = f"{major}{minor}{round(fraction * 100)}"
                out.append(
                    {
                        "surface": f"{name}_111",
                        "facet": 111,
                        "material": name,
                        "at_frac": {major: 1.0 - fraction, minor: fraction},
                    }
                )
        return out

    @staticmethod
    def _family(frac: dict[str, float]) -> tuple[str, str] | None:
        elements = [key for key, value in frac.items() if value > 0.01]
        if len(elements) != 2:
            return None
        major, minor = sorted(elements, key=lambda key: -frac[key])
        return major, minor

    def describe(self, params: dict) -> str:
        frac = params.get("at_frac") or {}
        if not frac:
            return str(params.get("material", ""))
        return " ".join(
            f"{element}{round(value * 100)}"
            for element, value in sorted(frac.items(), key=lambda item: -item[1])
        )

    # -- cross-record observations --------------------------------------

    def cross_check(self, rows_by_metric: dict[str, list[dict]]) -> list[str]:
        notes: list[str] = []

        def rows_of(metric: str) -> list[dict]:
            return [row for row in rows_by_metric.get(metric, []) if row.get("value") is not None]

        def best(metric: str):
            rows = rows_of(metric)
            if not rows:
                return None
            mode = self.better.get(metric, "abs")
            if mode == "max":
                return max(rows, key=lambda row: row["value"])
            if mode == "min":
                return min(rows, key=lambda row: row["value"])
            return min(rows, key=lambda row: abs(row["value"]))

        def material_of(row: dict | None) -> str:
            if row is None:
                return ""
            params = row.get("params") or {}
            material = params.get("material")
            if material:
                return str(material)
            surface = params.get("surface")
            if surface:
                return str(surface).split("_")[0]
            return ""

        rf_best, h_best = best("RF"), best("dG_H")
        if rf_best is not None and h_best is not None:
            rf_material, h_material = material_of(rf_best), material_of(h_best)
            if rf_material and h_material and rf_material != h_material:
                notes.append(
                    f"RF の最良は {rf_material}（RF={rf_best['value']:.3g}）、"
                    f"dG_H の最良は {h_material}（dG_H={h_best['value']:+.3f} eV）で一致しない。"
                    "表面の H 吸着と板厚方向の水素透過は別の問いであり、"
                    "dG_H だけで透過バリアを順位付けしないこと。"
                )

        sol_best, mig_best = best("E_sol"), best("E_mig")
        if sol_best is not None and mig_best is not None:
            sol_material, mig_material = material_of(sol_best), material_of(mig_best)
            if sol_material and mig_material and sol_material != mig_material:
                notes.append(
                    f"E_sol の最良は {sol_material}（E_sol={sol_best['value']:+.3f} eV）、"
                    f"E_mig の最良は {mig_material}（E_mig={mig_best['value']:+.3f} eV）で一致しない。"
                    "溶解度 S と移動度 D は別の溶質・格子欠陥に支配される。"
                    "P = D*S のどちらが支配的かを確認すること。"
                )

        h_values: dict[str, float] = {}
        for row in rows_of("dG_H"):
            material = material_of(row)
            if material:
                h_values[material] = row["value"]
        rf_values: dict[str, float] = {}
        for row in rows_of("RF"):
            material = material_of(row)
            if material:
                rf_values[material] = row["value"]
        for material in sorted(set(h_values) & set(rf_values)):
            if abs(h_values[material]) <= 0.10 and rf_values[material] > 1.0:
                notes.append(
                    f"{material} は dG_H={h_values[material]:+.3f} eV（±0.10 eV 以内）かつ "
                    f"RF={rf_values[material]:.3g} > 1。dG_H ≈ 0 は HER 記述子であり、"
                    "透過バリア記述子ではない。HER とバリアのトレードオフを確認すること。"
                )

        seen: set[str] = set()
        for row in rows_of("trap_E_b"):
            if row["value"] <= 0.20:
                continue
            material = material_of(row) or str(row.get("record", ""))
            if material in seen:
                continue
            seen.add(material)
            notes.append(
                f"{material} の trap_E_b={row['value']:.3g} eV > 0.20 eV。"
                "可逆トラップは D_eff を下げるが、飽和すると効果が頭打ちになる。"
                "D だけでなくトラップ在庫・飽和量も報告すること。"
            )

        return notes


PLUGIN = NiAlloyDiffusionPlugin()
