"""The ``mi.result/1`` record: validation and content addressing.

A record is the unit of recorded truth. It is a small JSON file under
``<project>/runs/<record_id>/result.json`` and is meant to be committed. Everything
else (the SQLite index, dashboards, notes) is derived from these files.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import SCHEMA_RESULT

SCHEMA_PROPOSAL = "mi.proposal/1"
SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class RecordError(RuntimeError):
    pass


def digest(*parts: str, length: int = 12) -> str:
    h = hashlib.sha256("\x1f".join(str(p) for p in parts).encode())
    return h.hexdigest()[:length]


def slug(text: str, limit: int = 48) -> str:
    s = SAFE.sub("-", str(text)).strip("-")
    return s[:limit] or "x"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Metric:
    name: str
    value: float
    unit: str = ""
    sd: float | None = None
    n: int | None = None
    method: str = ""
    site: str = ""

    def as_dict(self) -> dict:
        out = {"name": self.name, "value": self.value, "unit": self.unit}
        if self.sd is not None:
            out["sd"] = self.sd
        if self.n is not None:
            out["n"] = self.n
        if self.method:
            out["method"] = self.method
        if self.site:
            out["site"] = self.site
        return out


@dataclass
class Record:
    project: str
    record: str
    params: dict = field(default_factory=dict)
    metrics: list[Metric] = field(default_factory=list)
    artifacts: list[dict] = field(default_factory=list)
    env: dict = field(default_factory=dict)
    exec_id: str = ""
    stage: str = ""
    status: str = "ok"
    notes: str = ""
    #: who produced the execution this record came from; "" when unknown
    actor: str = ""

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA_RESULT,
            "project": self.project,
            "record": self.record,
            "stage": self.stage,
            "exec": self.exec_id,
            "status": self.status,
            **({"actor": self.actor} if self.actor else {}),
            "params": self.params,
            "metrics": [m.as_dict() for m in self.metrics],
            "artifacts": self.artifacts,
            "env": self.env,
            **({"notes": self.notes} if self.notes else {}),
        }

    @property
    def value_hash(self) -> str:
        """Hash of the content, ignoring provenance. Used to detect changes."""
        payload = {
            "metrics": sorted(self.as_dict()["metrics"], key=lambda m: (m["name"], m.get("site", ""))),
            "params": self.params,
        }
        return digest(json.dumps(payload, sort_keys=True, ensure_ascii=False), length=16)


def validate(data: dict) -> Record:
    if data.get("schema") != SCHEMA_RESULT:
        raise RecordError(f"expected schema {SCHEMA_RESULT}, got {data.get('schema')!r}")
    for key in ("project", "record"):
        if not data.get(key):
            raise RecordError(f"missing {key}")
    metrics = []
    for m in data.get("metrics") or []:
        if "name" not in m or "value" not in m:
            raise RecordError(f"metric needs name and value: {m!r}")
        try:
            value = float(m["value"])
        except (TypeError, ValueError) as exc:
            raise RecordError(f"metric {m.get('name')} value is not a number: {m['value']!r}") from exc
        if value != value:  # NaN
            raise RecordError(f"metric {m.get('name')} is NaN")
        sd = m.get("sd")
        n = m.get("n")
        metrics.append(
            Metric(
                name=str(m["name"]),
                value=value,
                unit=str(m.get("unit", "")),
                sd=float(sd) if sd is not None else None,
                n=int(n) if n is not None else None,
                method=str(m.get("method", "")),
                site=str(m.get("site", "")),
            )
        )
    return Record(
        project=str(data["project"]),
        record=str(data["record"]),
        params=dict(data.get("params") or {}),
        metrics=metrics,
        artifacts=list(data.get("artifacts") or []),
        env=dict(data.get("env") or {}),
        exec_id=str(data.get("exec") or ""),
        stage=str(data.get("stage") or ""),
        status=str(data.get("status") or "ok"),
        actor=str(data.get("actor") or ""),
        notes=str(data.get("notes") or ""),
    )


def load_file(path: Path) -> Record:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise RecordError(f"{path}: invalid JSON ({exc})") from exc
    return validate(data)


def discover(project_root: Path, result_dir: str) -> list[tuple[Path, Record]]:
    base = project_root / result_dir
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.rglob("result.json")):
        try:
            out.append((path, load_file(path)))
        except RecordError:
            continue
    return out


def write_record(target_dir: Path, record: Record) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / "result.json"
    path.write_text(json.dumps(record.as_dict(), ensure_ascii=False, indent=2) + "\n")
    return path
