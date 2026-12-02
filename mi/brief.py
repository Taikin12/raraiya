"""A deterministic brief for planning the next experiments.

The brief is the only numbers an agent may use when it writes a plan. It is
assembled from the manifest and the registry, never from a model: every count,
range and replicate size here can be checked against a record or ``mi.toml``.
"""

from __future__ import annotations

import json
import os
import statistics
from collections import Counter, defaultdict

from . import policy
from . import proposal as proposal_mod
from .manifest import Project
from .plugin import Plugin, load as load_plugin
from .registry import series


def build(project: Project, db, failed_jobs: int = 0) -> dict:
    """Assemble the brief. Pure over the manifest, records and proposal files."""
    total_records = db.execute(
        "SELECT COUNT(*) c FROM records WHERE project=?", (project.name,)
    ).fetchone()["c"]
    rows = [
        (row["id"], json.loads(row["params"] or "{}"))
        for row in db.execute(
            "SELECT id, params FROM records WHERE project=? ORDER BY id", (project.name,))
    ]
    params_rows = [params for _record, params in rows]

    return {
        "project": project.name,
        "stages": list(project.stages),
        "records": total_records,
        "metrics": _metrics(project, db),
        "factors": _factors(params_rows, total_records),
        "replicates": _replicates(project, rows),
        "pending_proposals": sum(
            1 for _path, prop in proposal_mod.discover(project.root)
            if prop.status == "proposed"
        ),
        "failed_jobs": int(failed_jobs),
        "budget_min": _budget(),
        "heavy_stages": [
            name for name, stage in project.stages.items()
            if stage.heavy or stage.gpu >= 2
        ],
    }


def render(brief: dict) -> str:
    """Compact Markdown for a human or an agent. No paths, no filler."""
    lines = [
        f"# brief — {brief.get('project', '')}",
        "",
        "> この brief に無い数値を作らないこと。計画は文章で書き、record は run からのみ作る。",
        "",
        f"- records: {brief.get('records', 0)} · "
        f"pending proposals: {brief.get('pending_proposals', 0)} · "
        f"failed jobs: {brief.get('failed_jobs', 0)} · "
        f"budget: {_num(brief.get('budget_min', 0))} min",
        f"- stages: {' → '.join(brief.get('stages') or []) or '—'}",
        f"- heavy stages: {', '.join(brief.get('heavy_stages') or []) or '—'}",
        "",
        "## metrics",
        "",
    ]
    metrics = brief.get("metrics") or []
    if metrics:
        lines += [
            "| metric | unit | n | min | max | median | sd |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for m in metrics:
            lines.append(
                f"| {m['name']} | {m.get('unit') or '—'} | {m['n']} | "
                f"{_num(m['min'])} | {_num(m['max'])} | {_num(m['median'])} | "
                f"{_num(m['sd'])} |"
            )
    else:
        lines.append("（なし）")

    lines += ["", "## factors", ""]
    factors = brief.get("factors") or []
    if factors:
        lines += [
            "| factor | n | missing | distinct | min | max |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for f in factors:
            lines.append(
                f"| {f['name']} | {f['n']} | {f['missing']} | {f['distinct']} | "
                f"{_num(f['min'])} | {_num(f['max'])} |"
            )
    else:
        lines.append("（なし）")

    rep = brief.get("replicates") or {}
    lines += [
        "",
        "## replicates",
        "",
        f"- groups: {rep.get('groups', 0)} · median n: {_num(rep.get('median_n', 0))} "
        f"(min {_num(rep.get('min_n', 0))}, max {_num(rep.get('max_n', 0))})",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- helpers


def _budget():
    value = float(os.getenv("MI_BUDGET_MIN", policy.DEFAULT_BUDGET_MIN))
    return int(value) if value.is_integer() else value


def _num(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return str(int(value))
    return f"{value:.4g}"


def _metrics(project: Project, db) -> list[dict]:
    names = [
        row["name"] for row in db.execute(
            "SELECT DISTINCT m.name FROM metrics m JOIN records r ON r.id=m.record_id "
            "WHERE r.project=? ORDER BY m.name", (project.name,))
    ]
    out = []
    for name in names:
        rows = series(db, name, project.name)
        values = []
        for row in rows:
            try:
                values.append(float(row["value"]))
            except (TypeError, ValueError):
                continue
        if not values:
            continue
        units = [row.get("unit") or "" for row in rows]
        out.append({
            "name": name,
            "unit": Counter(units).most_common(1)[0][0],
            "n": len(values),
            "min": min(values),
            "max": max(values),
            "median": statistics.median(values),
            "sd": statistics.stdev(values) if len(values) > 1 else 0.0,
        })
    return out


def _flatten(params: dict, prefix: str = ""):
    for key, value in params.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            yield from _flatten(value, f"{name}.")
        elif isinstance(value, bool):
            continue
        elif isinstance(value, (int, float)):
            yield name, float(value)


def _factors(params_rows: list[dict], total: int) -> list[dict]:
    values: dict[str, list[float]] = defaultdict(list)
    for params in params_rows:
        present = dict(_flatten(params))
        for name, value in present.items():
            values[name].append(value)
        # A factor missing from this record contributes to ``missing`` below
        # because its list is shorter than the record count.
    out = []
    for name in sorted(values):
        seen = values[name]
        out.append({
            "name": name,
            "n": len(seen),
            "min": min(seen),
            "max": max(seen),
            "distinct": len(set(seen)),
            "missing": total - len(seen),
        })
    return out


def _replicates(project: Project, rows: list[tuple[str, dict]]) -> dict:
    plugin: Plugin = load_plugin(project.plugin)
    keys = [plugin.group_key(params) for _record, params in rows]
    if any(key is not None for key in keys):
        counts = Counter(key for key in keys if key is not None)
    else:
        # Fall back to the record id's prefix: records written by one execution
        # share it. Groups of one are not replicates, so they do not count.
        prefixes = Counter(
            record.rsplit("/", 1)[0] if "/" in record else record
            for record, _params in rows
        )
        counts = Counter({key: n for key, n in prefixes.items() if n > 1})

    sizes = list(counts.values())
    if not sizes:
        return {"groups": 0, "median_n": 0, "min_n": 0, "max_n": 0}
    return {
        "groups": len(sizes),
        "median_n": statistics.median(sizes),
        "min_n": min(sizes),
        "max_n": max(sizes),
    }

