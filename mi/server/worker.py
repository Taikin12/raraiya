"""Adapter between the queue and ``mi.runner``.

The queue should not know how a stage runs (ssh? docker? local?) and the runner
should not know it is inside a server. This module is the seam.

**Why the polling loop exists.** The first version ran the stage to completion
and published the last 40 lines afterwards. That is fine for a script and wrong
for a console: the job pane was empty for thirteen minutes and then showed a
wall of text. Since `Execution` can be polled, the worker now publishes while the
run is in progress — log deltas, a heartbeat, and an honest `job.finished`.

The loop also owns cancellation: a request to stop a running job is honoured here
because this is the only place that holds the `Execution`.
"""

from __future__ import annotations

import threading
import time

from .. import manifest, policy, runner, watchdog
from .. import registry
from ..plugin import ExecContext, load as load_plugin
from ..record import write_record
from .events import Bus
from .queue import Job

#: how often to look at a running execution. A second is enough for a console
#: and cheap enough that a stage can run for hours.
POLL_SECONDS = 1.0
#: heartbeat cadence, so a stalled job is visible even with no new log output
HEARTBEAT_SECONDS = 5.0
#: how much new log to publish per tick, so a chatty stage cannot flood the bus
MAX_LOG_CHARS = 16_000


class Runner:
    """Runs a job's stage. The project comes from the server, which knows which
    workspace is active; the runner does not need to guess."""

    def __init__(self, app, bus: Bus, *, collect: bool = True,
                 poll_seconds: float = POLL_SECONDS, watch: bool = True):
        self.app = app
        self.bus = bus
        self.collect = collect
        self.poll_seconds = poll_seconds
        self.watch = watch
        self.budget = policy.DiagnosticBudget()
        self._lock = threading.Lock()

    def project(self, name: str, root_id: str = "") -> manifest.Project:
        return self.app.project(name, root_id)

    # -------------------------------------------------- main

    def __call__(self, job: Job) -> int:
        project = self.project(job.project, getattr(job, "workspace", ""))
        stage = project.stage(job.stage)
        params = dict(job.params)

        # One heavy run at a time: the queue may have several workers, but a
        # single machine still has one GPU and one set of CPU cores.
        with self._lock:
            started = runner.start(project, stage, params, actor=job.actor)
            if hasattr(started, "ok") and not isinstance(started, tuple):
                # `start` returns an ExecResult when the launch itself failed.
                job.error = started.reason
                job.exit_ref = started.exec_id
                self.bus.publish("job.log", id=job.id, exec=started.exec_id,
                                 exit_code=started.exit_code, log=[], error=started.reason)
                return started.exit_code if started.exit_code is not None else -1

            execution, record = started
            job.exit_ref = record.exec_id
            self.bus.publish("job.started", id=job.id, exec=record.exec_id,
                             pid=getattr(execution, "pid", 0), node=record.node)
            state = self._drive(job, execution, record, project)

        if state is None:  # cancelled before it finished
            return 130

        if self.watch:
            self._inspect(job, project, stage.name, state, record)

        if state.state != runner.DONE:
            self.bus.publish("job.log", id=job.id, exec=record.exec_id,
                             exit_code=state.exit_code, log=[], reason=state.reason)
            if state.reason == "process_vanished_without_exit_code":
                job.error = state.reason
            return state.exit_code if state.exit_code is not None else -1

        self._flush_log(job, execution)
        self.bus.publish("job.log", id=job.id, exec=record.exec_id, exit_code=0,
                         log=self._trim(job.log), done=True)

        # Re-run the plugin over the native output and record it.
        result = runner.ExecResult(
            record.exec_id, record.stage, record.target, record.argv, 0,
            project.root / record.log, project.root / "execs" / record.exec_id,
            skipped=False, status=record.status,
        )
        if self.collect:
            self._collect(project, stage.name, result)
        return 0

    # -------------------------------------------------- watching

    def _inspect(self, job: Job, project, stage: str, state, record) -> None:
        """Rule-based check on the finished run; the agent is called only if it fires."""
        plugin = load_plugin(project.plugin)
        heartbeat_age = (time.time() - job.last_heartbeat) if job.last_heartbeat else 0.0
        anomaly = watchdog.from_state(
            state=state.state,
            exit_code=state.exit_code,
            reason=state.reason,
            log_tail=self._trim(job.log),
            heartbeat_age=heartbeat_age,
        )
        if anomaly is None:
            return

        payload = anomaly.as_dict()
        # `kind` is the event kind in publish(); the anomaly's own kind must be
        # namespaced or it collides and raises TypeError.
        self.bus.publish("job.anomaly", id=job.id, exec=record.exec_id,
                         anomaly=payload["kind"], detail=payload["detail"],
                         values=payload["values"], log_tail=payload["log_tail"])
        diagnosis = watchdog.diagnose(
            self.app.agent, anomaly, stage=stage, project=project.name,
            budget=self.budget, job_id=job.id,
        )
        if diagnosis.skipped:
            self.bus.publish("job.diagnosis", id=job.id, skipped=diagnosis.skipped,
                             budget=diagnosis.budget)
        else:
            self.bus.publish("job.diagnosis", id=job.id, reply=diagnosis.reply,
                             budget=diagnosis.budget)

    # -------------------------------------------------- the loop

    def _drive(self, job: Job, execution, record, project):
        """Poll until finished or cancelled. Returns the final state, or None."""
        last_beat = 0.0
        while True:
            if job.cancel_requested:
                execution.stop()
                job.error = "cancelled"
                self.bus.publish("job.cancelled", id=job.id, exec=record.exec_id)
                return None

            self._flush_log(job, execution)

            now = time.time()
            if now - last_beat >= HEARTBEAT_SECONDS:
                self.app.queue.heartbeat(job.id)
                self.bus.publish("job.heartbeat", id=job.id, exec=record.exec_id,
                                 node=record.node, elapsed=round(now - job.started_at, 1))
                last_beat = now

            state = execution.poll()
            if state.finished:
                # One last read so the tail of the log is not lost.
                self._flush_log(job, execution)
                return state

            time.sleep(self.poll_seconds)

    def _flush_log(self, job: Job, execution) -> None:
        try:
            text = execution.tail()
        except Exception:  # noqa: BLE001 - a log read must never kill a run
            return
        if not text:
            return
        for line in text.splitlines():
            job.log.append(line)
        # Keep the in-memory log bounded; the file on disk is the real record.
        if len(job.log) > 2000:
            job.log = job.log[-2000:]
        self.bus.publish("job.log", id=job.id, exec=job.exit_ref, log=self._trim(job.log))

    def _trim(self, lines: list[str]) -> list[str]:
        """Only send the tail, so a long log does not grow the event payload."""
        out, size = [], 0
        for line in reversed(lines):
            size += len(line) + 1
            if size > MAX_LOG_CHARS:
                break
            out.append(line)
        return list(reversed(out))

    # -------------------------------------------------- collect

    def _collect(self, project: manifest.Project, stage_name: str, result) -> None:
        stage = project.stage(stage_name)
        plugin = load_plugin(stage.plugin or project.plugin)
        ctx = ExecContext(
            project_root=project.root,
            project=project.name,
            exec_id=result.exec_id,
            stage=stage_name,
            params={**stage.params, **{}},
            targets=[],
            env={"host": result.target, "argv": " ".join(result.argv)},
            argv=result.argv,
            native_paths=[],
        )
        records = plugin.split(ctx)
        if not records:
            return
        db = registry.connect(project.root / ".mi" / "index.sqlite")
        written = 0
        try:
            for record in records:
                try:
                    plugin.validate(record)
                except Exception as exc:  # noqa: BLE001 - a bad record must not stop the batch
                    self.bus.publish("record.rejected", record=record.record, reason=str(exc))
                    continue
                target = (
                    project.root / project.result_dir / record.stage / record.exec_id
                    / str(record.record).replace("/", "__")
                )
                path = write_record(target, record)
                registry.upsert(db, record, path)
                written += 1
            db.commit()
        finally:
            db.close()
        self.bus.publish("records.collected", stage=stage_name, count=written)
