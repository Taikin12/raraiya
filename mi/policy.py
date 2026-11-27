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

#: Defaults for the two hard limits. Both are deliberately conservative: a retry
#: is for "the node had a hiccup", not for "try until it works". A stage that
#: genuinely needs more says so in mi.toml.
DEFAULT_MAX_ATTEMPTS = 1
DEFAULT_MAX_TOTAL_MIN = 240.0

#: Diagnosing an anomaly costs an LLM round trip, which is far more expensive per
#: second than the compute being watched. These caps are deliberately tight: a
#: watchdog that calls the model on every hiccup is a watchdog nobody leaves on.
DEFAULT_MAX_DIAGNOSES_PER_JOB = 2
DEFAULT_MAX_DIAGNOSES_PER_HOUR = 10


@dataclass
class Verdict:
    allowed: bool
    reason: str
    estimated_min: float
    heavy: bool
    needs_approval: bool
    #: which attempt this would be (1-based), and the stage's ceiling
    attempt: int = 1
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    #: minutes already spent on this stage in this project, and the ceiling
    spent_min: float = 0.0
    max_total_min: float = DEFAULT_MAX_TOTAL_MIN

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "estimated_min": round(self.estimated_min, 1),
            "heavy": self.heavy,
            "needs_approval": self.needs_approval,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "spent_min": round(self.spent_min, 1),
            "max_total_min": round(self.max_total_min, 1),
        }

    @property
    def exhausted(self) -> bool:
        return self.attempt > self.max_attempts or self.spent_min >= self.max_total_min


def diagnostic_limits() -> tuple[int, int]:
    """(per job, per hour) caps on agent diagnoses, from the environment."""
    per_job = int(os.getenv("MI_MAX_DIAGNOSES_PER_JOB", DEFAULT_MAX_DIAGNOSES_PER_JOB))
    per_hour = int(os.getenv("MI_MAX_DIAGNOSES_PER_HOUR", DEFAULT_MAX_DIAGNOSES_PER_HOUR))
    return max(0, per_job), max(0, per_hour)


class DiagnosticBudget:
    """Counts agent diagnoses. In-process, because it guards a running daemon.

    Not persisted on purpose: after a restart, letting the watchdog speak again is
    the safer failure mode than locking it out forever.
    """

    def __init__(self, per_job: int | None = None, per_hour: int | None = None):
        pj, ph = diagnostic_limits()
        self.per_job = pj if per_job is None else per_job
        self.per_hour = ph if per_hour is None else per_hour
        self._by_job: dict[str, int] = {}
        self._times: list[float] = []

    def _recent(self) -> list[float]:
        cutoff = time.time() - 3600
        self._times = [t for t in self._times if t >= cutoff]
        return self._times

    def allowed(self, job_id: str) -> tuple[bool, str]:
        if self.per_job <= 0 or self.per_hour <= 0:
            return False, "診断は無効（上限 0）"
        used = self._by_job.get(job_id, 0)
        if used >= self.per_job:
            return False, f"このジョブの診断上限（{self.per_job} 回）に達している"
        if len(self._recent()) >= self.per_hour:
            return False, f"1 時間あたりの診断上限（{self.per_hour} 回）に達している"
        return True, ""

    def consume(self, job_id: str) -> None:
        self._by_job[job_id] = self._by_job.get(job_id, 0) + 1
        self._times.append(time.time())

    def usage(self, job_id: str) -> dict:
        return {
            "job": self._by_job.get(job_id, 0),
            "job_limit": self.per_job,
            "last_hour": len(self._recent()),
            "hour_limit": self.per_hour,
        }


def limits(stage: Stage) -> tuple[int, float]:
    """A stage's retry and cumulative-cost ceilings."""
    attempts = int(getattr(stage, "max_attempts", 0) or 0) or DEFAULT_MAX_ATTEMPTS
    total = float(getattr(stage, "max_total_min", 0) or 0) or DEFAULT_MAX_TOTAL_MIN
    return max(1, attempts), max(0.0, total)


def history(project: Project, stage: str) -> dict:
    """What has already happened for this stage in this project.

    Counts *attempts*, not successes: the limit exists to stop a loop, and a loop
    of failures is the case that matters.
    """
    base = project.root / "execs"
    attempts = 0
    spent = 0.0
    if not base.is_dir():
        return {"attempts": 0, "spent_min": 0.0}
    for directory in base.iterdir():
        meta = directory / "exec.json"
        if not meta.is_file():
            continue
        try:
            data = json.loads(meta.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("stage") != stage:
            continue
        attempts += 1
        started, finished = data.get("started_at"), data.get("finished_at")
        if started and finished:
            try:
                from datetime import datetime
                a = datetime.fromisoformat(started)
                b = datetime.fromisoformat(finished)
                spent += max(0.0, (b - a).total_seconds() / 60.0)
            except ValueError:
                pass
    return {"attempts": attempts, "spent_min": spent}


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
          *, budget_min: float | None = None, hist: dict | None = None) -> Verdict:
    """Decide whether this run may proceed.

    Order matters: the hard limits are checked *before* approval, because no
    amount of human approval should permit a runaway loop or an exhausted budget.
    """
    budget = float(os.getenv("MI_BUDGET_MIN", budget_min or DEFAULT_BUDGET_MIN))
    est = estimate_min(stage, n_items)
    max_attempts, max_total = limits(stage)
    hist = hist if hist is not None else history(project, stage.name)
    attempt = hist["attempts"] + 1
    spent = hist["spent_min"]

    base = dict(attempt=attempt, max_attempts=max_attempts,
                spent_min=spent, max_total_min=max_total)

    if attempt > max_attempts:
        return Verdict(False,
                       f"再試行の上限（{max_attempts} 回）に達している",
                       est, True, False, **base)
    if spent >= max_total:
        return Verdict(False,
                       f"累計 {spent:.0f} 分で上限 {max_total:.0f} 分に達している",
                       est, True, False, **base)
    if spent + est > max_total:
        return Verdict(False,
                       f"この実行で累計が上限を超える（{spent:.0f}+{est:.0f} > {max_total:.0f} 分）",
                       est, True, True, **base)

    heavy = stage.heavy or est > budget or stage.gpu >= 2
    if not heavy:
        return Verdict(True, f"軽量（推定 {est:.0f} 分）", est, False, False, **base)

    path = approval_path(project, fingerprint)
    if not path.is_file():
        return Verdict(False, f"承認が必要（推定 {est:.0f} 分 > 予算 {budget:.0f} 分）",
                       est, True, True, **base)
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return Verdict(False, "承認ファイルが壊れている", est, True, True, **base)
    if data.get("fingerprint") != fingerprint:
        return Verdict(False, "承認が別の実行に対するもの", est, True, True, **base)
    if float(data.get("expires", 0)) < time.time():
        return Verdict(False, "承認の有効期限切れ", est, True, True, **base)
    return Verdict(True, f"承認済み（{data.get('by', 'human')}）", est, True, False, **base)
