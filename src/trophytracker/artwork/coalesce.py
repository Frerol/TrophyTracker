"""Single-flight execution for concurrent identical artwork requests."""
from __future__ import annotations

from collections.abc import Callable
from threading import Event, Lock
from typing import Generic, TypeVar

from ..errors import Cancelled
from ..jobs import Cancellation

T = TypeVar("T")


class _Flight(Generic[T]):
    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = Event()
        self.result: T | None = None
        self.error: BaseException | None = None


class Coalescer:
    """Run one computation per key while letting waiters cancel locally."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._flights: dict[object, _Flight[object]] = {}

    def run(self, key: object, token: Cancellation,
            compute: Callable[[], T]) -> T:
        while True:
            token.check()
            with self._lock:
                flight = self._flights.get(key)
                if flight is None:
                    flight = _Flight()
                    self._flights[key] = flight
                    leader = True
                else:
                    leader = False
            if leader:
                result: T | None = None
                error: BaseException | None = None
                try:
                    result = compute()
                except BaseException as exc:
                    error = exc
                with self._lock:
                    flight.result = result
                    flight.error = error
                    flight.event.set()
                    if self._flights.get(key) is flight:
                        self._flights.pop(key, None)
                if error is not None:
                    raise error
                return result  # type: ignore[return-value]
            while not flight.event.wait(0.05):
                token.check()
            token.check()
            if flight.error is not None:
                if isinstance(flight.error, Cancelled):
                    continue
                raise flight.error
            return flight.result  # type: ignore[return-value]
