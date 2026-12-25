"""Immutable records exchanged across application boundaries."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path


class MetadataKind(StrEnum):
    HASHES = "hashes"
    MEDIAN = "median_time"


class Outcome(StrEnum):
    VALUE = "value"
    EMPTY = "empty"
    FAILED = "failed"


class GameType(StrEnum):
    RETAIL = "Retail"
    HACK = "Hack"
    HOMEBREW = "Homebrew"
    DEMO = "Demo"
    PROTOTYPE = "Prototype"


class LibraryStatus(StrEnum):
    ALL = "all"
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    IN_PROGRESS = "in_progress"
    MASTERED = "mastered"


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    username: str
    active: bool = False
    last_sync: datetime | None = None
    key_in_fallback: bool = False


@dataclass(frozen=True, slots=True)
class Credentials:
    account: Account
    key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Console:
    id: int
    name: str
    icon: str | None = None


@dataclass(frozen=True, slots=True)
class Game:
    id: int
    console_id: int
    title: str
    icon: str | None = None
    has_achievements: bool = True
    genre: str | None = None
    median_seconds: int | None = None
    median_samples: int | None = None
    catalog_sync: datetime | None = None
    detail_sync: datetime | None = None
    game_type: GameType = GameType.RETAIL

    @property
    def url(self) -> str:
        return f"https://retroachievements.org/game/{self.id}"


@dataclass(frozen=True, slots=True)
class MetadataFetch:
    game_id: int
    kind: MetadataKind
    outcome: Outcome
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class Achievement:
    id: int
    game_id: int
    title: str
    description: str
    points: int
    badge: str | None = None


@dataclass(frozen=True, slots=True)
class Unlock:
    achievement_id: int
    earned_at: datetime | None
    hardcore: bool
    softcore_at: datetime | None = None
    hardcore_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ModeUnlock:
    unlocked: bool | None = None
    date: datetime | None = None


@dataclass(frozen=True, slots=True)
class DetailAchievement:
    id: int
    title: str | None
    description: str | None
    points: int | None
    badge: str | None
    hardcore: ModeUnlock = ModeUnlock()
    softcore: ModeUnlock = ModeUnlock()
    order: int | None = None

    def mode(self, hardcore: bool) -> ModeUnlock:
        return self.hardcore if hardcore else self.softcore


@dataclass(frozen=True, slots=True)
class GameDetail:
    achievements: tuple[DetailAchievement, ...]
    checked_at: datetime | None = None
    cover: str | None = None
    forum_topic: int | None = None
    completion: Completion | None = None


@dataclass(frozen=True, slots=True)
class Completion:
    game_id: int
    percentage: float
    award: str | None = None
    unlocked: int | None = None
    total: int | None = None
    synced_at: datetime | None = None

    @classmethod
    def from_counts(cls, game_id: int, unlocked: int | None, total: int | None,
                    award: str | None = None, synced_at: datetime | None = None) -> "Completion":
        total = max(0, total) if total is not None else None
        if unlocked is not None:
            unlocked = max(0, unlocked)
            if total is not None:
                unlocked = min(total, unlocked)
        percent = 100 * unlocked / total if total and unlocked is not None else 0.0
        return cls(game_id, percent, award, unlocked, total, synced_at)


STATS_REVISION = 1


@dataclass(frozen=True, slots=True)
class ProfileStats:
    points: int = 0
    hardcore_points: int = 0
    true_points: int = 0
    games_beaten: int = 0
    games_mastered: int = 0
    average: float = 0.0
    synced_at: datetime | None = None
    avatar: str | None = None
    revision: int = STATS_REVISION

    def is_stale(self, now: datetime) -> bool:
        from datetime import timedelta

        if self.synced_at is None or self.revision != STATS_REVISION:
            return True
        if (self.synced_at.utcoffset() is None) != (now.utcoffset() is None):
            return True
        return now - self.synced_at >= timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class Award:
    name: str
    icon: str | None = None
    kind: str | None = None
    console_id: int | None = None
    awarded_at: datetime | None = None
    event: bool = False
    owned: bool = True
    progress: float | None = None


@dataclass(frozen=True, slots=True)
class AchievementOfTheWeek:
    achievement: str | None = None
    game: str | None = None
    console: str | None = None
    starts_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Notification:
    kind: str
    game_id: int | None
    message: str
    created_at: datetime | None
    read: bool = False
    id: int | None = None


@dataclass(frozen=True, slots=True)
class Fingerprint:
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class RomFolder:
    id: int
    account_id: int | None
    path: Path
    console_id: int | None = None


@dataclass(frozen=True, slots=True)
class RomCopy:
    id: int
    account_id: int | None
    path: Path
    console_id: int
    digest: str | None = None
    game_id: int | None = None
    detected_at: datetime | None = None
    last_launch: datetime | None = None
    fingerprint: Fingerprint | None = None
    manual: bool = False


@dataclass(frozen=True, slots=True)
class EmulatorConfig:
    console_id: int
    executable: Path
    arguments: str | None = None
    core: Path | None = None
    flatpak_id: str | None = None
    installation: str | None = None


@dataclass(frozen=True, slots=True)
class PlaySession:
    id: int
    account_id: int
    game_id: int | None
    rom_id: int | None
    title: str
    console_id: int
    emulator: str
    started_at: datetime
    duration_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class GameList:
    id: int
    account_id: int
    name: str
    blocked: bool
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CatalogFilter:
    text: str = ""
    console_id: int | None = None
    game_type: GameType | None = None
    installed_only: bool = False
    list_id: int | None = None
    max_median_seconds: int | None = None
    explorer: bool = False
    console_ids: tuple[int, ...] = ()
    game_types: tuple[GameType, ...] = ()
    list_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogRow:
    game: Game
    completion: Completion | None = None
    installed: bool = False


@dataclass(frozen=True, slots=True)
class LibraryEntry:
    title: str
    console_id: int
    copies: tuple[RomCopy, ...]
    game: Game | None = None
    completion: Completion | None = None
