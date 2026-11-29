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


# ---------------------------------------------------------------- html deck

#: The deck is a single file with no external requests: CSS inline, chart drawn
#: as an inline SVG, citations as text. That is the same constraint the rest of
#: the workspace follows (the wiki, the slide deck, the viewer) and it means the
#: file can be emailed or opened from a USB stick and still work.
HTML_CSS = """
:root {
  --fg: #1a1a1a; --dim: #5f6670; --line: #d6d9dd; --bg: #ffffff;
  --panel: #f5f6f7; --accent: #0031d8; --warn: #c00020;
  --sans: system-ui, -apple-system, "Noto Sans JP", "Hiragino Sans", sans-serif;
  --mono: ui-monospace, "SFMono-Regular", "Noto Sans Mono", monospace;
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.75 var(--sans); }
body { scroll-snap-type: y mandatory; overflow-y: scroll; height: 100vh; }
section {
  min-height: 100vh; padding: 6vh 8vw; scroll-snap-align: start;
  display: flex; flex-direction: column; justify-content: center;
}
section.title { justify-content: center; }
h1 { font-size: clamp(22px, 3.2vw, 40px); margin: 0 0 .3em; }
h2 { font-size: clamp(18px, 2.2vw, 28px); margin: 0 0 .6em;
  border-bottom: 1px solid var(--line); padding-bottom: .25em; }
h3 { font-size: 1.05rem; margin: 1.4em 0 .4em; color: var(--dim); }
p, li { max-width: 62em; }
table { border-collapse: collapse; margin: .6em 0 1em; font-size: 15px; }
th, td { border-bottom: 1px solid var(--line); padding: 6px 12px; text-align: left; }
th { color: var(--dim); font-weight: 700; white-space: nowrap; }
td.num { text-align: right; font-family: var(--mono); font-variant-numeric: tabular-nums; }
.meta { color: var(--dim); font-size: 14px; }
.kpis { display: flex; flex-wrap: wrap; gap: 12px; margin: 1em 0; }
.kpi { border: 1px solid var(--line); border-radius: 8px; padding: 12px 16px;
  background: var(--panel); min-width: 130px; }
.kpi .n { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
.kpi .l { font-size: 12px; color: var(--dim); }
figure { margin: 0; }
figcaption { color: var(--dim); font-size: 14px; margin-top: 6px; }
svg { max-width: 100%; height: auto; background: var(--bg);
  border: 1px solid var(--line); border-radius: 8px; }
svg .grid { stroke: var(--line); }
svg .axis { stroke: #8b939c; }
svg .tick { fill: var(--dim); font-size: 12px; font-family: var(--mono); }
svg .pt { fill: var(--accent); }
svg .err { stroke: var(--accent); stroke-width: 1.5; opacity: .45; }
svg .lbl { fill: var(--dim); font-size: 11px; }
.note { color: var(--dim); font-size: 14px; }
.refs { font-size: 14px; color: var(--dim); }
.refs li { margin: .2em 0; }
.hint { position: fixed; right: 12px; bottom: 10px; color: var(--dim);
  font-size: 12px; pointer-events: none; }
@media print { body { overflow: visible; height: auto; }
  section { min-height: 0; page-break-after: always; }
  .hint { display: none; } }
"""


def _html_escape(text) -> str:
    return (str(text if text is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _scatter_svg(rows: list[dict], metric: str, unit: str,
                 width: int = 860, height: int = 380) -> str:
    """A minimal inline SVG scatter. No JS, no Plotly, no network.

    Duplicating a little of the viewer's chart maths is the price of a
    self-contained file, and it is paid once: this is drawing, not analysis.
    """
    points = [r for r in rows if r.get("value") is not None]
    if not points:
        return "<p class=\"note\">プロットできる値がありません。</p>"

    def x_of(row, index):
        params = row.get("params") or {}
        frac = params.get("at_frac")
        if frac:
            entries = sorted(frac.values(), reverse=True)
            return round(sum(entries[1:]) * 100, 1) if len(entries) > 1 else 0.0
        if params.get("T_K") is not None:
            return float(params["T_K"])
        return float(index)

    pts = sorted(
        ((x_of(r, i), r) for i, r in enumerate(points)),
        key=lambda pair: pair[0],
    )
    xs = [p[0] for p in pts]
    values = [p[1]["value"] for p in pts]
    lo, hi = min(values), max(values)
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    pad = (hi - lo) * 0.12
    lo, hi = lo - pad, hi + pad
    xmin, xmax = min(xs), max(xs)
    if xmax == xmin:
        xmax = xmin + 1

    L, R, T, B = 74, 24, 20, 52
    iw, ih = width - L - R, height - T - B

    def X(x):
        return L + (x - xmin) / (xmax - xmin) * iw

    def Y(y):
        return T + ih - (y - lo) / (hi - lo) * ih

    def ticks(a, b, n=5):
        step = (b - a) / n
        mag = 10 ** __import__("math").floor(__import__("math").log10(abs(step) or 1))
        for m in (1, 2, 2.5, 5, 10):
            if m * mag >= abs(step):
                step = m * mag
                break
        out, v = [], a
        while v <= b + step * 1e-9:
            out.append(v)
            v += step
        return out

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="{_html_escape(metric)} の分布">']
    for v in ticks(lo, hi):
        parts.append(f'<line class="grid" x1="{L}" x2="{width - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}"/>')
        parts.append(f'<text class="tick" x="{L - 8}" y="{Y(v) + 4:.1f}" text-anchor="end">{v:.2f}</text>')
    if lo <= 0 <= hi:
        parts.append(f'<line class="axis" x1="{L}" x2="{width - R}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" stroke-dasharray="4 3"/>')
    parts.append(f'<line class="axis" x1="{L}" x2="{width - R}" y1="{T + ih}" y2="{T + ih}"/>')
    for x, row in pts:
        sd = row.get("sd")
        if sd:
            parts.append(f'<line class="err" x1="{X(x):.1f}" x2="{X(x):.1f}" '
                         f'y1="{Y(row["value"] - sd):.1f}" y2="{Y(row["value"] + sd):.1f}"/>')
        parts.append(f'<circle class="pt" cx="{X(x):.1f}" cy="{Y(row["value"]):.1f}" r="4.5">'
                     f'<title>{_html_escape(row.get("label") or row.get("record"))}: '
                     f'{fmt(row["value"], unit)}</title></circle>')
    parts.append(f'<text class="lbl" x="{L + iw / 2}" y="{height - 12}" text-anchor="middle">'
                 f'添加量 (at%) または 条件</text>')
    parts.append(f'<text class="lbl" x="18" y="{T + ih / 2}" text-anchor="middle" '
                 f'transform="rotate(-90 18 {T + ih / 2})">{_html_escape(metric)}'
                 f'{(" [" + _html_escape(unit) + "]") if unit else ""}</text>')
    parts.append("</svg>")
    return "".join(parts)


def make_html_deck(project: Project, plugin: Plugin, title: str, metric: str,
                   rows: list[dict], *, notes: list[str] | None = None,
                   citations: list[str] | None = None) -> str:
    """A self-contained HTML deck: one file, no external requests.

    Same numbers as the Markdown deck, rendered for a projector. The Markdown
    deck stays for reveal.js; this one exists so a report can be a single file
    that opens on a machine with no network.
    """
    rows = group(rows, plugin)
    st = summarise(rows, plugin, metric)
    unit = (rows[0].get("unit") if rows else "") or ""
    label = plugin.better_label(metric)
    today = date.today().isoformat()

    kpis = [
        (str(st.get("n", 0)), "条件数"),
        (fmt(st.get("median"), ""), "中央値"),
        (fmt(st["best"]["value"], "") if st.get("n") else "—", f"最良（{label}）"),
        (fmt(st.get("max_sd"), ""), "最大 sd"),
    ]
    kpi_html = "".join(
        f'<div class="kpi"><div class="n">{_html_escape(n)}</div>'
        f'<div class="l">{_html_escape(l)}</div></div>' for n, l in kpis)

    ranked = sorted(rows, key=lambda r: plugin.rank_key(metric)(_V(r)))[:8]
    table_rows = "".join(
        f"<tr><td>{_html_escape(r.get('label') or r['record'])}</td>"
        f"<td>{_html_escape(composition(r.get('params', {})))}</td>"
        f'<td class="num">{_html_escape(fmt(r["value"], unit))}'
        f'{(" ± " + _html_escape(fmt(r.get("sd"), ""))) if r.get("sd") is not None else ""}</td></tr>'
        for r in ranked)

    best = st["best"] if st.get("n") else None
    summary = (
        f'<p><strong>{_html_escape(metric)}</strong>（{_html_escape(label)}）では '
        f'<strong>{_html_escape(best.get("label") or best["record"])}</strong> = '
        f'{_html_escape(fmt(best["value"], unit))} が最良。</p>'
        if best else "<p class=\"note\">記録がありません。</p>"
    )

    notes_html = ""
    if notes:
        items = "".join(f"<li>{_html_escape(n)}</li>" for n in notes)
        notes_html = f'<section><h2>注記</h2><ul class="note">{items}</ul></section>'

    refs_html = ""
    if citations:
        items = "".join(f"<li>{_html_escape(c)}</li>" for c in citations)
        refs_html = f'<section><h2>参考文献</h2><ul class="refs">{items}</ul></section>'

    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_html_escape(title)}</title>
<style>{HTML_CSS}</style>
</head>
<body>
<section class="title">
  <h1>{_html_escape(title)}</h1>
  <p class="meta">{_html_escape(project.name)} · {_html_escape(today)} ·
     数値は record から自動生成</p>
</section>

<section>
  <h2>概要</h2>
  <div class="kpis">{kpi_html}</div>
  {summary}
</section>

<section>
  <h2>{_html_escape(metric)} の分布</h2>
  <figure>
    {_scatter_svg(rows, metric, unit)}
    <figcaption>{_html_escape(unit)} · 縦線は標準偏差 · {st.get("n", 0)} 条件</figcaption>
  </figure>
</section>

<section>
  <h2>上位（{_html_escape(label)}順）</h2>
  <table>
    <thead><tr><th>record</th><th>組成</th><th>値</th></tr></thead>
    <tbody>{table_rows}</tbody>
  </table>
</section>

{notes_html}
{refs_html}

<section>
  <h2>限界</h2>
  <ul class="note">
    <li>数値は計算由来であり、実験による実測ではない。</li>
    <li>このスライドの数値は record から機械的に生成しており、手入力ではない。</li>
  </ul>
</section>

<div class="hint">↑↓ / PageUp・PageDown で移動 · 印刷で PDF</div>
</body>
</html>
"""
