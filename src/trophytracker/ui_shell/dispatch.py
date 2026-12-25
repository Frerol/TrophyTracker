"""Bounded background execution with publication owned by the GUI thread."""
import logging
from collections.abc import Callable
from itertools import count
from queue import Empty, SimpleQueue
from threading import Thread
from typing import Any, TypeVar

from ..diagnostics import redactor
from ..errors import (
    AuthenticationError, Cancelled, DatabaseDamageError, RateLimitError, RequestError, TrackerError,
)
from ..jobs import Cancellation
from .ports import Display

T = TypeVar("T")


def _consume(inbox: SimpleQueue, results: SimpleQueue) -> None:
    while (task := inbox.get()) is not None:
        number, token, work, essential = task
        try:
            if not essential:
                token.check()
            result = work(token)
        except TrackerError as error:
            error_type = type(error) if type(error) in (
                AuthenticationError, Cancelled, DatabaseDamageError, RateLimitError, RequestError
            ) else TrackerError
            safe = redactor.redact(str(error))
            error = (RateLimitError(safe, error.retry_seconds) if isinstance(error, RateLimitError)
                     else error_type(safe))
            results.put((number, None, error))
        except BaseException:
            logging.getLogger(__name__).error("Unexpected background operation failure")
            results.put((number, None, TrackerError("The operation failed unexpectedly.")))
        else:
            results.put((number, result, None))


class Dispatcher:
    def __init__(self, workers: int = 4) -> None:
        self._inbox: SimpleQueue = SimpleQueue()
        self._results: SimpleQueue = SimpleQueue()
        self._sequence = count()
        self._workers = workers
        self._pending: dict[int, tuple[Cancellation, Display | None, Callable,
                                       Callable, bool]] = {}
        self._closed = False
        for number in range(workers):
            Thread(target=_consume, args=(self._inbox, self._results), daemon=True,
                   name=f"trophytracker-background-{number}").start()

    def submit(self, work: Callable[[Cancellation], T], success: Callable[[T], None],
               failure: Callable[[TrackerError], None], *, display: Display | None = None,
               essential: bool = False) -> Cancellation:
        if self._closed:
            raise Cancelled("The application is shutting down.")
        token = Cancellation()
        number = next(self._sequence)
        self._pending[number] = token, display, success, failure, essential
        self._inbox.put((number, token, work, essential))
        return token

    def drain(self, current: Callable[[Display], bool]) -> None:
        # Bound work per timer tick even when many cheap requests settle together.
        for _ in range(64):
            try:
                number, value, error = self._results.get_nowait()
            except Empty:
                return
            _, display, success, failure, _ = self._pending.pop(number)
            if not self._closed and (display is None or current(display)):
                if error is None:
                    success(value)
                else:
                    failure(error)

    @property
    def idle(self) -> bool:
        return not self._pending

    def cancel_display(self, current: Callable[[Display], bool]) -> None:
        for token, display, _, _, _ in self._pending.values():
            if display is not None and not current(display):
                token.cancel()

    def shutdown(self) -> None:
        self._closed = True
        for number, (token, display, _, _, essential) in self._pending.items():
            if not essential:
                token.cancel()
            self._pending[number] = token, display, _discard, _discard, essential
        for _ in range(self._workers):
            self._inbox.put(None)


def _discard(_: Any) -> None:
    pass
