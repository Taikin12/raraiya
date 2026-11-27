"""Rules first, model second.

The watchdog exists because a run can succeed and still be wrong: a collapsed
slab exits 0 and reports -8.8 eV. These tests pin down what fires, what does not,
and that the model is called only when it should be.
"""

import time

import pytest

from mi import policy, watchdog


# ---------------------------------------------------------------- classification

def test_a_clean_run_is_not_an_anomaly():
    assert watchdog.from_state(state="done", exit_code=0, reason="",
                               log_tail=["converged in 42 steps"],
                               heartbeat_age=1.0) is None


def test_a_crash_is_an_anomaly():
    a = watchdog.from_state(state="failed", exit_code=2, reason="nonzero_exit",
                            log_tail=["Traceback..."], heartbeat_age=1.0)
    assert a and a.kind == "crash" and "exit 2" in a.detail


def test_a_vanished_process_is_an_anomaly():
    a = watchdog.from_state(state="failed", exit_code=None,
                            reason="process_vanished_without_exit_code",
                            log_tail=[], heartbeat_age=1.0)
    assert a and a.kind == "vanished"


def test_a_stalled_running_job_is_an_anomaly():
    a = watchdog.from_state(state="running", exit_code=None, reason="",
                            log_tail=[], heartbeat_age=1800)
    assert a and a.kind == "stalled"


def test_a_short_quiet_spell_is_not_stalling():
    assert watchdog.from_state(state="running", exit_code=None, reason="",
                               log_tail=[], heartbeat_age=120) is None


def test_a_physically_impossible_value_is_an_anomaly():
    a = watchdog.from_state(state="done", exit_code=0, reason="",
                            log_tail=["relaxed", "dG_H = -8.85", "wrote result"],
                            heartbeat_age=1.0)
    assert a and a.kind == "suspicious"
    assert a.values["dG_H"] == pytest.approx(-8.85)


def test_a_plausible_value_is_not_flagged():
    assert watchdog.from_state(state="done", exit_code=0, reason="",
                               log_tail=["dG_H = -0.46"], heartbeat_age=1.0) is None


def test_bare_energies_are_caught_too():
    found = watchdog.suspicious_values(["E = -9.01 eV after 3 steps"])
    assert found, "a bare eV value outside range should be noticed"


def test_normal_energies_are_not_flagged():
    assert watchdog.suspicious_values(["E = -0.33 eV"]) == {}


# ---------------------------------------------------------------- budget

def test_budget_caps_per_job():
    budget = policy.DiagnosticBudget(per_job=1, per_hour=10)
    assert budget.allowed("j1")[0] is True
    budget.consume("j1")
    ok, why = budget.allowed("j1")
    assert ok is False and "ジョブ" in why


def test_budget_caps_per_hour_across_jobs():
    budget = policy.DiagnosticBudget(per_job=10, per_hour=2)
    budget.consume("a")
    budget.consume("b")
    ok, why = budget.allowed("c")
    assert ok is False and "1 時間" in why


def test_budget_zero_disables_diagnosis():
    budget = policy.DiagnosticBudget(per_job=0, per_hour=10)
    ok, why = budget.allowed("j")
    assert ok is False and "無効" in why


# ---------------------------------------------------------------- diagnose

class FakeAgent:
    def __init__(self, ok=True):
        self.calls = []
        self._ok = ok

    def prompt(self, message, **_kw):
        self.calls.append(message)
        return {"ok": self._ok, "id": "r1"} if self._ok else {"ok": False, "error": "no model"}


def sample_anomaly():
    return watchdog.Anomaly("suspicious", "dG_H=-8.85", ["dG_H = -8.85"])


def test_diagnose_calls_the_agent_once():
    agent = FakeAgent()
    budget = policy.DiagnosticBudget(per_job=2, per_hour=10)
    d = watchdog.diagnose(agent, sample_anomaly(), stage="screen", project="her",
                          budget=budget, job_id="j1")
    assert len(agent.calls) == 1
    assert "dG_H" in agent.calls[0]
    assert d.skipped == ""


def test_diagnose_respects_the_budget_without_calling():
    agent = FakeAgent()
    budget = policy.DiagnosticBudget(per_job=0, per_hour=10)
    d = watchdog.diagnose(agent, sample_anomaly(), stage="s", project="p",
                          budget=budget, job_id="j1")
    assert agent.calls == []
    assert "無効" in d.skipped


def test_diagnose_says_so_without_an_agent():
    budget = policy.DiagnosticBudget(per_job=2, per_hour=10)
    d = watchdog.diagnose(None, sample_anomaly(), stage="s", project="p",
                          budget=budget, job_id="j1")
    assert "未接続" in d.skipped
    assert budget.usage("j1")["job"] == 0, "no call, no consumption"


def test_a_failing_agent_does_not_raise():
    agent = FakeAgent(ok=False)
    budget = policy.DiagnosticBudget(per_job=2, per_hour=10)
    d = watchdog.diagnose(agent, sample_anomaly(), stage="s", project="p",
                          budget=budget, job_id="j1")
    assert "no model" in d.skipped


def test_prompt_forbids_acting():
    assert "Do not run anything" in watchdog.PROMPT
