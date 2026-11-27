"""The job queue.

One GPU, one shared compute box: concurrent heavy runs are not a feature, they
are a way to make two experiments wrong at once. The queue has exactly one
worker by default, and the bound is a setting rather than an architectural
assumption so a project with more capacity can raise it.

The queue is in-memory on purpose. A job is a *request to run a command*; the
durable thing it produces is a record on disk. If the server restarts mid-queue,
the right behaviour is to notice that the job did not happen (no record) rather
than to silently re-run an eight-hour calculation. So: persist nothing, and let
``mi run`` be the resumable path.
"""

from __future__ import annotations

import itertools
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
TERMINAL = (DONE, FAILED, CANCELLED)


@dataclass
class Job:
    id: str
    project: str
    stage: str
    commands: list[str]
    workspace: str = ""
    actor: str = ""
    params: dict = field(default_factory=dict)
    status: str = QUEUED
    submitted_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    exit_code: int | None = None
    log: list[str] = field(default_factory=list)
    error: str = ""
    #: set by `cancel`; the worker polls it so a *running* job can be stopped,
    #: not only a queued one
    cancel_requested: bool = False
    last_heartbeat: float = 0.0
    exit_ref: str = ""        # exec id, so a client can fetch the record

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "project": self.project,
            "stage": self.stage,
            "workspace": self.workspace,
            "actor": self.actor,
            "commands": self.commands,
            "params": self.params,
            "status": self.status,
            "submitted_at": self.submitted_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "log": self.log[-200:],
            "error": self.error,
            "cancel_requested": self.cancel_requested,
            "last_heartbeat": self.last_heartbeat,
            "elapsed": round(self.elapsed, 1),
            "exec": self.exit_ref,
        }

    @property
    def elapsed(self) -> float:
        end = self.finished_at or (time.time() if self.started_at else 0.0)
        return max(0.0, end - self.started_at) if self.started_at else 0.0


class Queue:
    def __init__(self, runner: Callable[[Job], int], *, workers: int = 1,
                 on_event: Callable[[str, dict], None] | None = None):
        self._runner = runner
        self._on_event = on_event or (lambda kind, payload: None)
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._pending: list[str] = []
        self._ids = itertools.count(1)
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._loop, name=f"mi-worker-{i}", daemon=True)
            for i in range(max(1, workers))
        ]
        for thread in self._threads:
            thread.start()

    # -------------------------------------------------- public

    def submit(self, project: str, stage: str, commands: list[str], params: dict | None = None,
               workspace: str = "", actor: str = "") -> Job:
        job = Job(
            id=f"job-{next(self._ids):04d}",
            project=project,
            stage=stage,
            workspace=workspace,
            actor=actor,
            commands=commands,
            params=params or {},
        )
        with self._lock:
            self._jobs[job.id] = job
            self._pending.append(job.id)
        self._on_event("job.submitted", job.as_dict())
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def all(self, limit: int = 100) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        return sorted(jobs, key=lambda j: j.submitted_at, reverse=True)[:limit]

    def cancel(self, job_id: str) -> bool:
        """Cancel a queued job outright, or ask a running one to stop.

        A running job cannot be killed from here — the worker owns the process —
        so it is flagged and the worker does the stopping. Returning True for a
        running job means "the request was accepted", not "it has stopped".
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.status == QUEUED:
                job.status = CANCELLED
                job.finished_at = time.time()
                if job_id in self._pending:
                    self._pending.remove(job_id)
                accepted = True
            elif job.status == RUNNING:
                job.cancel_requested = True
                accepted = True
            else:
                return False
        self._on_event("job.cancelled", {"id": job_id, "running": job.status == RUNNING})
        return accepted

    def heartbeat(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.last_heartbeat = time.time()

    def stop(self) -> None:
        self._stop.set()

    # -------------------------------------------------- worker

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                job_id = self._pending.pop(0) if self._pending else None
                job = self._jobs.get(job_id) if job_id else None
                if job is not None and job.status == QUEUED:
                    job.status = RUNNING
                    job.started_at = time.time()
                else:
                    job = None
            if job is None:
                time.sleep(0.2)
                continue

            job.last_heartbeat = time.time()
            self._on_event("job.started", job.as_dict())
            try:
                code = self._runner(job)
            except Exception as exc:  # a runner bug must not kill the worker
                job.status = FAILED
                job.error = f"{exc}\n{traceback.format_exc()}"
                job.exit_code = -1
            else:
                job.exit_code = code
                # A cancel surfaces as 130 from the worker; call it cancelled.
                job.status = CANCELLED if job.cancel_requested and code != 0 else (
                    DONE if code == 0 else FAILED)
            job.finished_at = time.time()
            self._on_event("job.finished", job.as_dict())
