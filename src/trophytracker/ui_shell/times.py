"""Short relative dates for the interface, with exact UTC times."""
from datetime import UTC, datetime


def as_utc(date: datetime) -> datetime:
    return date.replace(tzinfo=UTC) if date.utcoffset() is None else date.astimezone(UTC)


def relative_time(moment: datetime, now: datetime) -> str:
    """Describe a past moment briefly; callers keep the exact time available."""
    seconds = max(0, (as_utc(now) - as_utc(moment)).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    if days < 7:
        return "yesterday" if days == 1 else f"{days} days ago"
    return as_utc(moment).strftime("%Y-%m-%d")


def exact_time(moment: datetime) -> str:
    return as_utc(moment).strftime("%Y-%m-%d %H:%M UTC")
