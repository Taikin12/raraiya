"""Runs that outlive the server.

The failure this prevents: restart the daemon, the running job disappears from
the list, its result is never collected, and a re-submit runs it twice.

The dangerous part is the pid. A pid is reused, so "alive" is not "ours". These
tests pin the guard as much as the happy path.
"""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mi import execution, scaffold
from mi.manifest import load as load_manifest
from mi.server import recovery


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "proj"
    scaffold.create(root, "proj")
    # A stage whose output the generic plugin can parse.
    (root / "out").mkdir(exist_ok=True)
    return load_manifest(root)


def write_exec(project, exec_id, *, pid, status="running", started_at=None,
               exit_code=None, log="stdout.log"):
    directory = project.root / "execs" / exec_id
    directory.mkdir(parents=True, exist_ok=True)
    now = started_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    (directory / "exec.json").write_text(json.dumps({
        "exec": exec_id, "project": project.name, "stage": "run",
        "target": "local", "target_kind": "local", "node": "local",
        "fingerprint": "fp", "params": {}, "argv": ["true"], "cwd": str(project.root),
        "status": status, "pid": pid, "exit_code": exit_code,
        "started_at": now, "finished_at": "", "git": "", "actor": "t",
        "log": log, "python": "", "host": "",
    }, indent=2))
    (directory / "stdout.log").write_text("")
    return directory


def read_exec(project, exec_id):
    return json.loads((project.root / "execs" / exec_id / "exec.json").read_text())


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- orphan detection

def test_orphans_lists_only_running(project):
    write_exec(project, "a", pid=1, status="running")
    write_exec(project, "b", pid=2, status="done", exit_code=0)
    ids = [r.exec_id for r in recovery.orphans(project)]
    assert ids == ["a"]


def test_no_orphans_is_not_an_error(project):
    assert recovery.orphans(project) == []
    assert recovery.recover(project) == []


# ---------------------------------------------------------------- verdicts

def test_exit_code_file_wins_over_the_pid(project):
    """The child writes the code just before it dies; trust it over 'is alive'."""
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("0\n")
    verdict = recovery.adopt(project, execution.ExecutionRecord.load(directory))
    assert verdict.action == "finished"
    assert read_exec(project, "a")["status"] == "done"
    assert read_exec(project, "a")["exit_code"] == 0


def test_nonzero_exit_code_file_marks_failed(project):
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("7\n")
    recovery.adopt(project, execution.ExecutionRecord.load(directory))
    assert read_exec(project, "a")["status"] == "failed"
    assert read_exec(project, "a")["exit_code"] == 7


def test_a_live_process_started_after_the_run_is_adopted(project):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        directory = write_exec(project, "a", pid=proc.pid, started_at=now_iso())
        verdict = recovery.adopt(project, execution.ExecutionRecord.load(directory))
        assert verdict.action == "adopted", verdict
        assert read_exec(project, "a")["status"] == "running"
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_a_recycled_pid_is_not_adopted(project):
    """The bug this guard exists for: the number is alive, but it is not ours."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        # Claim the run started *after* now, so a process that predates it cannot
        # be it. This stands in for "pid was reused".
        future = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()
        directory = write_exec(project, "a", pid=proc.pid, started_at=future)
        verdict = recovery.adopt(project, execution.ExecutionRecord.load(directory))
        assert verdict.action == "gone"
        assert "reused" in verdict.reason
        assert read_exec(project, "a")["status"] == "failed"
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_a_dead_pid_is_marked_failed(project):
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=5)
    directory = write_exec(project, "a", pid=proc.pid, started_at=now_iso())
    verdict = recovery.adopt(project, execution.ExecutionRecord.load(directory))
    assert verdict.action == "gone"
    record = read_exec(project, "a")
    assert record["status"] == "failed"
    assert record["reason"] == "process_vanished_without_exit_code"


def test_pid_zero_is_treated_as_gone(project):
    directory = write_exec(project, "a", pid=0, started_at=now_iso())
    verdict = recovery.adopt(project, execution.ExecutionRecord.load(directory))
    assert verdict.action == "gone"


# ---------------------------------------------------------------- collection

def test_finished_orphan_is_collected(project):
    """A recovered job must produce the records it would have produced live."""
    out = project.root / "out" / "example.json"
    out.write_text(json.dumps({"example_metric": 1.0}))
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("0\n")
    results = recovery.recover(project)
    assert results[0].action == "finished"
    from mi.record import discover
    assert len(discover(project.root, project.result_dir)) == 1


def test_a_failed_orphan_is_not_collected(project):
    out = project.root / "out" / "example.json"
    out.write_text(json.dumps({"example_metric": 1.0}))
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("2\n")
    recovery.recover(project)
    from mi.record import discover
    assert discover(project.root, project.result_dir) == []


def test_recovery_publishes_events(project):
    from mi.server.events import Bus
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("0\n")
    bus = Bus()
    recovery.recover(project, bus)
    with bus.subscribe() as sub:
        kinds = [next(sub).kind]
    assert "recovery.reconciled" in kinds


# ---------------------------------------------------------------- pid guard

def test_start_time_is_available_on_linux():
    if not Path("/proc").is_dir():
        pytest.skip("not Linux")
    start = execution.process_start_time(os.getpid())
    assert start is not None and start > 0


def test_started_after_accepts_a_run_that_began_before_this_process(project):
    if not Path("/proc").is_dir():
        pytest.skip("not Linux")
    past = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat()
    assert execution.started_after(os.getpid(), past) is True


def test_started_after_rejects_a_run_that_began_after_this_process(project):
    if not Path("/proc").is_dir():
        pytest.skip("not Linux")
    future = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()
    assert execution.started_after(os.getpid(), future) is False


def test_started_after_tolerates_a_missing_timestamp():
    assert execution.started_after(os.getpid(), "") is True


def test_local_runs_write_an_exit_code_file(project):
    """Without this a restarted server cannot tell 'finished' from 'vanished'.

    The SSH backend always wrote exit_code.txt; the local one did not, so
    recovery marked completed local runs as failed. Found by actually restarting
    the server mid-run.
    """
    from mi import runner

    stage = project.stage("run")
    experiment, record = runner.start(project, stage, {}, actor="test")
    runner.wait(experiment, record, project.root / "execs" / record.exec_id)
    exit_file = project.root / "execs" / record.exec_id / "exit_code.txt"
    assert exit_file.is_file(), "a local run must record its exit code"
    assert exit_file.read_text().strip() == "0"


def test_a_local_failure_records_its_code(project):
    from mi import runner

    manifest = project.root / "mi.toml"
    manifest.write_text(manifest.read_text().replace(
        'cmd = "python3 scripts/run.py"', 'cmd = "python3 -c \'import sys; sys.exit(5)\'"'))
    from mi.manifest import load as load_manifest
    reloaded = load_manifest(project.root)

    experiment, record = runner.start(reloaded, reloaded.stage("run"), {}, actor="t")
    result = runner.wait(experiment, record, reloaded.root / "execs" / record.exec_id)
    assert result.exit_code == 5
    exit_file = reloaded.root / "execs" / record.exec_id / "exit_code.txt"
    assert exit_file.read_text().strip() == "5"


def test_recovered_finished_run_is_collected(project):
    """End to end: adopt, wait, collect."""
    out = project.root / "out" / "example.json"
    out.write_text(json.dumps({"example_metric": 7.0}))
    directory = write_exec(project, "a", pid=os.getpid())
    (directory / "exit_code.txt").write_text("0\n")
    results = recovery.recover(project)
    assert results[0].action == "finished"
    assert "collected 1 records" in results[0].reason
