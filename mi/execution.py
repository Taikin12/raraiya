"""How an execution actually runs.

`runner.run` used to be a single `subprocess.run` call. That is right for a
laptop and wrong for the three things this harness is heading towards: jobs that
outlive the server, work on a remote box, and a watchdog that needs to look at a
run *while it is running*.

So execution is split into a small interface with four verbs:

    start()  -> begin; nothing is known yet
    poll()   -> (state, exit_code); state is running | done | failed
    tail()   -> new log text since the last call
    stop()   -> ask it to stop

`LocalExecution` implements those over a detached child process and keeps the
observable behaviour identical to the old blocking call: same argv, same log
file, same exit code, same `exec.json` fields (with three added).

Nothing here knows about stages, records or the server. `runner.run` composes an
execution with provenance; the server composes it with a queue.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

#: process states, deliberately few. `failed` means "ended without a usable
#: exit code", which is different from "ended with a nonzero code".
RUNNING, DONE, FAILED, STOPPED = "running", "done", "failed", "stopped"


@dataclass
class ExecutionState:
    state: str
    exit_code: int | None = None
    reason: str = ""

    @property
    def finished(self) -> bool:
        return self.state != RUNNING


class Execution:
    """Base class: the four verbs, and the contract they must honour."""

    node: str = "local"

    def start(self) -> None:
        raise NotImplementedError

    def poll(self) -> ExecutionState:
        raise NotImplementedError

    def tail(self, limit: int | None = None) -> str:
        """Log text produced since the previous call (or the last `limit` bytes)."""
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    # -------------------------------------------------- helpers

    def cleanup(self) -> None:
        """Release anything held (a GPU slot, a remote tunnel). Best effort."""


class LocalExecution(Execution):
    """A detached local child process.

    Detached on purpose: the daemon may restart while a run is in flight, and a
    child in the same process group would be killed with it. The pid is recorded
    in `exec.json` so a restarted server can re-attach by polling it.

    The log is a file, not a pipe. A pipe would fill up and block the child if
    nobody reads it, which is exactly what happens when the server is not
    watching; a file never blocks and `tail()` can always catch up.
    """

    node = "local"

    def __init__(self, argv: list[str], cwd: Path, log_path: Path, *,
                 env: dict[str, str] | None = None, use_shell: bool = False,
                 exit_code_path: Path | None = None):
        self.argv = argv
        self.cwd = cwd
        self.log_path = log_path
        self.env = env or {}
        self.use_shell = use_shell
        #: Written by a shell wrapper when the child exits. The remote backend
        #: always does this; doing it locally too is what lets a restarted server
        #: recover a finished run instead of declaring it vanished.
        self.exit_code_path = exit_code_path
        self._proc: subprocess.Popen | None = None
        self._offset = 0
        self._state = ExecutionState(RUNNING)
        self._pid = 0

    # -------------------------------------------------- verbs

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = self.log_path.open("wb")
        argv = self.argv
        if self.exit_code_path is not None:
            # A shell wrapper is the only portable way to record the exit status
            # of an arbitrary command after the process is gone.
            self.exit_code_path.parent.mkdir(parents=True, exist_ok=True)
            command = " ".join(shlex.quote(str(a)) for a in self.argv)
            argv = [
                "/bin/sh", "-c",
                # `cmd; code=$?; echo; exit $code` — capture the status, write it,
            # then return it so the parent sees the real failure too. A bare
            # `cmd; echo $? > f` would report the wrapper's own success.
            f"{command}; code=$?; echo $code > {shlex.quote(str(self.exit_code_path))}; exit $code",
            ]
        try:
            self._proc = subprocess.Popen(
                argv,
                cwd=self.cwd,
                env={**os.environ, **self.env},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # detach from our process group
            )
        finally:
            log.close()  # the child holds its own descriptor
        self._pid = self._proc.pid
        self._state = ExecutionState(RUNNING)

    @property
    def pid(self) -> int:
        return self._pid

    def poll(self) -> ExecutionState:
        if self._proc is None:
            return ExecutionState(FAILED, None, "not_started")
        if self._state.finished:
            return self._state
        code = self._proc.poll()
        if code is None:
            return self._state
        # The process ended; make sure the log is flushed before anyone reads it.
        self._state = ExecutionState(DONE if code == 0 else FAILED, code,
                                     "" if code == 0 else "nonzero_exit")
        return self._state

    def tail(self, limit: int | None = None) -> str:
        if limit is not None:
            try:
                size = self.log_path.stat().st_size
            except OSError:
                return ""
            return _read_from(self.log_path, max(0, size - limit))
        data = _read_bytes(self.log_path, self._offset)
        self._offset += len(data)          # bytes, not characters
        return data.decode("utf-8", errors="replace")

    def stop(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            return
        try:
            # Negative pid: the whole detached group, so children die too.
            os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                self._proc.terminate()
            except OSError:
                return
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        self._state = ExecutionState(STOPPED, self._proc.returncode, "stopped")


def _read_bytes(path: Path, offset: int) -> bytes:
    if not path.exists():
        return b""
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, offset))
            return fh.read()
    except OSError:
        return b""


def _read_from(path: Path, offset: int) -> str:
    return _read_bytes(path, offset).decode("utf-8", errors="replace")


# ---------------------------------------------------------------- detached runs

#: A run whose pid we know but whose process object we do not (server restarted,
#: or the run was started by an earlier invocation). All we can do is ask the OS.
class DetachedExecution(Execution):
    """An execution observed only through its pid and its files."""

    node = "local"

    def __init__(self, pid: int, log_path: Path, exit_code_path: Path | None = None,
                 *, node: str = "local"):
        self._pid = int(pid or 0)
        self.log_path = log_path
        self.exit_code_path = exit_code_path
        self.node = node
        self._offset = 0
        self._state = ExecutionState(RUNNING)

    @property
    def pid(self) -> int:
        return self._pid

    def start(self) -> None:
        raise RuntimeError("a detached execution is already running")

    def poll(self) -> ExecutionState:
        if self._state.finished:
            return self._state

        # Prefer an explicit exit code file: it is the contract for remote runs
        # and survives the process disappearing.
        if self.exit_code_path is not None and self.exit_code_path.exists():
            try:
                code = int(self.exit_code_path.read_text().strip() or "-1")
            except (OSError, ValueError):
                code = -1
            self._state = ExecutionState(DONE if code == 0 else FAILED, code,
                                         "" if code == 0 else "nonzero_exit")
            return self._state

        if not _pid_alive(self._pid):
            # The process is gone and it never wrote an exit code. That is not a
            # success and not a clean failure: say so explicitly rather than
            # guessing zero.
            self._state = ExecutionState(
                FAILED, None, "process_vanished_without_exit_code"
            )
            return self._state
        return self._state

    def tail(self, limit: int | None = None) -> str:
        if limit is not None:
            try:
                size = self.log_path.stat().st_size
            except OSError:
                return ""
            return _read_from(self.log_path, max(0, size - limit))
        data = _read_bytes(self.log_path, self._offset)
        self._offset += len(data)          # bytes, not characters
        return data.decode("utf-8", errors="replace")

    def stop(self) -> None:
        if not _pid_alive(self._pid):
            self._state = ExecutionState(STOPPED, None, "already_gone")
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(self._pid, sig)
            except ProcessLookupError:
                break
            except PermissionError:
                break
            deadline = time.time() + 3
            while time.time() < deadline:
                if not _pid_alive(self._pid):
                    self._state = ExecutionState(STOPPED, None, "stopped")
                    return
                time.sleep(0.1)
        self._state = ExecutionState(STOPPED, None, "stop_requested")


def process_start_time(pid: int) -> float | None:
    """When did this pid start, in seconds since the boot? Linux only.

    Needed because a pid is reused. `kill -0` says "something has this number",
    not "the run we recorded still owns it". Comparing process start times is the
    only cheap way to tell a live job from a recycled number.

    Returns None where /proc is unavailable (macOS, Windows). Callers must then
    fall back to a conservative check rather than assume the pid is ours.
    """
    if pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    # Field 22 (starttime) is after the command name, which is parenthesised and
    # may itself contain spaces; split after the last ')'.
    try:
        tail = data[data.rindex(b")") + 1:].split()
        return float(tail[19]) / os.sysconf("SC_CLK_TCK")
    except (ValueError, IndexError, OSError):
        return None


def boot_time() -> float | None:
    """Seconds since boot when the process started working, i.e. wall clock now
    minus seconds since boot. Used to compare against process start times."""
    try:
        with open("/proc/uptime", "rb") as fh:
            uptime = float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return time.time() - uptime


def started_after(pid: int, iso_timestamp: str) -> bool:
    """Is this process younger than the given ISO time?

    A run recorded at T cannot be a process that existed before T. If the answer
    is False the pid has been recycled and must not be watched.
    """
    from datetime import datetime

    try:
        recorded = datetime.fromisoformat(iso_timestamp).timestamp()
    except (TypeError, ValueError):
        return True   # no usable timestamp: do not block recovery on it
    return _pid_newer_than(pid, recorded)


def _pid_newer_than(pid: int, when: float) -> bool:
    start = process_start_time(pid)
    boot = boot_time()
    if start is None or boot is None:
        return True   # cannot tell (not Linux): allow it, documented trade-off
    return boot + start >= when - 2.0   # 2s slack for timestamp rounding


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, not ours
    except OSError:
        return False
    return True


# ---------------------------------------------------------------- records

@dataclass
class ExecutionRecord:
    """The durable half: everything exec.json holds."""

    exec_id: str = ""
    project: str = ""
    stage: str = ""
    target: str = ""
    target_kind: str = "local"
    node: str = "local"
    fingerprint: str = ""
    params: dict = field(default_factory=dict)
    argv: list[str] = field(default_factory=list)
    cwd: str = ""
    status: str = RUNNING
    reason: str = ""
    pid: int = 0
    exit_code: int | None = None
    started_at: str = ""
    finished_at: str = ""
    git: str = ""
    actor: str = ""
    log: str = ""
    python: str = ""
    host: str = ""

    def as_dict(self) -> dict:
        return {
            "exec": self.exec_id,
            "project": self.project,
            "stage": self.stage,
            "target": self.target,
            "target_kind": self.target_kind,
            "node": self.node,
            "fingerprint": self.fingerprint,
            "params": self.params,
            "argv": self.argv,
            "cwd": self.cwd,
            "status": self.status,
            "reason": self.reason,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "git": self.git,
            "actor": self.actor,
            "log": self.log,
            "python": self.python,
            "host": self.host,
        }

    def write(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "exec.json"
        path.write_text(json.dumps(self.as_dict(), ensure_ascii=False, indent=2) + "\n")
        return path

    @classmethod
    def load(cls, directory: Path) -> "ExecutionRecord | None":
        """Read exec.json, including files written before status/pid/node existed.

        `exec` vs `exec_id` and the missing fields are handled here rather than at
        every call site, so old projects keep working after an upgrade.
        """
        path = directory / "exec.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError:
            return None

        data = dict(data)
        if "exec_id" not in data:
            data["exec_id"] = data.get("exec") or directory.name
        data.setdefault("node", "local")
        data.setdefault("target_kind", data.get("target_kind", "local"))
        # An old file has an exit code but no status. Infer it once, so the rest
        # of the code can rely on status being present.
        if "status" not in data:
            code = data.get("exit_code")
            data["status"] = DONE if code == 0 else (FAILED if code is not None else RUNNING)
        data.setdefault("reason", "")

        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})

    @classmethod
    def running(cls, project_root: Path) -> list["ExecutionRecord"]:
        """Executions that claim to be running. Used to re-attach after a restart."""
        base = project_root / "execs"
        if not base.is_dir():
            return []
        out = []
        for directory in sorted(base.iterdir(), reverse=True):
            record = cls.load(directory)
            if record is not None and record.status == RUNNING:
                out.append(record)
        return out
