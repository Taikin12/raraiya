"""Report generation: lab notes and slide decks.

Every number is pulled from the index or the record files. Prose is templated;
if an LLM is asked to polish it, it may reword but never supplies a number.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from .manifest import Project
from .plugin import Plugin
from .registry import record_detail, series  # noqa: F401  (public re-export)

PREFERRED = ["dG_H", "dG_OH", "dG_H2O", "D", "Ea", "dDeltaE_Fe_minus_Zn", "dE_reaction", "E_total"]


def fmt(v: float | None, unit: str = "") -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a != 0 and (a < 1e-3 or a >= 1e5):
        s = f"{v:.3e}"
    else:
        s = f"{v:.0f}" if a >= 100 else f"{v:.3f}" if a >= 1 else f"{v:.4f}"
    return f"{s} {unit}".strip()


def pick_metric(available: list[str], wanted: str | None) -> str | None:
    if wanted and wanted in available:
        return wanted
    for m in PREFERRED:
        if m in available:
            return m
    return available[0] if available else None


def composition(params: dict) -> str:
    frac = params.get("at_frac") or {}
    if not frac:
        return "—"
    return " ".join(f"{k}{round(v * 100)}" for k, v in sorted(frac.items(), key=lambda kv: -kv[1]))


def summarise(rows: list[dict], plugin: Plugin, metric: str) -> dict:
    if not rows:
        return {"n": 0}
    key = plugin.rank_key(metric)
    values = [r["value"] for r in rows]
    best = min(rows, key=lambda r: key(_V(r)))
    return {
        "n": len(values),
        "best": best,
        "median": sorted(values)[len(values) // 2],
        "min": min(values),
        "max": max(values),
        "with_sd": sum(1 for r in rows if r.get("sd") is not None),
        "max_sd": max((r.get("sd") or 0) for r in rows),
    }


def _is_ref(plugin: Plugin, row: dict) -> bool:
    surface = str(row.get("params", {}).get("surface", "")).split("_")[0].lower()
    return surface in {r.lower() for r in getattr(plugin, "references", set())}


def _label(row: dict) -> str:
    """A short, human name for a row: the condition, not the file path."""
    params = row.get("params") or {}
    return str(
        params.get("surface")
        or params.get("composition")
        or params.get("source", "").split("/")[-1]
        or row.get("record", "")
    )


def group(rows: list[dict], plugin: Plugin) -> list[dict]:
    """Collapse replicate records into one entry per condition.

    Reports should answer "which composition is best", not "which of six seeds
    of the same composition happened to land lowest". When a plugin defines
    ``group_key``, records sharing a key are averaged (mean, sd over
    replicates), which also turns the seed spread into the uncertainty it
    actually is.
    """
    if not any(plugin.group_key(r.get("params") or {}) for r in rows):
        return rows

    buckets: dict[tuple, list[dict]] = {}
    ungrouped: list[dict] = []
    for row in rows:
        key = plugin.group_key(row.get("params") or {})
        if key is None:
            ungrouped.append(row)
        else:
            # Replicates are only replicates if the *same method* measured them.
            # Averaging UMA with ORB is averaging two different approximations,
            # which is not an ensemble — it is a category error.
            buckets.setdefault((row.get("method") or "", key), []).append(row)

    out = []
    for row in ungrouped:
        out.append({**row, "label": _label(row)})
    for (method, key), members in buckets.items():
        values = [m["value"] for m in members if m.get("value") is not None]
        if not values:
            continue
        mean = sum(values) / len(values)
        sd = None
        if len(values) > 1:
            var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
            sd = var ** 0.5
        if len(members) == 1:
            # Nothing to average; keep the real record id so the note can cite it.
            out.append({**members[0], "label": _label(members[0])})
            continue
        best_member = min(members, key=lambda m: abs(m["value"]))
        out.append(
            {
                **best_member,
                "label": key,
                "record": f"{key} [{method}]" if method else key,
                "value": mean,
                "sd": sd,
                "n": len(values),
                "replicates": [m["record"] for m in members],
            }
        )
    return out


class _V:
    """Adapter so plugin.rank_key can be reused on plain dicts."""

    __slots__ = ("value",)

    def __init__(self, d: dict):
        self.value = d["value"]


def make_note(project: Project, plugin: Plugin, exp_name: str, metric: str, rows: list[dict],
              *, stage: str = "", source: str = "", description: str = "") -> str:
    rows = group(rows, plugin)
    st = summarise(rows, plugin, metric)
    unit = (rows[0].get("unit") if rows else "") or ""
    label = plugin.better_label(metric)
    lines = [
        f"# {exp_name} — {metric} サマリ ({date.today().isoformat()})",
        "",
        f"- プロジェクト: `{project.name}`",
        f"- ステージ: `{stage}`" if stage else None,
        f"- 出典: `{source}`" if source else None,
        f"- record 数: {st.get('n', 0)}",
        "",
    ]
    lines = [x for x in lines if x is not None]
    if description:
        lines += ["## 方法", "", description.strip(), ""]
    if st.get("n"):
        b = st["best"]
        lines += [
            "## 結果",
            "",
            "| 項目 | 値 |",
            "| --- | --- |",
            f"| 中央値 | {fmt(st['median'], unit)} |",
            f"| 範囲 | {fmt(st['min'], unit)} 〜 {fmt(st['max'], unit)} |",
            f"| 最良（{label}） | {b['record']} = {fmt(b['value'], unit)} |",
            f"| sd 付き | {st['with_sd']} / {st['n']} |",

            f"| 最大 sd | {fmt(st['max_sd'], unit)} |",
            "",
        ]
        non_ref = [r for r in rows if not _is_ref(plugin, r)]
        if non_ref and _is_ref(plugin, b):
            nb = min(non_ref, key=lambda r: plugin.rank_key(metric)(_V(r)))
            lines += [
                f"> 最良は基準物質（{b['record']}）。スクリーニング候補ではない。"
                f"基準を除いた最良は **{nb['record']}** = {fmt(nb['value'], unit)}。",
                "",
            ]
        lines += [
            f"## 上位 record（{label}順）",
            "",
            "| record | 組成 | 値 |",
            "| --- | --- | --- |",
        ]
        for r in sorted(rows, key=lambda r: plugin.rank_key(metric)(_V(r)))[:8]:
            sd = f" ± {fmt(r['sd'], '')}" if r.get("sd") is not None else ""
            n = f" (n={r['n']})" if r.get("n") else ""
            lines.append(f"| {r['record']} | {composition(r.get('params', {}))} | {fmt(r['value'], unit)}{sd}{n} |")
        lines += [
            "",
            "## 限界",
            "",
            "- 数値は計算由来であり、実験による実測ではない。",
            *(["- 反復（seed 等）を平均した行の sd は標本標準偏差（n−1）。"
               "既存の集計が母標準偏差（n）を使っている場合、"
               f"sd は √(n/(n−1)) 倍だけ大きく出る（n=2 で 1.41 倍）。"]
              if any("replicates" in r for r in rows) else []),
            "- このノートの数値は record から機械的に生成。解釈は人間が追記する。",
            "",
        ]
    return "\n".join(lines)


def write_note(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_deck(project: Project, plugin: Plugin, exp_name: str, metric: str, rows: list[dict],
              *, title: str = "") -> str:
    rows = group(rows, plugin)
    st = summarise(rows, plugin, metric)
    unit = (rows[0].get("unit") if rows else "") or ""
    label = plugin.better_label(metric)
    slides = [
        '<!-- .slide: class="title-slide" -->',
        "",
        f"# {title or exp_name}",
        "",
        f'<p class="subtitle">{project.name} — {metric}</p>',
        "",
        f'<div class="meta">{date.today().isoformat()} / 自動生成（数値は record 由来）</div>',
        "",
        "---",
        "",
        "## 何を見るか",
        "",
        f"- 目的関数: `{metric}` [{unit}]",
        f"- record 数: {st.get('n', 0)}",
        "",
        "---",
        "",
        "## 結果",
        "",
    ]
    if st.get("n"):
        b = st["best"]
        slides += [
            "| 項目 | 値 |",
            "| --- | --- |",
            f"| 中央値 | {fmt(st['median'], unit)} |",
            f"| 最良（{label}） | {b['record']} = {fmt(b['value'], unit)} |",
            f"| 最大 sd | {fmt(st['max_sd'], unit)} |",
            "",
            "---",
            "",
            "## まとめ",
            "",
            f"> {metric}（{label}）では **{b['record']}** = {fmt(b['value'], unit)}。",
            "> 数値は record から直接生成しており、手入力ではない。",
            "",
            "notes:",
            "自動生成スライド。数値の出典は mi registry。",
            "",
        ]
    return "\n".join(slides)
