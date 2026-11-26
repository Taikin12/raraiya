"""What an agent is allowed to do.

Two independent questions:

* **cost** — how expensive is this run? Estimated from the manifest and the
  number of items, so "12 hours of DFT" cannot hide behind a small-looking
  command.
* **authority** — is a human approval token present? Heavy runs require one.

The token is deliberately boring: a file with the run fingerprint and an expiry,
written by the UI or by ``mi approve``. If it is missing, heavy stages refuse.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .manifest import Project, Stage

DEFAULT_BUDGET_MIN = 120.0


@dataclass
class Verdict:
    allowed: bool
    reason: str
    estimated_min: float
    heavy: bool
    needs_approval: bool

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "estimated_min": round(self.estimated_min, 1),
            "heavy": self.heavy,
            "needs_approval": self.needs_approval,
        }


def estimate_min(stage: Stage, n_items: int) -> float:
    per = stage.est_min_per_item or 0.0
    base = max(per * max(n_items, 1), 0.5)
    return base


def approval_path(project: Project, fingerprint: str) -> Path:
    return project.root / ".mi" / "approvals" / f"{fingerprint}.json"


def grant(project: Project, fingerprint: str, *, minutes: float = 30.0, by: str = "human") -> Path:
    path = approval_path(project, fingerprint)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"fingerprint": fingerprint, "expires": time.time() + minutes * 60, "by": by}
        )
        + "\n"
    )
    return path


def check(project: Project, stage: Stage, fingerprint: str, n_items: int,
          *, budget_min: float | None = None) -> Verdict:
    budget = float(os.getenv("MI_BUDGET_MIN", budget_min or DEFAULT_BUDGET_MIN))
    est = estimate_min(stage, n_items)
    heavy = stage.heavy or est > budget or stage.gpu >= 2

    if not heavy:
        return Verdict(True, f"軽量（推定 {est:.0f} 分）", est, False, False)

    path = approval_path(project, fingerprint)
    if not path.is_file():
        return Verdict(False, f"承認が必要（推定 {est:.0f} 分 > 予算 {budget:.0f} 分）", est, True, True)
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return Verdict(False, "承認ファイルが壊れている", est, True, True)
    if data.get("fingerprint") != fingerprint:
        return Verdict(False, "承認が別の実行に対するもの", est, True, True)
    if float(data.get("expires", 0)) < time.time():
        return Verdict(False, "承認の有効期限切れ", est, True, True)
    return Verdict(True, f"承認済み（{data.get('by', 'human')}）", est, True, False)
