"""Parse the fields used by the RetroAchievements service."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

from ..domain import Achievement
from ..errors import RequestError

type Row = dict[str, Any]


def object_response(value: object, operation: str) -> Row:
    if isinstance(value, dict):
        return value
    raise RequestError(f"{operation} returned an unexpected response.")


def rows(value: object, operation: str) -> tuple[Row, ...]:
    if isinstance(value, list) and all(isinstance(row, dict) for row in value):
        return tuple(value)
    raise RequestError(f"{operation} returned an unexpected list.")


def integer(value: object) -> int | None:
    try:
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            number = int(value)
            if number >= 0 and (not isinstance(value, float) or number == value):
                return number
    except (ValueError, OverflowError):
        pass
    return None


def string(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    return None


def image_url(value: object) -> str | None:
    path = string(value)
    return urljoin("https://i.retroachievements.org/", path) if path else None


def api_time(value: object) -> datetime | None:
    value = string(value)
    if value:
        try:
            stamp = datetime.fromisoformat(value)
            return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def digest_list(values: object, operation: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if not isinstance(values, list):
        raise RequestError(f"{operation} returned an unexpected hash list.")
    return tuple(dict.fromkeys(value.lower() for item in values if (value := string(item))))


def definitions(value: object, game_id: int, *, core_only: bool = False
                ) -> tuple[tuple[Achievement, datetime | None, datetime | None], ...]:
    if value is None or value == []:
        return ()
    entries = object_response(value, "Achievement lookup")
    result = []
    for key, entry in entries.items():
        row = object_response(entry, "Achievement lookup")
        if core_only and row.get("Flags", 3) not in (3, "3"):
            continue
        achievement_id = integer(row.get("ID", key) if core_only else key)
        if not achievement_id:
            raise RequestError("Achievement lookup returned an invalid achievement ID.")
        definition = Achievement(achievement_id, game_id, string(row.get("Title")) or "",
                                 string(row.get("Description")) or "",
                                 integer(row.get("Points")) or 0, string(row.get("BadgeName")))
        result.append((definition, api_time(row.get("DateEarned")), api_time(row.get("DateEarnedHardcore"))))
    return tuple(result)
