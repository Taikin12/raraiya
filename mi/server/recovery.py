"""Runs that outlived the server.

A job started with `start_new_session` keeps going when the daemon restarts. The
daemon, however, forgets it: the queue is in memory, so after a restart the job
is gone from the list, its result is never collected, and submitting the same
stage again would run it twice.

`exec.json` already records `status` and `pid`, so recovery is possible. This
module does it, with one important guard:

**A pid is not an identity.** The number is reused by the OS, so `kill -0`
succeeding proves only that *something* has that number. A recorded run started at
T cannot be a process that began before T; `started_after` checks that, and a pid
that fails the check is treated as gone rather than watched.

Recovery never re-runs anything. It adopts what is alive, marks what is not, and
leaves the records on disk as the authority.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import execution, manifest, registry, runner
from ..plugin import ExecContext, load as load_plugin
from ..record import write_record


@dataclass
class Recovered:
    exec_id: str
    stage: str
    action: str        # adopted | finished | gone
    reason: str = ""

    def as_dict(self) -> dict:
        return {"exec": self.exec_id, "stage": self.stage,
                "action": self.action, "reason": self.reason}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def orphans(project: manifest.Project) -> list[execution.ExecutionRecord]:
    """Records that claim to be running."""
    return execution.ExecutionRecord.running(project.root)


def adopt(project: manifest.Project, record: execution.ExecutionRecord) -> Recovered:
    """Decide what happened to one orphan, and record the verdict.

    - process alive and plausibly ours -> ``adopted`` (left alone)
    - exit_code.txt present            -> ``finished`` (updated, result collected)
    - pid gone or recycled             -> ``gone`` (marked failed)
    """
    directory = runner.exec_dir(project, record.exec_id)
    exit_file = directory / "exit_code.txt"

    # The exit code file is the strongest evidence and wins over the pid: it is
    # written by the child just before it goes away.
    if exit_file.is_file():
        try:
            code = int(exit_file.read_text().strip() or "-1")
        except (OSError, ValueError):
            code = -1
        _finish(project, record, code, "exit_code_file")
        return Recovered(record.exec_id, record.stage, "finished",
                         f"exit {code}")

    if record.pid and execution._pid_alive(record.pid):
        if execution.started_after(record.pid, record.started_at or ""):
            return Recovered(record.exec_id, record.stage, "adopted",
                             "pid alive and started after the run")
        # The pid exists but is older than the run: it has been recycled.
        _finish(project, record, None, "pid_reused")
        return Recovered(record.exec_id, record.stage, "gone",
                         "pid was reused by another process")

    _finish(project, record, None, "process_vanished_without_exit_code")
    return Recovered(record.exec_id, record.stage, "gone",
                     "process_vanished_without_exit_code")


def _finish(project: manifest.Project, record: execution.ExecutionRecord,
            code: int | None, reason: str) -> None:
    record.status = execution.DONE if code == 0 else execution.FAILED
    record.exit_code = code
    record.reason = "" if code == 0 else reason
    record.finished_at = _now()
    record.write(runner.exec_dir(project, record.exec_id))


def collect_if_finished(project: manifest.Project, record: execution.ExecutionRecord) -> int:
    """Re-run the plugin over a finished orphan's native output.

    Same splitter as a live run, so a recovered job produces exactly the records
    it would have produced had the server stayed up.
    """
    if record.status != execution.DONE:
        return 0
    stage = project.stages.get(record.stage)
    if stage is None:
        return 0
    plugin = load_plugin(stage.plugin or project.plugin)
    ctx = ExecContext(
        project_root=project.root, project=project.name, exec_id=record.exec_id,
        stage=record.stage, params={**stage.params, **(record.params or {})},
        targets=[], env={"host": record.node, "argv": " ".join(record.argv)},
        argv=record.argv, native_paths=[],
    )
    records = plugin.split(ctx)
    if not records:
        return 0
    db = registry.connect(project.root / ".mi" / "index.sqlite")
    written = 0
    try:
        for item in records:
            try:
                plugin.validate(item)
            except Exception:  # noqa: BLE001 - a bad record must not stop the batch
                continue
            target = (project.root / project.result_dir / item.stage / item.exec_id
                      / str(item.record).replace("/", "__"))
            path = write_record(target, item)
            registry.upsert(db, item, path)
            written += 1
        db.commit()
    finally:
        db.close()
    return written


def recover(project: manifest.Project, bus=None) -> list[Recovered]:
    """Reconcile every orphan in one pass. Called at server start."""
    out = []
    for record in orphans(project):
        verdict = adopt(project, record)
        if verdict.action == "finished":
            count = collect_if_finished(project, record)
            verdict.reason += f"; collected {count} records"
        out.append(verdict)
        if bus is not None:
            bus.publish("recovery.reconciled", exec=record.exec_id,
                        stage=record.stage, action=verdict.action,
                        reason=verdict.reason)
    return out


# ---------------------------------------------------------------- watching

POLL_SECONDS = 2.0


class Watch:
    """Follow adopted runs until they finish, then collect them.

    A thread of its own rather than the job queue: these runs are not queue
    entries, they are already in flight. Putting them in the queue would mean
    re-submitting them, which is the double-run this is meant to prevent.
    """

    def __init__(self, project: manifest.Project, bus=None,
                 poll_seconds: float = POLL_SECONDS):
        self.project = project
        self.bus = bus
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mi-recovery", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        watched = {}
        for record in orphans(self.project):
            verdict = adopt(self.project, record)
            if verdict.action == "finished":
                collect_if_finished(self.project, record)
            if self.bus is not None:
                self.bus.publish("recovery.adopted", exec=record.exec_id,
                                 stage=record.stage, action=verdict.action)
            if verdict.action == "adopted":
                watched[record.exec_id] = record

        while watched and not self._stop.is_set():
            time.sleep(self.poll_seconds)
            for exec_id in list(watched):
                record = watched[exec_id]
                verdict = adopt(self.project, record)
                if verdict.action == "adopted":
                    continue
                count = collect_if_finished(self.project, record)
                if self.bus is not None:
                    self.bus.publish("recovery.finished", exec=exec_id,
                                     stage=record.stage, action=verdict.action,
                                     reason=verdict.reason, records=count)
                watched.pop(exec_id, None)
