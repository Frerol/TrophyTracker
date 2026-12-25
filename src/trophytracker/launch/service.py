"""Emulator discovery facade and guarded ROM launch tracking."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock
from typing import Protocol

from .. import child_process
from ..console_names import console_name
from ..domain import Console, EmulatorConfig, RomCopy
from ..errors import LaunchError, NotFoundError, TrackerError
from ..foundation import Foundation
from ..jobs import Cancellation
from ..roms import rom_title
from .arguments import launch_arguments
from .cores import CoreDiscoveryResult, discover_cores as discover_installed_cores
from .discovery import discover as discover_emulators, emudeck_rom_folder
from .models import (
    DiscoveryResult,
    EmulatorCandidate,
    LaunchResult,
    LocalSession,
    MissingEmulatorError,
    MissingRomError,
)

_log = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1)


class _Process(Protocol):
    pid: int

    def poll(self) -> int | None: ...


def _spawn(argv: tuple[str, ...]) -> subprocess.Popen:
    return child_process.spawn_child(list(argv))


@dataclass(frozen=True, slots=True)
class _Active:
    session: LocalSession
    process: _Process


def _timestamp(value: datetime | None) -> float | None:
    if value is None:
        return None
    naive = value.replace(tzinfo=None)
    seconds = (naive - _EPOCH).total_seconds()
    offset = value.utcoffset()
    if offset is not None:
        seconds -= offset.total_seconds()
    return seconds


def _copy_rank(copy: RomCopy) -> tuple[bool, float, str, int]:
    moment = _timestamp(copy.last_launch)
    return (
        moment is None,
        -(moment if moment is not None else 0.0),
        str(copy.path).casefold(),
        copy.id,
    )


def _exists(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


class Launch:
    def __init__(self, foundation: Foundation) -> None:
        self._foundation = foundation
        self._lock = Lock()
        self._sessions: dict[int, _Active] = {}
        self._processes: list[_Process] = []

    def discover(
        self,
        console_id: int,
        token: Cancellation,
        *,
        root: Path | None = None,
        publish: Callable[[EmulatorCandidate], None] | None = None,
    ) -> DiscoveryResult:
        return discover_emulators(
            console_id, token, root=root, publish=publish,
            environment=os.environ, home=Path.home(), platform=sys.platform,
        )

    def discover_cores(
        self,
        console_id: int,
        executable: Path,
        token: Cancellation,
        *,
        flatpak_id: str | None = None,
    ) -> CoreDiscoveryResult:
        """Read installed RetroArch cores for a console on a worker thread."""
        return discover_installed_cores(
            console_id, executable, token, flatpak_id=flatpak_id,
            home=Path.home(), platform=sys.platform, environment=os.environ,
        )

    def home_directory(self) -> Path:
        return Path.home()

    def suggested_rom_folder(self, console_id: int, executable: Path) -> Path | None:
        return emudeck_rom_folder(console_id, executable, home=self.home_directory(),
                                  platform=sys.platform)

    def configurable_consoles(self) -> tuple[Console, ...]:
        return self._foundation.catalog.configurable_consoles()

    def play_copy(self, account_id: int, rom_id: int) -> LaunchResult:
        try:
            copy = self._foundation.roms.copy(account_id, rom_id)
        except NotFoundError:
            raise LaunchError(
                "No indexed copy of this ROM is available for the selected account."
            ) from None
        return self._launch(account_id, copy)

    def play_game(self, account_id: int, game_id: int) -> LaunchResult:
        copy, _ = self.game_copy(account_id, game_id)
        if copy is None:
            raise LaunchError(
                "No indexed copy of this game is available for the selected account."
            )
        return self._launch(account_id, copy)

    def game_copy(self, account_id: int, game_id: int) -> tuple[RomCopy | None, bool]:
        """Return the preferred copy and whether its file is currently available."""
        copies = self._foundation.roms.copies(account_id, game_id=game_id)
        existing = [copy for copy in copies if _exists(copy.path)]
        return min(existing or copies, key=_copy_rank, default=None), bool(existing)

    def session(self, account_id: int) -> LocalSession | None:
        with self._lock:
            active = self._sessions.get(account_id)
            if active is None:
                return None
            if active.process.poll() is None:
                return active.session
            del self._sessions[account_id]
            return None

    def _console_name(self, console_id: int) -> str:
        try:
            return self._foundation.catalog.console_name(console_id)
        except TrackerError:
            return console_name(console_id)

    def _title(self, copy: RomCopy) -> str:
        if copy.game_id is not None:
            try:
                game = self._foundation.catalog.game(copy.game_id)
            except TrackerError:
                game = None
            if game is not None:
                return game.title
        return rom_title(copy.path)

    def _launch(self, account_id: int, copy: RomCopy) -> LaunchResult:
        path = copy.path
        if not _exists(path):
            raise MissingRomError(path)
        config: EmulatorConfig | None = self._foundation.emulators.get(copy.console_id)
        if config is None:
            raise MissingEmulatorError(copy.console_id, self._console_name(copy.console_id))
        argv = launch_arguments(config, path)
        title = self._title(copy)
        try:
            process = _spawn(argv)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise LaunchError(f"Could not start the emulator: {error}") from None
        started_at = datetime.now(UTC)
        session = LocalSession(
            account_id, copy.id, copy.game_id, title, started_at,
            int(getattr(process, "pid", 0)),
        )
        recency_saved = True
        try:
            self._foundation.roms.record_launch(account_id, copy.id, started_at)
        except Exception:
            recency_saved = False
            _log.warning("Could not save launch recency for ROM %d", copy.id)
        with self._lock:
            self._processes.append(process)
            self._sessions[account_id] = _Active(session, process)
        return LaunchResult(session, recency_saved)
