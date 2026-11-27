"""Running a stage on a remote box over plain SSH.

The constraints are the ones you get from any machine that is not yours to
administer: no Slurm, no shared filesystem, no scheduler. So:

    rsync the project  ->  nohup the command  ->  watch a pid and an exit code

Everything is files and processes, which is all SSH gives you:

* the exit code goes to ``exit_code.txt`` because there is no other way for a
  remote detached process to tell you how it ended;
* the log is a file the daemon tails with ``tail -c`` from an offset;
* "is it alive" is ``kill -0``;
* a vanished pid with no exit code is ``failed``, never success (specified).

The local side is a thin wrapper: it keeps an offset, decodes, and maps exit
codes onto the same states `LocalExecution` uses.
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

from .execution import (
    DONE, FAILED, RUNNING, STOPPED,
    Execution, ExecutionState,
)
from .nodes import Node


class SshExecution(Execution):
    """A remote run, observed through ssh."""

    def __init__(self, node: Node, argv: list[str], project_root: Path, exec_id: str,
                 *, env: dict[str, str] | None = None, timeout: float = 30.0,
                 ssh: str = "ssh", rsync: str = "rsync"):
        if not node.host:
            raise ValueError(f"node {node.name!r} has no host")
        if not node.workdir:
            raise ValueError(f"node {node.name!r} has no workdir")
        self.node = node.name
        self._node = node
        self.argv = argv
        self.project_root = project_root
        self.exec_id = exec_id
        self.env = env or {}
        self.timeout = timeout
        self._ssh_bin = ssh
        self._rsync_bin = rsync
        self._offset = 0
        self._state = ExecutionState(RUNNING)
        self._pid = 0
        self.remote_dir = f"{node.workdir.rstrip('/')}/{exec_id}"

    # -------------------------------------------------- ssh plumbing

    def _ssh(self, command: str, *, timeout: float | None = None,
             input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
        argv = [
            self._ssh_bin,
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"ConnectTimeout={int(self.timeout)}",
            self._node.host,
            command,
        ]
        try:
            return subprocess.run(
                argv,
                input=input_bytes,
                capture_output=True,
                timeout=timeout or self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            # A timeout is a failure of the *run*, not a crash of the harness:
            # report it the same way as any other ssh problem.
            raise RuntimeError(
                f"ssh {self._node.host}: timed out after {exc.timeout:.0f}s"
            ) from exc

    def _ssh_ok(self, command: str, **kw) -> str:
        result = self._ssh(command, **kw)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or b"").decode(errors="replace").strip()
            raise RuntimeError(f"ssh {self._node.host}: {detail or result.returncode}")
        return result.stdout.decode(errors="replace")

    # -------------------------------------------------- verbs

    def start(self) -> None:
        self._mkdir_remote()
        self._sync_project()
        self._launch()

    def _mkdir_remote(self) -> None:
        self._ssh_ok(
            f"mkdir -p {shlex.quote(self.remote_dir)}"
            f" {shlex.quote(self.remote_dir + '/input')}"
            f" {shlex.quote(self.remote_dir + '/output')}"
        )

    def _sync_project(self) -> None:
        """Copy the project once per execution.

        Excluding ``execs`` matters: without it every run would copy the history
        of every previous run, which grows without bound.
        """
        target = f"{self._node.host}:{self.remote_dir}/input/"
        argv = [self._rsync_bin, "-az", "--delete"]
        for pattern in self._node.rsync_excludes:
            argv += ["--exclude", pattern]
        argv += [f"{self.project_root}/", target]
        result = subprocess.run(argv, capture_output=True, timeout=max(300.0, self.timeout))
        if result.returncode != 0:
            detail = (result.stderr or b"").decode(errors="replace").strip()
            raise RuntimeError(f"rsync to {self._node.host} failed: {detail}")

    def _launch(self) -> None:
        """Start the command detached, recording its pid and exit code.

        The wrapper is a small POSIX sh script because that is what every remote
        login shell can run; it does the one thing ssh lacks, which is to *wait*
        for a background process and write its status somewhere durable.
        """
        cwd = f"{self.remote_dir}/input"
        command = " ".join(shlex.quote(str(a)) for a in self.argv)
        env_pairs = " ".join(f"{k}={shlex.quote(v)}" for k, v in self.env.items())
        script = f"""set -u
cd {shlex.quote(cwd)}
: > stdout.log
: > exit_code.txt
(
  {env_pairs + ' ' if env_pairs else ''}{command} >> stdout.log 2>&1
  echo $? > exit_code.txt
) &
echo $!
"""
        pid_text = self._ssh_ok(
            f"cd {shlex.quote(self.remote_dir)} && sh -c {shlex.quote(script)}"
        ).strip()
        try:
            self._pid = int(pid_text.splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise RuntimeError(f"could not read the remote pid (got {pid_text!r})") from exc
        self._state = ExecutionState(RUNNING)

    def poll(self) -> ExecutionState:
        if self._state.finished:
            return self._state
        try:
            code_text = self._ssh_ok(
                f"cat {shlex.quote(self.remote_dir + '/exit_code.txt')} 2>/dev/null || true"
            ).strip()
        except (RuntimeError, subprocess.TimeoutExpired):
            # A transient ssh failure is not a job failure; keep reporting the
            # last known state rather than inventing one.
            return self._state

        if code_text:
            try:
                code = int(code_text)
            except ValueError:
                code = -1
            self._state = ExecutionState(DONE if code == 0 else FAILED, code,
                                         "" if code == 0 else "nonzero_exit")
            return self._state

        if not self._remote_alive():
            self._state = ExecutionState(FAILED, None, "process_vanished_without_exit_code")
            return self._state
        return self._state

    def _remote_alive(self) -> bool:
        try:
            result = self._ssh(f"kill -0 {self._pid} 2>/dev/null")
        except (RuntimeError, subprocess.TimeoutExpired):
            return True  # cannot tell; do not declare failure
        return result.returncode == 0

    def tail(self, limit: int | None = None) -> str:
        path = shlex.quote(self.remote_dir + "/stdout.log")
        try:
            if limit is not None:
                text = self._ssh_ok(f"tail -c {int(limit)} {path} 2>/dev/null || true")
                return text
            text = self._ssh_ok(f"tail -c +{self._offset + 1} {path} 2>/dev/null || true")
        except (RuntimeError, subprocess.TimeoutExpired):
            return ""
        self._offset += len(text.encode("utf-8", errors="replace"))
        return text

    def stop(self) -> None:
        if self._pid:
            # Kill the process group so children (python workers) die too.
            self._ssh(f"kill -TERM -{self._pid} 2>/dev/null || kill -TERM {self._pid} 2>/dev/null")
        self._state = ExecutionState(STOPPED, None, "stopped")

    @property
    def pid(self) -> int:
        return self._pid

    def fetch_exit_code(self) -> int | None:
        """Read the remote exit code, if it is written."""
        try:
            text = self._ssh_ok(
                f"cat {shlex.quote(self.remote_dir + '/exit_code.txt')} 2>/dev/null || true"
            ).strip()
        except (RuntimeError, subprocess.TimeoutExpired):
            return None
        try:
            return int(text)
        except ValueError:
            return None

    def cleanup(self) -> None:
        """Leave the remote directory in place: it holds the log and the exit code.

        Deleting it would remove the only evidence of what happened, which is
        the opposite of what this harness is for.
        """
