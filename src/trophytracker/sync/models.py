"""Immutable records exchanged with application controllers."""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ..domain import Achievement


@dataclass(frozen=True, slots=True)
class SyncSummary:
    consoles: int = 0
    games: int = 0
    values: int = 0
    failures: int = 0
    new_events: int = 0
    rematched: int = 0
    remaining_unmatched: int = 0
    notice: str | None = None


@dataclass(frozen=True, slots=True)
class Comment:
    author: str
    text: str
    submitted: datetime | None = None


@dataclass(frozen=True, slots=True)
class Comments:
    """The most recent comments, newest first, and how many exist."""

    items: tuple[Comment, ...]
    total: int
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class ActivityCard:
    username: str
    avatar: str | None = None
    last_seen: datetime | None = None
    presence: str | None = None
    game_id: int | None = None
    game_title: str | None = None
    console_name: str | None = None
    game_icon: str | None = None
    earned: int | None = None
    total: int | None = None
    played_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class ActivityResult:
    cards: tuple[ActivityCard, ...]
    checked_at: datetime
    partial: bool
    failed: bool
    retry_seconds: int
    error: str | None = None
    rate_limited: bool = False


@dataclass(frozen=True, slots=True)
class LiveAchievement:
    definition: Achievement
    earned_at: datetime | None = None
    hardcore: bool = False


@dataclass(frozen=True, slots=True)
class NowPlayingResult:
    source: Literal["inactive", "local", "remote"]
    game_id: int | None
    title: str | None
    presence: str | None
    achievements: tuple[LiveAchievement, ...]
    checked_at: datetime
    retry_seconds: int = 60
    notice: str | None = None
    new_unlocks: tuple[str, ...] = ()
