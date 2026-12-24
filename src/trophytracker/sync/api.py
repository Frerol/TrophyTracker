"""Authenticated transport with a shared request-start budget."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import logging
import re
from threading import Lock, local
import time

import requests

from ..diagnostics import redactor
from ..domain import Credentials
from ..errors import AuthenticationError, RateLimitError, RequestError
from ..jobs import Cancellation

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


def _retry_delay(value: str | None, now: datetime) -> float:
    if not value:
        return 0
    value = value.strip()
    try:
        if re.fullmatch(r"[0-9]+", value):
            return min(120, float(value))
        date = parsedate_to_datetime(value)
        return min(120, max(0, ((date.replace(tzinfo=UTC) if date.tzinfo is None else date)
                                - now).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 0


class WebApi:
    def __init__(self, session_factory: Callable[[], requests.Session] = requests.Session,
                 *, monotonic: Callable[[], float] = time.monotonic,
                 clock: Callable[[], datetime] = utc_now) -> None:
        for logger_name in ("urllib3.connectionpool", "urllib3.util.retry"):
            logging.getLogger(logger_name).addFilter(_TRANSPORT_LOG_FILTER)
        self._factory = session_factory
        self._sessions = local()
        self._monotonic = monotonic
        self._clock = clock
        self._lock = Lock()
        self._next_start = float("-inf")
        self._blocked_until = float("-inf")

    def _pace(self, token: Cancellation, retry_at: float) -> None:
        while True:
            token.check()
            with self._lock:
                now = self._monotonic()
                delay = max(self._next_start, self._blocked_until, retry_at) - now
                if delay <= 0:
                    self._next_start = now + 0.3
                    return
            token.wait(delay)

    def get(self, endpoint: str, credentials: Credentials,
            parameters: Mapping[str, str | int], token: Cancellation,
            *, bulk: bool = False) -> JSONValue:
        redactor.register(credentials.key)
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.php", endpoint):
            raise RequestError("Invalid Web API endpoint.")
        name = redactor.redact(endpoint)
        params = dict(parameters, z=credentials.account.username, y=credentials.key)
        error: RequestError
        retry_at = float("-inf")
        backoffs = (1, 2, 4, None) if bulk else (None,)
        for backoff in backoffs:
            token.check()
            response = None
            try:
                if not hasattr(self._sessions, "session"):
                    self._sessions.session = self._factory()
                self._pace(token, retry_at)
                response = self._sessions.session.get(
                    f"{_BASE}/{endpoint}", params=params, timeout=10, allow_redirects=False)
            except (requests.RequestException, OSError, ValueError):
                pass
            if response is None:
                error = RequestError(f"{name} failed to connect.")
                break
            status = response.status_code
            if status == 429:
                with self._lock:
                    now = self._monotonic()
                    delay = _retry_delay(response.headers.get("Retry-After"), self._clock())
                    self._blocked_until = max(self._blocked_until, now + delay)
                    if backoff is not None:
                        retry_at = now + backoff
                error = RateLimitError(f"{name} was rate limited.")
                if backoff is not None:
                    continue
                break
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
