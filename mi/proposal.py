"""Proposals: what to measure next, and why.

A proposal is not a result. It is written to its own file
(``proposals/<id>.json``, schema ``mi.proposal/1``) so it can be reviewed,
approved, or rejected — and so it can never be mistaken for a recorded value.

The split matters: ``record`` is evidence of what happened, ``proposal`` is an
argument about what should happen. An agent may create the latter freely and the
former not at all.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .record import digest

SCHEMA = "mi.proposal/1"
STATUSES = ("proposed", "approved", "running", "done", "rejected")


class ProposalError(RuntimeError):
    pass


@dataclass
class Proposal:
    project: str
    id: str
    title: str
    rationale: str = ""
    params: dict = field(default_factory=dict)
    predicted: dict = field(default_factory=dict)
    metric: str = ""
    kind: str = "bo"
    proposed_by: str = "human"
    approved_by: str = ""
    model: str = ""
    status: str = "proposed"
    created_at: str = ""
    run_record: str = ""

    def as_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "project": self.project,
            "id": self.id,
            "title": self.title,
            "rationale": self.rationale,
            "params": self.params,
            "predicted": self.predicted,
            "metric": self.metric,
            "kind": self.kind,
            "proposed_by": self.proposed_by,
            **({"approved_by": self.approved_by} if self.approved_by else {}),
            "model": self.model,
            "status": self.status,
            "created_at": self.created_at or _now(),
            **({"run_record": self.run_record} if self.run_record else {}),
        }


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def make_id(params: dict, metric: str) -> str:
    """Stable id: the same suggestion twice is the same proposal."""
    return digest(json.dumps(params, sort_keys=True, ensure_ascii=False), metric, length=12)


def validate(data: dict) -> Proposal:
    if data.get("schema") != SCHEMA:
        raise ProposalError(f"expected schema {SCHEMA}")
    if data.get("status") not in STATUSES:
        raise ProposalError(f"invalid status {data.get('status')!r}")
    for key in ("project", "id", "title"):
        if not data.get(key):
            raise ProposalError(f"missing {key}")
    field_names = set(Proposal.__dataclass_fields__)
    return Proposal(**{k: v for k, v in data.items() if k in field_names})


def write(project_root: Path, proposal: Proposal) -> Path:
    directory = project_root / "proposals"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{proposal.id}.json"
    path.write_text(json.dumps(proposal.as_dict(), ensure_ascii=False, indent=2) + "\n")
    return path


def discover(project_root: Path) -> list[tuple[Path, Proposal]]:
    directory = project_root / "proposals"
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.json")):
        try:
            out.append((path, validate(json.loads(path.read_text()))))
        except (ProposalError, json.JSONDecodeError):
            continue
    return out


def load(project_root: Path, proposal_id: str) -> Proposal | None:
    path = project_root / "proposals" / f"{proposal_id}.json"
    if not path.is_file():
        return None
    return validate(json.loads(path.read_text()))


def set_status(project_root: Path, proposal_id: str, status: str, *, actor: str = "") -> Proposal:
    proposal = load(project_root, proposal_id)
    if proposal is None:
        raise ProposalError(f"no such proposal: {proposal_id}")
    if status not in STATUSES:
        raise ProposalError(f"invalid status {status!r}; expected one of {STATUSES}")
    proposal.status = status
    if status in ("approved", "rejected") and actor:
        # Keep the *first* decision: re-approving after a rejection should not
        # erase who originally said no.
        proposal.approved_by = proposal.approved_by or actor
    write(project_root, proposal)
    return proposal
