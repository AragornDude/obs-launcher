"""Bridges core Jobs (worker threads) to Qt signals (GUI thread)."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal

from ..jobs import CANCELLED, DONE, FAILED, PENDING, RUNNING, Job


class JobManager(QObject):
    job_added = Signal(object)          # Job
    job_log = Signal(object, str)       # Job, line
    job_state = Signal(object)          # Job
    job_finished = Signal(object)       # Job (done / failed / cancelled)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs: list[Job] = []
        # instance id -> job currently installing/switching its runtime
        self.instance_jobs: dict[str, Job] = {}

    def start(self, title: str, fn: Callable[[Job], Any], instance_id: Optional[str] = None,
              on_done: Optional[Callable[[Job], None]] = None) -> Job:
        job = Job(title)
        job.on_log(lambda j, line: self.job_log.emit(j, line))

        def state_changed(j: Job):
            self.job_state.emit(j)
            if j.state in (DONE, FAILED, CANCELLED):
                if instance_id and self.instance_jobs.get(instance_id) is j:
                    del self.instance_jobs[instance_id]
                self.job_finished.emit(j)

        job.on_state(state_changed)
        if on_done:
            self.job_finished.connect(lambda j, _job=job: on_done(j) if j is _job else None)
        self.jobs.append(job)
        if instance_id:
            self.instance_jobs[instance_id] = job
        self.job_added.emit(job)
        job.start(fn)
        return job

    def active(self) -> list[Job]:
        return [j for j in self.jobs if j.state in (PENDING, RUNNING)]

    def job_for_instance(self, instance_id: str) -> Optional[Job]:
        return self.instance_jobs.get(instance_id)
