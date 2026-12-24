"""Public value types and ports for the transfer package."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class LegacySource:
    database: Path
    local_covers: Path


@dataclass(frozen=True, slots=True)
class ImportSummary:
    accounts: int = 0
    needs_key: int = 0
    games: int = 0
    installed_roms: int = 0
    folders: int = 0
    lists: int = 0
    memberships: int = 0
    completions: int = 0
    preferences: int = 0
    emulators: int = 0
    covers: int = 0


class LegacyKeyReader(Protocol):
    def get(self, service: str, username: str) -> str | None: ...
