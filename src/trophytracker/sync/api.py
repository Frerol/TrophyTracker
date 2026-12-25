"""Authenticated transport with a shared request-start budget."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
import logging
from math import ceil
from pathlib import Path
import re
from threading import Lock, local
import time

import requests

from ..diagnostics import redactor
from ..domain import Credentials
from ..errors import AuthenticationError, RateLimitError, RequestError
from ..jobs import Cancellation
from .cooldown import SHORT_WAIT, restore_deadline, retry_delay, save_deadline

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]

_BASE = "https://retroachievements.org/API"
_LOG = logging.getLogger(__name__)


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if re.search(r"[?&]y=", message, re.IGNORECASE):
            # urllib3 can log the full request target at DEBUG level.
            record.msg = "HTTP transport activity for an authenticated request."
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        return True


_TRANSPORT_LOG_FILTER = _TransportLogFilter()


def utc_now() -> datetime:
    return datetime.now(UTC)


class WebApi:
    def __init__(self, session_factory: Callable[[], requests.Session] = requests.Session,
                 *, monotonic: Callable[[], float] = time.monotonic,
                 clock: Callable[[], datetime] = utc_now, cooldown_path: Path | None = None,
                 check_account: Callable[[int], object] | None = None) -> None:
        for logger_name in ("urllib3.connectionpool", "urllib3.util.retry"):
            logging.getLogger(logger_name).addFilter(_TRANSPORT_LOG_FILTER)
        self._factory = session_factory
        self._sessions = local()
        self._monotonic = monotonic
        self._clock = clock
        self._lock = Lock()
        self._next_start = float("-inf")
        self._blocked_until = float("-inf")
        self._cooldown_path = cooldown_path
        self._check_account = check_account
        self._restored = False

    def _restore(self, now: float) -> None:
        if not self._restored:
            self._restored = True
            if self._cooldown_path is not None:
                self._blocked_until = restore_deadline(self._cooldown_path, self._clock(), now)

    def _local_deadline(self, delay: float) -> str:
        deadline = self._clock() + timedelta(seconds=delay)
        if deadline.microsecond:
            deadline = deadline.replace(microsecond=0) + timedelta(seconds=1)
        return deadline.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z").rstrip()

    def _limited(self, delay: float, name: str = "RetroAchievements") -> RateLimitError:
        local_time = self._local_deadline(delay)
        return RateLimitError(f"{name} is rate limited. Try again at {local_time}.", ceil(delay))

    def _pace(self, token: Cancellation, account_id: int, *, bulk: bool) -> None:
        while True:
            token.check()
            if self._check_account is not None:
                self._check_account(account_id)
            with self._lock:
                token.check()
                now = self._monotonic()
                self._restore(now)
                blocked = self._blocked_until - now
                if blocked > 0 and (not bulk or blocked > SHORT_WAIT):
                    raise self._limited(blocked)
                delay = max(self._next_start - now, blocked)
                if delay <= 0:
                    self._next_start = now + 0.3
                    return
            if blocked > 0:
                token.wait_with_status(delay, f"Waiting for RetroAchievements until {self._local_deadline(delay)}.")
            else:
                token.wait(delay)

    def artwork_allowed(self) -> bool:
        with self._lock:
            now = self._monotonic()
            self._restore(now)
            return now >= self._blocked_until

    def _defer(self, name: str, hint: str | None, server_date: str | None, fallback: int) -> float:
        with self._lock:
            now = self._monotonic()
            self._restore(now)
            wall = self._clock()
            delay = max(retry_delay(hint, wall, server_date), fallback)
            if now + delay > self._blocked_until:
                self._blocked_until = now + delay
                if self._cooldown_path is not None:
                    save_deadline(self._cooldown_path, wall, now, delay)
            remaining = self._blocked_until - now
        _LOG.warning("%s returned HTTP 429. Requests deferred for %s seconds.", name, ceil(remaining))
        return remaining

    def artwork_rate_limited(self, hint: str | None, server_date: str | None) -> None:
        self._defer("RetroAchievements artwork", hint, server_date, 1)

    def get(self, endpoint: str, credentials: Credentials,
            parameters: Mapping[str, str | int], token: Cancellation,
            *, bulk: bool = False) -> JSONValue:
        redactor.register(credentials.key)
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.php", endpoint):
            raise RequestError("Invalid Web API endpoint.")
        name = redactor.redact(endpoint)
        params = dict(parameters, z=credentials.account.username, y=credentials.key)
        error: RequestError
        backoffs = (1, 2, 4, None) if bulk else (None,)
        for backoff in backoffs:
            token.check()
            response = None
            try:
                if not hasattr(self._sessions, "session"):
                    self._sessions.session = self._factory()
                self._pace(token, credentials.account.id, bulk=bulk)
                response = self._sessions.session.get(
                    f"{_BASE}/{endpoint}", params=params, timeout=10, allow_redirects=False)
            except (requests.RequestException, OSError, ValueError):
                pass
            if response is None:
                error = RequestError(f"{name} failed to connect.")
                break
            status = response.status_code
            if status == 429:
                remaining = self._defer(name, response.headers.get("Retry-After"), response.headers.get("Date"),
                                        backoff or (4 if bulk else 1))
                token.check()
                if backoff is not None and remaining <= SHORT_WAIT:
                    continue
                raise self._limited(remaining, name) from None
            if status == 401:
                error = AuthenticationError(f"{name} rejected the saved credentials.")
                break
            if not 200 <= status < 300:
                error = RequestError(f"{name} failed with HTTP {status}.")
                break
            try:
                payload = response.json()
            except ValueError:
                error = RequestError(f"{name} returned invalid JSON.")
                break
            if isinstance(payload, dict) and payload.get("Error"):
                error = RequestError(f"{name} reported an API error.")
                break
            return payload
        message = redactor.redact(str(error))
        _LOG.warning("%s", message)
        raise type(error)(message) from None
