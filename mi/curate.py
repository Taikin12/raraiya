"""Turning raw measurement files into records.

Ingest already knew how to read *this* workspace's JSON dumps. Curate is for the
other direction: a CSV that a human or an instrument produced, with whatever
column names and units it happens to use.

The pipeline is deliberately boring and auditable:

    read CSV  ->  normalise columns  ->  convert units  ->  flag outliers
              ->  emit mi.result/1  ->  write a report next to it

Nothing is dropped silently. A value outside the plugin's physical range is
flagged in the report and excluded from the curated output, but it stays in the
report so a human can look at it. That is the same rule the rest of the harness
follows: never invent, never quietly discard.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .record import Metric, Record, write_record

#: The unit conversions worth having. Extend as projects need them; a conversion
#: that is not here is reported as unsupported rather than guessed.
UNIT_FACTORS: dict[tuple[str, str], float] = {
    ("eV", "eV"): 1.0,
    ("meV", "eV"): 1e-3,
    ("kJ/mol", "kJ/mol"): 1.0,
    ("kJ/mol", "eV"): 1 / 96.485,
    ("eV", "kJ/mol"): 96.485,
    ("m^2/s", "m^2/s"): 1.0,
    ("cm^2/s", "m^2/s"): 1e-4,
    ("K", "K"): 1.0,
    ("C", "K"): 1.0,        # offset handled separately
    ("nm", "nm"): 1.0,
    ("um", "um"): 1.0,
    ("%", "%"): 1.0,
}

#: Column-name aliasing. The first name is canonical.
ALIASES: dict[str, tuple[str, ...]] = {
    "dG_H": ("dG_H", "dG_H*", "delta_G_H", "dGH", "hydrogen_adsorption_energy"),
    "dG_OH": ("dG_OH", "dG_OH*", "delta_G_OH", "dGOH"),
    "dG_H2O": ("dG_H2O", "dG_H2O*", "delta_G_H2O"),
    "dE_H": ("dE_H", "dE_H*", "delta_E_H", "binding_energy"),
    "Ea": ("Ea", "E_a", "activation_energy", "Ea_eV"),
    "D": ("D", "D_m2_per_s", "diffusivity", "diffusion_coefficient"),
    "sample": ("sample", "name", "id", "label", "system", "material"),
}

#: Matching is case-insensitive and ignores surrounding whitespace, because a CSV
#: written by a human says "dG_H*" as often as "dgh". Build the table lowercased
#: once so the comparison in canonical_columns cannot drift.
CANONICAL = {
    alias.strip().lower(): name
    for name, aliases in ALIASES.items()
    for alias in aliases
}


class CurateError(RuntimeError):
    pass


@dataclass
class Issue:
    row: int
    column: str
    value: str
    reason: str

    def as_dict(self) -> dict:
        return {"row": self.row, "column": self.column, "value": self.value,
                "reason": self.reason}


@dataclass
class CuratedRow:
    label: str
    metrics: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class Report:
    source: str
    rows_in: int = 0
    rows_out: int = 0
    columns: dict[str, str] = field(default_factory=dict)   # original -> canonical
    units: dict[str, str] = field(default_factory=dict)      # canonical -> unit
    issues: list[Issue] = field(default_factory=list)
    dropped: list[Issue] = field(default_factory=list)
    generated: str = ""

    def as_dict(self) -> dict:
        return {
            "schema": "mi.curate/1",
            "source": self.source,
            "generated": self.generated or _now(),
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "columns": self.columns,
            "units": self.units,
            "issues": [i.as_dict() for i in self.issues],
            "dropped": [i.as_dict() for i in self.dropped],
        }


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- units

def convert(value: float, frm: str, to: str) -> float | None:
    """Convert, or return None when the pair is not known.

    ``None`` is reported as an issue, not treated as zero or as the raw value:
    silently mixing kJ/mol with eV is how a table becomes nonsense.
    """
    if frm == to or not frm or not to:
        return value
    if frm == "C" and to == "K":
        return value + 273.15
    factor = UNIT_FACTORS.get((frm, to))
    return None if factor is None else value * factor


def split_unit(cell: str) -> tuple[str, str]:
    """'−0.46 eV' -> ('-0.46', 'eV'). Also accepts a bare number."""
    text = (cell or "").strip().replace("−", "-")
    match = re.match(r"^(?P<num>[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(?P<unit>.*)$", text)
    if not match:
        return text, ""
    return match.group("num"), match.group("unit").strip()


def _number(cell: str) -> float | None:
    try:
        return float(str(cell).strip().replace("−", "-"))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- reading

def read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        rows = list(reader)
    if not rows:
        raise CurateError(f"{path} is empty")
    header = [h.strip() for h in rows[0]]
    body = [r for r in rows[1:] if any(cell.strip() for cell in r)]
    return header, body


def canonical_columns(header: list[str]) -> dict[str, str]:
    """original column -> canonical name, using the alias table."""
    out = {}
    for column in header:
        key = column.strip().lower().replace(" ", "_")
        if key in CANONICAL:
            out[column] = CANONICAL[key]
            continue
        # "dG_H *" and "d G_H" both mean the same column; try without separators.
        squashed = key.replace("_", "").replace("-", "")
        for alias, name in CANONICAL.items():
            if alias.replace("_", "").replace("-", "") == squashed:
                out[column] = name
                break
    return out


# ---------------------------------------------------------------- the pipeline

def curate(path: Path, *, plugin=None, unit_targets: dict[str, str] | None = None,
           bounds: dict[str, tuple[float, float]] | None = None) -> tuple[list[CuratedRow], Report]:
    header, body = read_csv(path)
    mapping = canonical_columns(header)
    if not mapping:
        raise CurateError(
            f"{path}: no recognisable columns. Known names: "
            + ", ".join(sorted(ALIASES))
        )

    targets = dict(unit_targets or {})
    report = Report(source=str(path), rows_in=len(body), columns=mapping)
    rows: list[CuratedRow] = []

    for index, cells in enumerate(body, start=2):   # 2 = first data line
        raw = dict(zip(header, cells))
        label = ""
        metrics: list[dict] = []
        bad = False

        for column, canonical in mapping.items():
            cell = raw.get(column, "")
            if canonical == "sample":
                label = cell.strip()
                continue

            number, unit = split_unit(cell)
            value = _number(number)
            if value is None:
                if cell.strip():
                    report.issues.append(Issue(index, column, cell, "数値として読めない"))
                    bad = True
                continue

            target_unit = targets.get(canonical, unit)
            if unit and target_unit and unit != target_unit:
                converted = convert(value, unit, target_unit)
                if converted is None:
                    report.issues.append(
                        Issue(index, column, cell, f"単位変換が未対応 ({unit} -> {target_unit})"))
                    bad = True
                    continue
                value = converted
            report.units[canonical] = target_unit or unit

            if bounds and canonical in bounds:
                lo, hi = bounds[canonical]
                if not (lo <= value <= hi):
                    reason = f"物理範囲 [{lo}, {hi}] の外"
                    report.dropped.append(Issue(index, column, cell, reason))
                    bad = True
                    continue

            metrics.append({"name": canonical, "value": value,
                            "unit": target_unit or unit})

        if bad and not metrics:
            continue      # nothing usable on this row
        if not label:
            label = f"row{index}"
        rows.append(CuratedRow(label=label, metrics=metrics, raw=raw))

    report.rows_out = len(rows)
    report.generated = _now()
    return rows, report


def to_records(project: str, stage: str, rows: list[CuratedRow], *,
               exec_id: str = "curate") -> list[Record]:
    """Turn curated rows into mi.result/1 records.

    Same shape as anything else the harness produces, so the registry, the notes
    and the proposals all work without knowing where a number came from.
    """
    out = []
    for row in rows:
        metrics = [Metric(m["name"], m["value"], m.get("unit", "")) for m in row.metrics]
        out.append(Record(
            project=project,
            record=f"{stage}/{row.label}",
            stage=stage,
            params={"label": row.label},
            metrics=metrics,
            exec_id=exec_id,
            env={"host": "curate"},
        ))
    return out


def write_curated(project_root: Path, rows: list[CuratedRow], report: Report,
                  *, stage: str = "curated", project: str = "") -> dict:
    """Write the records and the report side by side.

    The report is written even when it is empty: "we looked and found nothing
    wrong" is information, and its absence is ambiguous.
    """
    records = []
    for row in rows:
        records.append(Record(
            # The manifest's name, not the directory name: a project whose folder
            # is "cur" may declare name = "p", and the index filters on the name.
            project=project or project_root.name,
            record=f"{stage}/{row.label}",
            stage=stage,
            params={"label": row.label},
            metrics=[Metric(m["name"], m["value"], m.get("unit", "")) for m in row.metrics],
            exec_id="curate",
            env={"host": "curate"},
        ))

    written = 0
    for record in records:
        target = (project_root / "runs" / record.stage / "curate"
                  / str(record.record).replace("/", "__"))
        write_record(target, record)
        written += 1

    report_dir = project_root / "runs" / stage / "curate"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "report.json"
    report_path.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2) + "\n")

    return {"records": written, "report": str(report_path),
            "rows_in": report.rows_in, "rows_out": report.rows_out,
            "issues": len(report.issues), "dropped": len(report.dropped)}
