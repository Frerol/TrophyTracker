"""Emulator discovery facade and guarded ROM launch tracking."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
import time
from typing import Protocol

from .. import child_process
from ..console_names import console_name
from ..domain import Console, EmulatorConfig, PlaySession, RomCopy
from ..errors import LaunchError, NotFoundError, TrackerError
from ..foundation import Foundation
from ..jobs import Cancellation
from ..roms import rom_title
from .arguments import launch_arguments
from .cores import CoreDiscoveryResult, discover_cores as discover_installed_cores
from .discovery import (
    discover as discover_emulators, emudeck_rom_folder, emulator_display_name,
)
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
_SCRIPT_SUFFIXES = frozenset({".sh", ".bat", ".cmd"})
# A wrapper that hands the game over returns almost at once.
_WRAPPER_HANDOVER_SECONDS = 60


class _Process(Protocol):
    pid: int

    def poll(self) -> int | None: ...

    def wait(self) -> int: ...


def _spawn(argv: tuple[str, ...]) -> subprocess.Popen:
    return child_process.spawn_child(list(argv))


@dataclass(slots=True)
class _Active:
    session: LocalSession
    process: _Process
    launched_monotonic: float
    wrapped: bool
    record: PlaySession | None
    finished: Event = field(default_factory=Event)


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


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _may_exit_before_game(config: EmulatorConfig) -> bool:
    """Whether the spawned process is a wrapper that can hand the game over and exit."""
    if config.flatpak_id:
        return True
    executable = Path(config.executable)
    if executable.name.casefold() in {"flatpak", "flatpak.exe"}:
        return True
    return executable.suffix.casefold() in _SCRIPT_SUFFIXES


class Launch:
    def __init__(self, foundation: Foundation, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._foundation = foundation
        self._lock = Lock()
        self._sessions: dict[int, list[_Active]] = {}
        self._processes: list[_Process] = []
        self._clock = clock
        self._monotonic = monotonic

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
            active_list = self._sessions.get(account_id)
            if not active_list:
                return None
            live: list[_Active] = []
            for active in active_list:
                if active.finished.is_set():
                    continue
                try:
                    exited = active.process.poll() is not None
                except Exception:
                    exited = False
                if not exited:
                    live.append(active)
            if live:
                self._sessions[account_id] = live
                return live[-1].session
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

    def _watch(self, active: _Active) -> None:
        try:
            active.process.wait()
        except Exception:
            _log.warning("Could not observe the end of ROM %d", active.session.rom_id)
            observed = False
        else:
            observed = True
        ended = self._monotonic()
        active.finished.set()
        with self._lock:
            remaining = [
                item for item in self._sessions.get(active.session.account_id, [])
                if item is not active
            ]
            if remaining:
                self._sessions[active.session.account_id] = remaining
            else:
                self._sessions.pop(active.session.account_id, None)
        duration = max(0, int(ended - active.launched_monotonic))
        if active.record is None or not observed or (
                active.wrapped and duration < _WRAPPER_HANDOVER_SECONDS):
            return
        try:
            self._foundation.sessions.finish(active.record, duration)
        except Exception:
            _log.warning("Could not finish play session for ROM %d", active.session.rom_id)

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
        started_at = _utc(self._clock())
        launched_monotonic = self._monotonic()
        session = LocalSession(
            account_id, copy.id, copy.game_id, title, started_at,
            int(getattr(process, "pid", 0)),
        )
        record = None
        try:
            emulator = emulator_display_name(config.executable, config.flatpak_id)
        except Exception:
            emulator = str(config.executable)
        try:
            record = self._foundation.sessions.start(
                account_id, copy.game_id, copy.id, title, copy.console_id,
                emulator, started_at,
            )
        except Exception:
            _log.warning("Could not save play session for ROM %d", copy.id)
        recency_saved = True
        try:
            self._foundation.roms.record_launch(account_id, copy.id, started_at)
        except Exception:
            recency_saved = False
            _log.warning("Could not save launch recency for ROM %d", copy.id)
        active = _Active(
            session, process, launched_monotonic, _may_exit_before_game(config), record,
        )
        with self._lock:
            self._processes.append(process)
            self._sessions.setdefault(account_id, []).append(active)
        watcher = Thread(
            target=self._watch, args=(active,),
            name=f"trophytracker-launch-{session.pid}", daemon=True,
        )
        try:
            watcher.start()
        except RuntimeError:
            _log.warning("Could not observe the end of ROM %d", copy.id)
            active.finished.set()
            with self._lock:
                remaining = [
                    item for item in self._sessions.get(account_id, []) if item is not active
                ]
                if remaining:
                    self._sessions[account_id] = remaining
                else:
                    self._sessions.pop(account_id, None)
        return LaunchResult(session, recency_saved)
