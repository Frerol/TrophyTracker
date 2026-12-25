"""Persist the Web API cooldown independently of accounts and database restores."""
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import logging
from pathlib import Path
import re

_LOG = logging.getLogger(__name__)
_MAX_HINT = 100 * 366 * 86400
SHORT_WAIT = 60


def retry_delay(value: str | None, now: datetime, server_date: str | None) -> float:
    if not value or len(value) > 128:
        return 0
    value = value.strip()
    try:
        if re.fullmatch(r"[0-9]+", value):
            seconds = int(value)
        else:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            if server_date:
                try:
                    server_now = parsedate_to_datetime(server_date)
                    if server_now.tzinfo is not None:
                        now = server_now
                except (TypeError, ValueError, OverflowError):
                    pass
            seconds = (deadline - now).total_seconds()
        if 0 < seconds <= _MAX_HINT:
            now + timedelta(seconds=seconds)
            return float(seconds)
    except (TypeError, ValueError, OverflowError):
        pass
    return 0


def restore_deadline(path: Path, wall: datetime, monotonic: float) -> float:
    try:
        with path.open(encoding="ascii") as file:
            received, expires, started = map(float, file.read(256).split())
        duration = expires - received
        if not (0 < duration <= _MAX_HINT and 0 <= started < float("inf")):
            raise ValueError
        current_wall = wall.timestamp()
        wall_remaining = min(duration, expires - current_wall)
        if monotonic >= started:
            # The monotonic clock normally continues across application restarts.
            elapsed_remaining = duration - (monotonic - started)
            wall_remaining = (elapsed_remaining if current_wall < received
                              else max(wall_remaining, elapsed_remaining))
        return monotonic + max(0, wall_remaining)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, OverflowError):
        _LOG.warning("Could not read the saved RetroAchievements cooldown.")
    return float("-inf")


def save_deadline(path: Path, wall: datetime, monotonic: float, delay: float) -> None:
    received = wall.timestamp()
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(f"{received!r} {received + delay!r} {monotonic!r}\n", encoding="ascii")
        temporary.replace(path)
    except OSError:
        _LOG.warning("Could not save the RetroAchievements cooldown for the next launch.")
