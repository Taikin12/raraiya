"""Adapter between the queue and ``mi.runner``.

The queue should not know how a stage runs (ssh? docker? local?) and the runner
should not know it is inside a server. This module is the seam: it resolves a
job's project, builds the argv, runs it, and republishes the log lines as
events so the browser can watch without polling files.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .. import manifest, runner
from ..plugin import ExecContext, load as load_plugin
from ..record import write_record
from .. import registry
from .events import Bus
from .queue import Job


class Runner:
    """Runs a job's stage. The project comes from the server, which knows which
    workspace is active; the runner does not need to guess."""

    def __init__(self, app, bus: Bus, *, collect: bool = True):
        self.app = app
        self.bus = bus
        self.collect = collect
        self._lock = threading.Lock()

    def project(self, name: str, root_id: str = "") -> manifest.Project:
        return self.app.project(name, root_id)

    def __call__(self, job: Job) -> int:
        project = self.project(job.project, getattr(job, "workspace", ""))
        stage = project.stage(job.stage)
        params = dict(job.params)

        with self._lock:  # one heavy run at a time, belt and braces
            result = runner.run(project, stage, params, skip_existing=False,
                                actor=job.actor)

        if result.skipped:
            self.bus.publish("job.skipped", id=job.id, exec=result.exec_id)
            return 0

        # stream the tail of the log as the job finishes; a live tail would need
        # a file-follow thread per job, which is not worth it for 13-minute runs
        tail = runner.tail(result.log_path, 40)
        if tail:
            for line in tail.splitlines():
                job.log.append(line)
        self.bus.publish(
            "job.log",
            id=job.id,
            exec=result.exec_id,
            exit_code=result.exit_code,
            log=tail.splitlines(),
        )

        if result.ok and self.collect:
            self._collect(project, stage.name, result)
        return result.exit_code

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
