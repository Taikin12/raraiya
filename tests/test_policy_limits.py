"""Hard limits: retries and cumulative cost.

These are not preferences. A runaway retry loop and an exhausted budget are the
two ways an automated harness quietly burns a week of compute, so both are
checked *before* approval: no human signature should be able to authorise them.
"""

import json
import time

import pytest

from mi import policy, scaffold


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "p"
    scaffold.create(root, "p")
    return __import__("mi.manifest", fromlist=["load"]).load(root)


def make_exec(project, stage, *, minutes=10.0, status="done", offset=0):
    """Write an exec.json as if a run had happened."""
    directory = project.root / "execs" / f"run{offset:03d}"
    directory.mkdir(parents=True, exist_ok=True)
    started = time.time() - minutes * 60 - offset
    finished = started + minutes * 60
    from datetime import datetime, timezone
    fmt = lambda t: datetime.fromtimestamp(t, timezone.utc).replace(microsecond=0).isoformat()
    (directory / "exec.json").write_text(json.dumps({
        "exec": directory.name, "project": project.name, "stage": stage,
        "status": status, "exit_code": 0 if status == "done" else 1,
        "started_at": fmt(started), "finished_at": fmt(finished),
    }))


# ---------------------------------------------------------------- history

def test_history_counts_attempts_and_spent_time(project):
    make_exec(project, "run", minutes=10, offset=0)
    make_exec(project, "run", minutes=5, offset=1)
    make_exec(project, "other", minutes=99, offset=2)
    hist = policy.history(project, "run")
    assert hist["attempts"] == 2
    assert 14 <= hist["spent_min"] <= 16


def test_history_is_empty_without_execs(project):
    assert policy.history(project, "run") == {"attempts": 0, "spent_min": 0.0}


def test_history_ignores_unreadable_files(project):
    directory = project.root / "execs" / "broken"
    directory.mkdir(parents=True)
    (directory / "exec.json").write_text("{not json")
    assert policy.history(project, "run")["attempts"] == 0


# ---------------------------------------------------------------- limits

def test_default_max_attempts_is_one(project):
    stage = project.stage("run")
    assert policy.limits(stage) == (1, policy.DEFAULT_MAX_TOTAL_MIN)


def test_stage_can_raise_the_limits(project, tmp_path):
    manifest = project.root / "mi.toml"
    manifest.write_text(manifest.read_text().replace(
        "[stages.run]", "[stages.run]\nmax_attempts = 3\nmax_total_min = 90"))
    from mi import manifest as manifest_mod
    reloaded = manifest_mod.load(project.root)
    assert policy.limits(reloaded.stage("run")) == (3, 90.0)


def test_attempt_ceiling_blocks_before_approval(project):
    stage = project.stage("run")
    # Pretend max_attempts is 2 and we have already run twice.
    stage = type(stage)(**{**stage.__dict__, "max_attempts": 2})
    make_exec(project, "run", offset=0)
    make_exec(project, "run", offset=1)
    verdict = policy.check(project, stage, "fp", 1)
    assert not verdict.allowed
    assert "再試行の上限" in verdict.reason
    assert verdict.needs_approval is False, "an exhausted limit is not approvable"


def test_cost_ceiling_blocks_a_new_run_that_would_exceed_it(project):
    # Attempts are not the binding constraint here, so raise them: otherwise the
    # attempt check answers first (which is correct but tests the wrong thing).
    stage = project.stage("run")
    stage = type(stage)(**{**stage.__dict__, "max_attempts": 10,
                           "max_total_min": 30.0, "est_min_per_item": 45.0})
    make_exec(project, "run", minutes=10, offset=0)
    verdict = policy.check(project, stage, "fp", 1)
    assert not verdict.allowed
    assert "上限を超える" in verdict.reason


def test_cost_ceiling_blocks_once_reached(project):
    stage = project.stage("run")
    stage = type(stage)(**{**stage.__dict__, "max_attempts": 10,
                           "max_total_min": 20.0, "est_min_per_item": 1.0})
    make_exec(project, "run", minutes=25, offset=0)
    verdict = policy.check(project, stage, "fp", 1)
    assert not verdict.allowed
    assert "累計" in verdict.reason


def test_approval_does_not_override_a_limit(project):
    """The important property: a signature is authority, not a budget waiver."""
    stage = project.stage("run")
    stage = type(stage)(**{**stage.__dict__, "max_attempts": 1, "heavy": True})
    make_exec(project, "run", offset=0)
    fp = "fp"
    policy.grant(project, fp)
    verdict = policy.check(project, stage, fp, 1)
    assert not verdict.allowed
    assert verdict.needs_approval is False


def test_normal_run_still_passes(project):
    stage = project.stage("run")
    verdict = policy.check(project, stage, "fp", 1)
    assert verdict.allowed
    assert verdict.attempt == 1
    assert verdict.max_attempts == 1


def test_verdict_reports_the_numbers(project):
    stage = project.stage("run")
    make_exec(project, "run", minutes=7, offset=0)
    payload = policy.check(project, stage, "fp", 1).as_dict()
    assert payload["attempt"] == 2
    assert payload["spent_min"] >= 6
    assert payload["max_attempts"] >= 1


def test_exhausted_flag(project):
    verdict = policy.check(project, project.stage("run"), "fp", 1)
    assert not verdict.exhausted
    verdict.attempt = 99
    assert verdict.exhausted
