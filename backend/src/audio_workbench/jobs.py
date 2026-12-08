"""In-process job queue for long-running work (decode, playback proxy, spectrogram).

Design (docs/adr/0007-background-jobs.md):

* Daemon worker threads take jobs from a last-in-first-out queue, so the file the
  user opened most recently is served first.
* A job is ``queued``, ``running``, ``succeeded``, ``failed`` or ``cancelled``. Every
  change happens under one lock and bumps one monotonically increasing ``revision``,
  which lets clients poll cheaply for "what changed since revision N".
* ``submit`` is idempotent: asking again for work that is already queued or running
  returns that job. Asking after it failed or was cancelled starts a new job, which
  is how retry works.
* Cancellation is cooperative (``ctx.check_cancelled()``) plus hooks (``ctx.on_cancel``)
  for work blocked in a system call, such as reading from an FFmpeg pipe.
* ``progress`` is ``None`` until the job reports a real fraction; it never goes
  backwards and reaches 1.0 only on success.

This module does not import the web framework; it is plain threading code and is
tested with ``workers=0`` (jobs run inline through ``run_pending``).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED = "queued", "running", "succeeded", "failed", "cancelled"
TERMINAL = frozenset({SUCCEEDED, FAILED, CANCELLED})
PROGRESS_CAP_WHILE_RUNNING = 0.999
# How many removals `list(since=...)` can report; a poller further behind is told to resync.
REMOVED_KEPT = 1024


class JobCancelled(Exception):
    """Raised inside a job function (by ctx.check_cancelled) to stop cooperatively."""


class JobError(Exception):
    """A failure whose message is safe to show to the user (no paths)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def default_workers() -> int:
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def job_key(file_id: str, kind: str, params: dict[str, Any], engine_version: str = "") -> str:
    return f"{file_id}|{kind}|{engine_version}|" + json.dumps(params, sort_keys=True, separators=(",", ":"))


@dataclass
class Job:
    id: str
    kind: str
    file_id: str
    params: dict[str, Any]
    key: str
    state: str = QUEUED
    progress: float | None = None          # None = indeterminate (never a made-up number)
    message: str = ""
    error: dict[str, str] | None = None
    cancel_requested: bool = False
    created_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    revision: int = 0
    result: Any = field(default=None, repr=False)
    fn: Callable[[JobContext], Any] | None = field(default=None, repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    cancel_hooks: list[Callable[[], None]] = field(default_factory=list, repr=False)

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "file_id": self.file_id, "params": self.params,
            "state": self.state, "progress": self.progress, "message": self.message, "error": self.error,
            "cancel_requested": self.cancel_requested, "created_at": self.created_at,
            "started_at": self.started_at, "finished_at": self.finished_at, "revision": self.revision,
        }


class JobContext:
    def __init__(self, manager: JobManager, job: Job) -> None:
        self._m, self._job = manager, job
        self.job_id, self.file_id, self.params = job.id, job.file_id, job.params

    @property
    def cancelled(self) -> bool:
        return self._job.cancel_event.is_set()

    def check_cancelled(self) -> None:
        if self._job.cancel_event.is_set():
            raise JobCancelled()

    def on_cancel(self, hook: Callable[[], None]) -> None:
        """Register e.g. ``proc.kill`` so that cancel unblocks a blocking read. Runs at once if already cancelled."""
        with self._m._lock:
            if not self._job.cancel_requested:
                self._job.cancel_hooks.append(hook)
                return
        hook()

    def report(self, progress: float | None, message: str | None = None) -> None:
        self._m._report(self._job, progress, message)


class JobManager:
    def __init__(self, *, workers: int | None = None, history: int = 200,
                 clock: Callable[[], float] = time.time, new_id: Callable[[], str] = lambda: uuid.uuid4().hex) -> None:
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._jobs: dict[str, Job] = {}               # insertion ordered
        self._by_key: dict[str, str] = {}             # key -> latest job id
        self._queue: deque[str] = deque()             # LIFO: newest interactive request first
        self._revision = 0
        self._history, self._clock, self._new_id = history, clock, new_id
        self._stopping = False
        self._forgotten: set[str] = set()             # closed files: their jobs leave history when they end
        # (revision, job id) of jobs that left the list, so pollers using ``since`` learn of it.
        self._removed: deque[tuple[int, str]] = deque(maxlen=REMOVED_KEPT)
        self._removed_floor = 0                         # removals at or below this revision are no longer listed
        self._threads: list[threading.Thread] = []
        n = default_workers() if workers is None else workers
        for i in range(n):                              # workers=0 -> inline mode for tests (run_pending)
            t = threading.Thread(target=self._worker, name=f"awb-job-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    # ------------------------------------------------------------------ public
    def submit(self, kind: str, file_id: str, params: dict[str, Any], fn: Callable[[JobContext], Any],
               *, engine_version: str = "") -> tuple[dict[str, Any], bool]:
        """Idempotent. Returns ``(job view, created)``.

        A queued or running job with the same key is reused (and a queued one moves to the front).
        Otherwise a new job is created; callers check whether the product already exists before
        submitting, so a finished job is never a reason to skip the work.
        """
        key = job_key(file_id, kind, params, engine_version)
        with self._lock:
            if self._stopping:
                raise RuntimeError("job manager is shut down")
            old = self._jobs.get(self._by_key.get(key, ""))
            if old is not None and not old.cancel_requested and old.state in (QUEUED, RUNNING):
                if old.state == QUEUED:                 # bump: the user is looking at this one now
                    self._queue.remove(old.id)
                    self._queue.appendleft(old.id)
                    self._changed.notify_all()
                return old.view(), False
            job = Job(id=self._new_id(), kind=kind, file_id=file_id, params=params, key=key, fn=fn,
                      created_at=self._clock())
            self._jobs[job.id] = job
            self._by_key[key] = job.id
            self._queue.appendleft(job.id)
            self._touch(job)
            self._evict()
            return job.view(), True

    def latest(self, kind: str, file_id: str, params: dict[str, Any], *, engine_version: str = "") -> dict[str, Any] | None:
        """The most recent job for this exact piece of work, if it is still in the history."""
        with self._lock:
            job = self._jobs.get(self._by_key.get(job_key(file_id, kind, params, engine_version), ""))
            return job.view() if job else None

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.view() if job else None

    def result(self, job_id: str) -> Any:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.result if job else None

    def list(self, *, file_id: str | None = None, since: int | None = None) -> dict[str, Any]:
        with self._lock:
            jobs = [j.view() for j in self._jobs.values()
                    if (file_id is None or j.file_id == file_id) and (since is None or j.revision > since)]
            if since is None:
                return {"revision": self._revision, "jobs": jobs, "removed": [], "resync": False}
            removed = [jid for rev, jid in self._removed if rev > since]
            return {"revision": self._revision, "jobs": jobs, "removed": removed, "resync": since < self._removed_floor}

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        """Idempotent in every state. queued -> cancelled now; running -> cancel requested; terminal -> unchanged."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            hooks = self._cancel_locked(job)
            view = job.view()
        for hook in hooks:
            _safe(hook)
        return view

    def cancel_file(self, file_id: str) -> list[str]:
        hooks: list[Callable[[], None]] = []
        ids: list[str] = []
        with self._lock:
            for job in list(self._jobs.values()):
                if job.file_id == file_id and job.state not in TERMINAL:
                    hooks += self._cancel_locked(job)
                    ids.append(job.id)
        for hook in hooks:
            _safe(hook)
        return ids

    def forget_file(self, file_id: str) -> None:
        """Drop the jobs of a closed file from history: finished ones now, running ones when they end."""
        with self._lock:
            self._forgotten.add(file_id)
            for jid in [j.id for j in self._jobs.values() if j.file_id == file_id and j.state in TERMINAL]:
                self._drop(jid)

    def wait(self, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
        """Block until the job is terminal. For tests and for shutdown; no sleeps."""
        deadline = time.monotonic() + timeout
        with self._changed:
            while True:
                job = self._jobs.get(job_id)
                if job is None:
                    raise KeyError(job_id)
                if job.state in TERMINAL:
                    return job.view()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"job {job_id} still {job.state}")
                self._changed.wait(left)

    def run_pending(self) -> int:
        """Inline mode (workers=0): run queued jobs in the calling thread. Deterministic."""
        n = 0
        while True:
            job = self._claim(block=False)
            if job is None:
                return n
            self._run(job)
            n += 1

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Cancel everything, wake workers, join with a bound. Returns True if all workers stopped."""
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._stopping = True
            for job in list(self._jobs.values()):
                if job.state not in TERMINAL:
                    hooks += self._cancel_locked(job)
            self._changed.notify_all()
        for hook in hooks:
            _safe(hook)
        deadline = time.monotonic() + timeout
        for t in self._threads:
            t.join(max(0.0, deadline - time.monotonic()))
        return not any(t.is_alive() for t in self._threads)

    # ---------------------------------------------------------------- internal
    def _cancel_locked(self, job: Job) -> list[Callable[[], None]]:
        if job.state in TERMINAL or job.cancel_requested:
            return []
        job.cancel_requested = True
        job.cancel_event.set()
        if job.state == QUEUED:
            self._queue.remove(job.id)
            self._finish_locked(job, CANCELLED)
            return []
        self._touch(job)
        hooks, job.cancel_hooks = job.cancel_hooks, []
        return hooks

    def _claim(self, block: bool) -> Job | None:
        with self._changed:
            while True:
                if self._queue:
                    job = self._jobs[self._queue.popleft()]
                    job.state, job.started_at = RUNNING, self._clock()
                    self._touch(job)
                    return job
                if self._stopping or not block:
                    return None
                self._changed.wait()

    def _worker(self) -> None:
        while True:
            job = self._claim(block=True)
            if job is None:
                return
            self._run(job)

    def _run(self, job: Job) -> None:
        ctx = JobContext(self, job)
        state, error, result = SUCCEEDED, None, None
        try:
            assert job.fn is not None
            result = job.fn(ctx)
        except JobCancelled:
            state = CANCELLED
        except JobError as exc:
            state, error = FAILED, {"code": exc.code, "message": exc.message}
        except BaseException as exc:  # noqa: BLE001 - a worker must never die
            # str(exc) can contain absolute workspace paths (OSError), so it goes to the log only.
            if not job.cancel_requested:
                log.exception("job %s (%s) failed unexpectedly", job.id, job.kind)
            state, error = FAILED, {
                "code": "internal_error",
                "message": f"Unexpected {type(exc).__name__}; details are in the service log.",
            }
        with self._lock:
            if state == FAILED and job.cancel_requested:
                state, error = CANCELLED, None        # e.g. BrokenPipe after proc.kill(): the user asked for it
            job.result = result if state == SUCCEEDED else None
            job.error = error
            self._finish_locked(job, state)

    def _finish_locked(self, job: Job, state: str) -> None:
        job.state, job.finished_at = state, self._clock()
        if state == SUCCEEDED:
            job.progress = 1.0
        job.fn, job.cancel_hooks = None, []
        self._touch(job)
        if job.file_id in self._forgotten:
            self._drop(job.id)
        self._evict()

    def _report(self, job: Job, progress: float | None, message: str | None) -> None:
        with self._lock:
            if job.state != RUNNING:
                return
            if progress is not None:
                p = min(PROGRESS_CAP_WHILE_RUNNING, max(0.0, float(progress)))
                job.progress = p if job.progress is None else max(job.progress, p)   # monotonic
            if message is not None:
                job.message = message
            self._touch(job)

    def _touch(self, job: Job) -> None:
        self._revision += 1
        job.revision = self._revision
        self._changed.notify_all()

    def _drop(self, job_id: str) -> None:
        job = self._jobs.pop(job_id)
        self._revision += 1
        if len(self._removed) == self._removed.maxlen:
            self._removed_floor = self._removed[0][0]
        self._removed.append((self._revision, job_id))
        self._changed.notify_all()
        if self._by_key.get(job.key) == job_id:
            del self._by_key[job.key]

    def _evict(self) -> None:
        terminal = [j.id for j in self._jobs.values() if j.state in TERMINAL]
        for jid in terminal[: max(0, len(terminal) - self._history)]:
            self._drop(jid)


def _safe(hook: Callable[[], None]) -> None:
    try:
        hook()
    except Exception:  # noqa: BLE001
        pass
