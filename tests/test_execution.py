"""The Execution interface, and the contract each backend must honour.

The point of the split is that a run can be observed *while it runs*; the tests
therefore mostly check timing and liveness, not just exit codes.
"""

import json
import sys
import time
from pathlib import Path

import pytest

from mi.execution import (
    DONE, FAILED, RUNNING, STOPPED,
    DetachedExecution, ExecutionRecord, LocalExecution,
)


def wait_for(execution, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = execution.poll()
        if state.finished:
            return state
        time.sleep(0.02)
    raise AssertionError("execution did not finish in time")


# ---------------------------------------------------------------- local

def test_local_runs_and_reports_exit_code(tmp_path):
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "print('hi')"], tmp_path, log)
    ex.start()
    state = wait_for(ex)
    assert state.state == DONE and state.exit_code == 0
    assert "hi" in log.read_text()


def test_local_nonzero_exit_is_failed_not_done(tmp_path):
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "raise SystemExit(3)"], tmp_path, log)
    ex.start()
    state = wait_for(ex)
    assert state.state == FAILED
    assert state.exit_code == 3
    assert state.reason == "nonzero_exit"


def test_tail_is_incremental(tmp_path):
    log = tmp_path / "out.log"
    script = (
        "import time\n"
        "print('one', flush=True)\n"
        "time.sleep(0.3)\n"
        "print('two', flush=True)\n"
    )
    ex = LocalExecution([sys.executable, "-c", script], tmp_path, log)
    ex.start()
    # Wait until the child has actually written; a tail can legitimately be
    # empty immediately after start.
    first = ""
    deadline = time.time() + 5
    while "one" not in first and time.time() < deadline:
        first += ex.tail()
        time.sleep(0.02)
    wait_for(ex)
    second = ex.tail()
    assert "one" in first
    assert "two" in second
    assert "one" not in second  # not repeated: that is what makes it a tail


def test_tail_with_limit_returns_the_end(tmp_path):
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "print('x'*100)"], tmp_path, log)
    ex.start()
    wait_for(ex)
    text = ex.tail(limit=10)
    assert len(text.strip()) <= 10


def test_stop_terminates_a_long_run(tmp_path):
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, log)
    ex.start()
    time.sleep(0.2)
    ex.stop()
    state = ex.poll()
    assert state.state == STOPPED


def test_stop_on_a_finished_run_is_a_noop(tmp_path):
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "pass"], tmp_path, log)
    ex.start()
    wait_for(ex)
    ex.stop()  # must not raise
    assert ex.poll().state == DONE


def test_child_is_detached_from_our_process_group(tmp_path):
    """A daemon restart must not take a running job with it."""
    log = tmp_path / "out.log"
    ex = LocalExecution([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, log)
    ex.start()
    try:
        import os
        assert os.getpgid(ex.pid) != os.getpgid(0)
    finally:
        ex.stop()


# ---------------------------------------------------------------- detached

def test_detached_uses_exit_code_file(tmp_path):
    log = tmp_path / "out.log"
    log.write_text("done\n")
    exit_file = tmp_path / "exit_code.txt"
    exit_file.write_text("0\n")
    ex = DetachedExecution(pid=999999, log_path=log, exit_code_path=exit_file)
    state = ex.poll()
    assert state.state == DONE and state.exit_code == 0


def test_detached_nonzero_exit_file(tmp_path):
    log = tmp_path / "out.log"
    exit_file = tmp_path / "exit_code.txt"
    exit_file.write_text("7\n")
    ex = DetachedExecution(pid=999999, log_path=log, exit_code_path=exit_file)
    state = ex.poll()
    assert state.state == FAILED and state.exit_code == 7


def test_vanished_process_without_exit_code_is_failed(tmp_path):
    """The specification, explicitly: not success, not a clean failure."""
    log = tmp_path / "out.log"
    log.write_text("partial\n")
    ex = DetachedExecution(pid=999999, log_path=log, exit_code_path=tmp_path / "exit_code.txt")
    state = ex.poll()
    assert state.state == FAILED
    assert state.reason == "process_vanished_without_exit_code"
    assert state.exit_code is None


def test_detached_sees_a_real_live_process(tmp_path):
    import subprocess
    log = tmp_path / "out.log"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        ex = DetachedExecution(pid=proc.pid, log_path=log)
        assert ex.poll().state == RUNNING
        ex.stop()
        proc.wait(timeout=5)
        # after stopping, either STOPPED or vanished-without-exit-code is honest
        assert ex.poll().state in (STOPPED, FAILED)
    finally:
        if proc.poll() is None:
            proc.kill()


# ---------------------------------------------------------------- records

def _sample_record(**over):
    base = dict(
        exec_id="e1", project="p", stage="s", target="local", target_kind="local",
        node="local", fingerprint="fp", status=RUNNING,
    )
    base.update(over)
    return ExecutionRecord(**base)


def test_record_roundtrip(tmp_path):
    record = _sample_record(pid=1234, argv=["true"], started_at="2026-01-01T00:00:00+00:00")
    record.write(tmp_path)
    loaded = ExecutionRecord.load(tmp_path)
    assert loaded.exec_id == "e1"
    assert loaded.pid == 1234
    assert loaded.status == RUNNING


def test_record_reads_pre_status_files(tmp_path):
    """Files written before this feature existed still load."""
    (tmp_path / "exec.json").write_text(json.dumps({
        "exec": "old-1", "project": "p", "stage": "s", "target": "local",
        "target_kind": "local", "fingerprint": "fp", "params": {}, "argv": [],
        "cwd": str(tmp_path), "exit_code": 0, "log": "stdout.log",
    }))
    record = ExecutionRecord.load(tmp_path)
    assert record.exec_id == "old-1"
    assert record.status == DONE  # inferred from exit_code
    assert record.node == "local"


def test_record_infers_failed_from_a_nonzero_old_exit_code(tmp_path):
    (tmp_path / "exec.json").write_text(json.dumps({
        "exec": "old-2", "project": "p", "stage": "s", "exit_code": 5,
    }))
    assert ExecutionRecord.load(tmp_path).status == FAILED


def test_running_records_lists_only_unfinished(tmp_path):
    (tmp_path / "execs").mkdir()
    _sample_record(exec_id="a", status=RUNNING).write(tmp_path / "execs" / "a")
    _sample_record(exec_id="b", status=DONE).write(tmp_path / "execs" / "b")
    running = ExecutionRecord.running(tmp_path)
    assert [r.exec_id for r in running] == ["a"]
