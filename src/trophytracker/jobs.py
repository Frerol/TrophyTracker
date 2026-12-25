"""A single worker for coordinated jobs, with cooperative cancellation."""
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import logging
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
from typing import Generic, TypeVar

from .diagnostics import redactor
from .errors import BusyError, Cancelled, RateLimitError, TrackerError

_log = logging.getLogger(__name__)
T = TypeVar("T")


class Cancellation:
    def __init__(self, report_wait: Callable[[str | None], None] | None = None) -> None:
        self._event = Event()
        self._report_wait = report_wait

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self.cancelled:
            raise Cancelled("The job was cancelled.")

    def wait(self, seconds: float) -> None:
        if self._event.wait(seconds):
            self.check()

    def wait_with_status(self, seconds: float, message: str) -> None:
        if self._report_wait is None:
            self.wait(seconds)
            return
        self._report_wait(message)
        try:
            self.wait(seconds)
        finally:
            if not self.cancelled:
                self._report_wait(None)


class JobState(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class JobProgress:
    phase: str
    completed: int = 0
    total: int | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    id: int
    name: str
    account_id: int | None
    state: JobState
    progress: JobProgress | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class JobContext:
    account_id: int | None
    token: Cancellation
    report: Callable[[JobProgress], None]


class JobHandle(Generic[T]):
    def __init__(self, job_id: int, token: Cancellation) -> None:
        self.id = job_id
        self._token = token
        self._done = Event()
        self._result: T | None = None
        self._error: TrackerError | None = None

    def cancel(self) -> None:
        self._token.cancel()

    def done(self) -> bool:
        return self._done.is_set()

    def result(self, timeout: float | None = None) -> T:
        if not self._done.wait(timeout):
            raise TimeoutError("The job is still running.")
        if self._error is not None:
            raise self._error
        from typing import cast

        return cast(T, self._result)


class Jobs:
    def __init__(self) -> None:
        self._lock = Lock()
        self._finished = Event()
        self._finished.set()
        self._closed = False
        self._sequence = 0
        self._active: JobSnapshot | None = None
        self._token: Cancellation | None = None
        self._updates: SimpleQueue[JobSnapshot] = SimpleQueue()
        self._progress: JobSnapshot | None = None

    def active(self) -> JobSnapshot | None:
        with self._lock:
            return self._active

    def updates(self) -> tuple[JobSnapshot, ...]:
        with self._lock:
            updates = []
            while True:
                try:
                    updates.append(self._updates.get_nowait())
                except Empty:
                    break
            if self._progress is not None:
                updates.append(self._progress)
                self._progress = None
            return tuple(updates)

    def start(self, name: str, account_id: int | None, work: Callable[[JobContext], T]) -> JobHandle[T]:
        with self._lock:
            if self._closed:
                raise Cancelled("The application is shutting down.")
            if self._active is not None:
                raise BusyError(self._active.name)
            self._sequence += 1
            job_id = self._sequence
            self._active = JobSnapshot(job_id, name, account_id, JobState.RUNNING)
            self._finished.clear()
            current = JobProgress(name)

            def report(progress: JobProgress) -> None:
                nonlocal current
                current = progress
                with self._lock:
                    self._active = JobSnapshot(job_id, name, account_id, JobState.RUNNING, progress)
                    self._progress = self._active

            def report_wait(message: str | None) -> None:
                progress = (JobProgress(current.phase, current.completed, current.total, message)
                            if message else current)
                with self._lock:
                    self._active = JobSnapshot(job_id, name, account_id, JobState.RUNNING, progress)
                    self._progress = self._active

            token = Cancellation(report_wait)
            handle: JobHandle[T] = JobHandle(job_id, token)
            self._token = token

            def run() -> None:
                state = JobState.FAILED
                try:
                    token.check()
                    handle._result = work(JobContext(account_id, token, report))
                    token.check()
                    state = JobState.SUCCEEDED
                except Cancelled:
                    handle._error = Cancelled("The job was cancelled. Completed work was kept.")
                    state = JobState.CANCELLED
                except RateLimitError as error:
                    handle._error = RateLimitError(redactor.redact(str(error)), error.retry_seconds)
                except TrackerError as error:
                    handle._error = TrackerError(redactor.redact(str(error)))
                except BaseException:
                    _log.error("Unexpected coordinated job failure")
                    handle._error = TrackerError("The job failed unexpectedly.")
                finally:
                    with self._lock:
                        self._updates.put(JobSnapshot(job_id, name, account_id, state,
                                                      self._active.progress if self._active else None,
                                                      str(handle._error) if handle._error else None))
                        self._progress = None
                        self._active = None
                        self._token = None
                        handle._done.set()
                        self._finished.set()

            worker = Thread(target=run, name=f"trophytracker-job-{job_id}", daemon=True)
            try:
                worker.start()
            except RuntimeError:
                self._active = None
                self._token = None
                self._finished.set()
                raise TrackerError("Could not start the background worker.") from None
            self._updates.put(self._active)
            return handle

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            if self._token:
                self._token.cancel()

    def wait_idle(self, timeout: float | None = None) -> bool:
        return self._finished.wait(timeout)
