"""The SSH backend, tested against shims.

There is no usable ssh target in CI, and requiring one would make this suite
unrunnable. What actually needs testing is the *protocol*: what commands are
sent, what the wrapper script looks like, and how exit codes and missing exit
codes map to states. Shims record the command and reply with canned output, which
tests exactly that.
"""

import json
import sys
from pathlib import Path

import pytest

from mi import nodes
from mi.execution import DONE, FAILED, RUNNING, STOPPED
from mi.remote import SshExecution

SHIM_SOURCE = '''#!/usr/bin/env python3
import json, sys, pathlib
CALLS = pathlib.Path(__CALLS__)
calls = json.loads(CALLS.read_text()) if CALLS.exists() else []
calls.append(sys.argv[1:])
CALLS.write_text(json.dumps(calls))
arg = " ".join(sys.argv[1:])
for match, out, code in __REPLIES__:
    if match in arg:
        sys.stdout.write(out)
        sys.exit(code)
sys.exit(0)
'''


class Shim:
    """A fake ssh/rsync that records invocations and replies from a script."""

    def __init__(self, path: Path, replies):
        self.path = path
        self.replies = list(replies)   # [(match_substring, stdout, returncode)]
        source = (
            SHIM_SOURCE
            .replace("__CALLS__", repr(str(path) + ".calls"))
            .replace("__REPLIES__", repr(self.replies))
        )
        path.write_text(source)
        path.chmod(0o755)

    @property
    def recorded(self) -> list[list[str]]:
        calls = Path(str(self.path) + ".calls")
        return json.loads(calls.read_text()) if calls.exists() else []


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "proj"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "run.py").write_text("print('hi')\n")
    return root


def _launch_call(shim) -> list[str]:
    """The ssh call that starts the job (not the mkdir, which also mentions the
    exit-code file)."""
    for call in reversed(shim.recorded):
        joined = " ".join(call)
        if "sh -c" in joined and "echo $!" in joined:
            return call
    raise AssertionError(f"no launch call in {shim.recorded}")


def make(tmp_path, project, replies, *, gpus=(), env=None):
    ssh = Shim(tmp_path / "ssh", replies)
    rsync = Shim(tmp_path / "rsync", [])
    node = nodes.Node(name="gpu1", kind="ssh", host="gpu-box", workdir="~/raraiya", gpus=gpus)
    ex = SshExecution(node, [sys.executable, "scripts/run.py"], project, "e1",
                      env=env or {}, ssh=str(ssh.path), rsync=str(rsync.path))
    return ex, ssh, rsync


# ---------------------------------------------------------------- start

def test_start_syncs_then_launches(tmp_path, project):
    ex, ssh, rsync = make(tmp_path, project, [("echo $!", "4242\n", 0)])
    ex.start()

    calls = rsync.recorded
    assert calls, "rsync must run"
    assert "-az" in calls[0]
    assert "--exclude" in calls[0]
    assert any("execs" in a for a in calls[0]), "history must not be copied"
    assert calls[0][-2].endswith("proj/")

    commands = [" ".join(c) for c in ssh.recorded]
    assert any("mkdir -p" in c for c in commands)
    assert any("exit_code.txt" in c for c in commands)
    assert ex.pid == 4242


def test_wrapper_redirects_and_records_the_exit_code(tmp_path, project):
    ex, ssh, _ = make(tmp_path, project, [("echo $!", "1\n", 0)])
    ex.start()
    launch = " ".join(_launch_call(ssh))
    assert ">> stdout.log 2>&1" in launch
    assert "echo $? > exit_code.txt" in launch


def test_cuda_index_is_exported_to_the_remote_side(tmp_path, project):
    ex, ssh, _ = make(tmp_path, project, [("echo $!", "1\n", 0)],
                      gpus=(3,), env={"CUDA_VISIBLE_DEVICES": "3"})
    ex.start()
    launch = " ".join(_launch_call(ssh))
    assert "CUDA_VISIBLE_DEVICES=3" in launch


# ---------------------------------------------------------------- poll

def test_poll_reads_a_written_exit_code(tmp_path, project):
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("exit_code.txt", "0\n", 0),
    ])
    ex.start()
    state = ex.poll()
    assert state.state == DONE and state.exit_code == 0


def test_poll_reports_a_nonzero_exit(tmp_path, project):
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("exit_code.txt", "9\n", 0),
    ])
    ex.start()
    state = ex.poll()
    assert state.state == FAILED and state.exit_code == 9


def test_vanished_process_without_exit_code_is_failed(tmp_path, project):
    """The agreed specification, for the remote case too."""
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("exit_code.txt", "", 0),
        ("kill -0", "", 1),
    ])
    ex.start()
    state = ex.poll()
    assert state.state == FAILED
    assert state.reason == "process_vanished_without_exit_code"
    assert state.exit_code is None


def test_alive_without_exit_code_is_still_running(tmp_path, project):
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("exit_code.txt", "", 0),
        ("kill -0", "", 0),
    ])
    ex.start()
    assert ex.poll().state == RUNNING


def test_a_transient_ssh_failure_does_not_declare_failure(tmp_path, project):
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("exit_code.txt", "", 255),
    ])
    ex.start()
    assert ex.poll().state == RUNNING


# ---------------------------------------------------------------- tail / stop

def test_tail_is_incremental_over_ssh(tmp_path, project):
    ex, _ssh, _ = make(tmp_path, project, [
        ("echo $!", "7\n", 0),
        ("tail -c +1", "first\n", 0),
        ("tail -c +7", "second\n", 0),
    ])
    ex.start()
    assert "first" in ex.tail()
    second = ex.tail()
    assert "second" in second


def test_stop_kills_the_remote_process_group(tmp_path, project):
    ex, ssh, _ = make(tmp_path, project, [("echo $!", "55\n", 0)])
    ex.start()
    ex.stop()
    assert ex.poll().state == STOPPED
    assert any("kill -TERM -55" in " ".join(c) for c in ssh.recorded)


def test_cleanup_keeps_the_remote_directory(tmp_path, project):
    """The remote dir holds the log and the exit code: it is the evidence."""
    ex, ssh, _ = make(tmp_path, project, [("echo $!", "1\n", 0)])
    ex.start()
    before = len(ssh.recorded)
    ex.cleanup()
    assert len(ssh.recorded) == before, "cleanup must not delete evidence"


# ---------------------------------------------------------------- config

def test_a_node_without_host_is_rejected(project):
    node = nodes.Node(name="broken", kind="ssh", host="", workdir="~/x")
    with pytest.raises(ValueError, match="host"):
        SshExecution(node, ["true"], project, "e")


def test_a_node_without_workdir_is_rejected(project):
    node = nodes.Node(name="broken", kind="ssh", host="h", workdir="")
    with pytest.raises(ValueError, match="workdir"):
        SshExecution(node, ["true"], project, "e")
