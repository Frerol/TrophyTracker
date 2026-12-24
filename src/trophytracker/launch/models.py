"""Immutable records and guarded launch failures."""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..errors import LaunchError


@dataclass(frozen=True, slots=True)
class EmulatorCandidate:
    name: str
    executable: Path
    needs_core: bool
    flatpak_id: str | None = None
    installation: str | None = None
    emudeck_launcher: bool = field(default=False, compare=False)
    recommended: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    candidates: tuple[EmulatorCandidate, ...]
    limited: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LocalSession:
    account_id: int
    rom_id: int
    game_id: int | None
    title: str
    started_at: datetime
    pid: int


@dataclass(frozen=True, slots=True)
class LaunchResult:
    session: LocalSession
    recency_saved: bool


class MissingRomError(LaunchError):
    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"The ROM file no longer exists at {path}.")


class MissingEmulatorError(LaunchError):
    def __init__(self, console_id: int, console_name: str | None = None) -> None:
        self.console_id = console_id
        if console_name:
            message = f"No emulator is configured for {console_name} (console {console_id})."
        else:
            message = f"No emulator is configured for console {console_id}."
        super().__init__(message)
