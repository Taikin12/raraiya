"""Watching a run, and only calling the model when something is actually wrong.

A long calculation fails in three recognisable ways, and two of them are visible
from outside the code that produced them:

* **it crashed** — the exit code says so; the log tail says why;
* **it stopped producing output** — the heartbeat is old but the process is
  alive; often a hang, a deadlock, or a node that stopped responding;
* **it produced nonsense** — the log contains a value that is physically
  impossible. This is the interesting one: the run "succeeds" and the number is
  garbage.

The third is why this exists. A foundation MLP can relax a slab into a collapsed
blob and report a binding energy of −8.8 eV, exit 0, and look fine in a job list.
The plugin already knows what "impossible" means for its own metrics; the watchdog
reuses that judgement rather than inventing a second one.

**The model is not in the loop by default.** Rules detect; the agent is called
once per anomaly, within a budget, to explain and suggest. It cannot itself run
anything: its suggestions go through the same policy as everything else.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

#: log lines that look like "<name> = <number>", "<name>: <number>",
#: "<name> <number>", or a bare "dG_H=-0.46". Deliberately loose: the point is to
#: find candidates for the plugin to judge, not to parse arbitrary text.
NUMBER = re.compile(
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*"
    r"(?P<value>-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
)
BARE = re.compile(r"(?P<value>-?\d+\.\d+(?:[eE][-+]?\d+)?)\s*(?P<unit>eV|kJ/mol|m\^2/s)")


@dataclass
class Anomaly:
    kind: str                     # crash | stalled | suspicious | vanished
    detail: str
    log_tail: list[str] = field(default_factory=list)
    values: dict = field(default_factory=dict)
    detected_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "detail": self.detail,
            "log_tail": self.log_tail[-20:],
            "values": self.values,
            "detected_at": self.detected_at,
        }


@dataclass
class Rules:
    """When to consider a run unhealthy.

    Defaults are chosen to be quiet: a thirteen-minute stage that prints nothing
    for three minutes is normal, and a watchdog that cries at that is ignored
    within a day.
    """

    stall_seconds: float = 900.0       # 15 min without a heartbeat
    max_silence_lines: int = 0         # 0 = do not use log silence at all


def from_state(*, state: str, exit_code: int | None, reason: str,
               log_tail: list[str], heartbeat_age: float,
               rules: Rules = Rules()) -> Anomaly | None:
    """Classify a finished-or-running execution. ``None`` means "fine"."""
    tail = log_tail[-20:]

    if reason == "process_vanished_without_exit_code":
        return Anomaly("vanished", "プロセスが exit code を残さずに消えた", tail)

    if state in ("failed", "stopped") and exit_code not in (0, None):
        return Anomaly("crash", f"異常終了 (exit {exit_code})", tail,
                       {"exit_code": exit_code})

    if state == "running" and heartbeat_age > rules.stall_seconds:
        return Anomaly(
            "stalled",
            f"{heartbeat_age / 60:.0f} 分間 heartbeat がない（プロセスは生存）",
            tail,
        )

    suspicious = suspicious_values(tail)
    if suspicious:
        listed = ", ".join(f"{k}={v:g}" for k, v in suspicious.items())
        return Anomaly("suspicious", f"物理的に不自然な値の可能性: {listed}", tail, suspicious)

    return None


def suspicious_values(lines: list[str], *, bounds: dict[str, tuple[float, float]] | None = None
                      ) -> dict[str, float]:
    """Extract numbers from a log and flag the ones outside plausible bounds.

    Bounds come from the project's plugin when available; otherwise a conservative
    set for the metrics this workspace knows about. A value the plugin would
    reject at record time is exactly the kind of thing worth noticing *during*
    the run, before thirteen more surfaces are computed on top of it.
    """
    bounds = bounds or DEFAULT_BOUNDS
    found: dict[str, float] = {}
    for line in lines:
        for match in NUMBER.finditer(line):
            name = match.group("name")
            if name not in bounds:
                continue
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            lo, hi = bounds[name]
            if not (lo <= value <= hi):
                found[name] = value
        # a bare value with a unit: catch "dG = -8.85 eV"-style output where the
        # name and the number are separated by other words
        for match in BARE.finditer(line):
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            unit = match.group("unit")
            if unit == "eV" and not (DEFAULT_BOUNDS["dG_H"][0] <= value <= DEFAULT_BOUNDS["dG_H"][1]):
                found.setdefault("value_eV", value)
    return found


#: The same physical ranges the HER plugin validates against. Kept here as a
#: fallback for logs that do not name the metric explicitly.
DEFAULT_BOUNDS: dict[str, tuple[float, float]] = {
    "dG_H": (-1.5, 1.5),
    "dG_OH": (-3.0, 3.0),
    "dG_H2O": (-3.0, 3.0),
    "dE_H": (-3.0, 3.0),
    "Ea": (-0.01, 5.0),
}


def bounds_for(plugin) -> dict[str, tuple[float, float]]:
    """Plausible ranges for a metric: the plugin's, over the generic defaults.

    The harness used to hard-code one plugin's ranges by name, which meant the
    default rules silently differed depending on which example was loaded.
    """
    declared = dict(getattr(plugin, "bounds", None) or {})
    return {**DEFAULT_BOUNDS, **declared}


# ---------------------------------------------------------------- diagnosis

@dataclass
class Diagnosis:
    anomaly: Anomaly
    reply: str = ""
    skipped: str = ""
    budget: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "anomaly": self.anomaly.as_dict(),
            "reply": self.reply,
            "skipped": self.skipped,
            "budget": self.budget,
        }


PROMPT = """A calculation in this project has gone wrong. Diagnose it briefly.

Stage: {stage}
Project: {project}
Anomaly: {kind} — {detail}

Last lines of the log:
```
{tail}
```

Say, in at most five short lines:
1. the most likely cause,
2. whether it is worth retrying, and if so with what change,
3. anything that should *not* be retried blindly.

Do not run anything. Use `mi records` or `mi record <id>` if you need history.
"""


def diagnose(agent, anomaly: Anomaly, *, stage: str, project: str,
             budget, job_id: str, timeout: float = 90.0) -> Diagnosis:
    """Ask the agent to explain an anomaly, within budget.

    The budget is checked *before* the call and consumed only if the call is
    actually made, so a refused diagnosis does not itself count.
    """
    ok, why = budget.allowed(job_id)
    if not ok:
        return Diagnosis(anomaly=anomaly, skipped=why, budget=budget.usage(job_id))
    if agent is None:
        return Diagnosis(anomaly=anomaly, skipped="エージェント未接続",
                         budget=budget.usage(job_id))

    tail = "\n".join(anomaly.log_tail[-20:])
    prompt = PROMPT.format(stage=stage, project=project, kind=anomaly.kind,
                           detail=anomaly.detail, tail=tail)
    budget.consume(job_id)
    try:
        result = agent.prompt(prompt)
    except Exception as exc:  # noqa: BLE001 - a watchdog must never crash the run
        return Diagnosis(anomaly=anomaly, skipped=f"診断に失敗: {exc}",
                         budget=budget.usage(job_id))
    if not result.get("ok"):
        return Diagnosis(anomaly=anomaly, skipped=result.get("error", "失敗"),
                         budget=budget.usage(job_id))
    return Diagnosis(anomaly=anomaly, reply="(ストリームで応答中)", budget=budget.usage(job_id))
