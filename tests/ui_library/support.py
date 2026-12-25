"""Shared test doubles and temporary fixtures for the Library GUI package."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from trophytracker.domain import (
    Completion, Console, EmulatorConfig, Fingerprint, Game, LibraryEntry,
    RomCopy,
)
from trophytracker.errors import Cancelled
from trophytracker.foundation import open_foundation
from trophytracker.library import ScanResult
from trophytracker.paths import AppPaths
from trophytracker.sync import SyncSummary
from trophytracker.ui_library import create_library
from trophytracker.ui_shell import Page, Services
from trophytracker.ui_shell.window import MainWindow, WindowState


def pump(milliseconds: int) -> None:
    """Run the Qt event loop while releasing the GIL for worker threads."""
    app = QApplication.instance()
    deadline = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.001)


class FakeVault:
    def __init__(self) -> None:
        self.keys: dict[tuple[str, str], str] = {}

    def get(self, service: str, username: str) -> str | None:
        return self.keys.get((service, username))

    def set(self, service: str, username: str, key: str) -> None:
        self.keys[service, username] = key

    def delete(self, service: str, username: str) -> None:
        self.keys.pop((service, username), None)


class FakeArtwork:
    def __init__(self) -> None:
        self.loads: list = []
        self.invalidated: list[int] = []
        self.choose_calls: list[tuple[int, int, Path]] = []
        self.load_hook = None
        self.choose_hook = None

    def load(self, request, token):
        token.check()
        self.loads.append(request)
        if self.load_hook is not None:
            return self.load_hook(request, token)
        return None

    def invalidate(self, rom_ids) -> None:
        self.invalidated.extend(int(rom_id) for rom_id in rom_ids)

    def choose_cover(self, account_id: int, rom_id: int, source: Path, token) -> None:
        token.check()
        self.choose_calls.append((account_id, rom_id, Path(source)))
        if self.choose_hook is not None:
            self.choose_hook(account_id, rom_id, Path(source), token)


class FakeLibrary:
    def __init__(self) -> None:
        self.scan_calls: list[int | None] = []
        self.selected_scan_calls: list[tuple[int, ...]] = []
        self.scan_file_calls: list[tuple[Path, int]] = []
        self.verify_calls = 0
        self.automatic_calls: list[tuple[int, ...]] = []
        self.scan_hook = None
        self.scan_file_hook = None
        self.verify_hook = None
        self.automatic_hook = None

    @staticmethod
    def _empty() -> ScanResult:
        return ScanResult(0, 0, 0, 0, 0, 0)

    def scan(self, ctx, *, folder_id=None, folder_ids: tuple[int, ...] = ()) -> ScanResult:
        if folder_ids:
            self.selected_scan_calls.append(folder_ids)
        else:
            self.scan_calls.append(folder_id)
        ctx.token.check()
        if self.scan_hook is not None:
            return self.scan_hook(ctx, folder_id)
        return self._empty()

    def scan_file(self, ctx, path: Path, console_id: int) -> ScanResult:
        self.scan_file_calls.append((Path(path), console_id))
        ctx.token.check()
        if self.scan_file_hook is not None:
            return self.scan_file_hook(ctx, Path(path), console_id)
        return self._empty()

    def verify(self, ctx) -> ScanResult:
        self.verify_calls += 1
        ctx.token.check()
        if self.verify_hook is not None:
            return self.verify_hook(ctx)
        return self._empty()

    def automatic_match(self, ctx, rom_ids: tuple[int, ...]) -> ScanResult:
        self.automatic_calls.append(tuple(rom_ids))
        ctx.token.check()
        if self.automatic_hook is not None:
            return self.automatic_hook(ctx, tuple(rom_ids))
        return self._empty()

    def rematch_unmatched(self, account_id: int, token) -> int:
        token.check()
        return 0

    def purge_stale(self, account_id: int, token) -> int:
        token.check()
        return 0


class FakeSync:
    def __init__(self) -> None:
        self.hash_calls: list[bool] = []
        self.hash_hook = None
        self.catalog_hook = None

    def fetch_catalog(self, ctx, console_ids, *, if_stale=False) -> SyncSummary:
        ctx.token.check()
        if self.catalog_hook is not None:
            return self.catalog_hook(ctx, console_ids, if_stale)
        return SyncSummary()

    def console_hashes(self, ctx, *, automatic: bool = False) -> SyncSummary:
        self.hash_calls.append(automatic)
        ctx.token.check()
        if self.hash_hook is not None:
            return self.hash_hook(ctx, automatic)
        return SyncSummary()


class FakeLaunch:
    def __init__(self) -> None:
        self.play_game_calls: list[tuple[int, int]] = []
        self.play_copy_calls: list[tuple[int, int]] = []
        self.play_hook = None

    def play_game(self, account_id: int, game_id: int):
        self.play_game_calls.append((account_id, game_id))
        if self.play_hook is not None:
            return self.play_hook("game", account_id, game_id)
        return SimpleNamespace(session=SimpleNamespace(), recency_saved=True)

    def play_copy(self, account_id: int, rom_id: int):
        self.play_copy_calls.append((account_id, rom_id))
        if self.play_hook is not None:
            return self.play_hook("copy", account_id, rom_id)
        return SimpleNamespace(session=SimpleNamespace(), recency_saved=True)


class DummyPage(Page):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.selected_console: int | None = None
        self.reset_count = 0

    def configure_emulator(self, console_id: int) -> None:
        self.selected_console = console_id

    def reset_root(self) -> None:
        self.reset_count += 1


class LibraryGuiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        # Fail cleanly if an unexpected callback would open a modal event loop.
        unexpected = []
        for widget, method, response in (
            (QMessageBox, "warning", QMessageBox.StandardButton.Ok),
            (QMessageBox, "information", QMessageBox.StandardButton.Ok),
            (QMessageBox, "question", QMessageBox.StandardButton.Cancel),
            (QInputDialog, "getItem", ("", False)),
            (QFileDialog, "getOpenFileName", ("", "")),
            (QFileDialog, "getExistingDirectory", ""),
        ):
            def reject(*args, method=method, response=response, **kwargs):
                unexpected.append((method, args[1:3]))
                return response

            self.enterContext(patch.object(widget, method, side_effect=reject))
        self.addCleanup(lambda: self.assertEqual(unexpected, [], "Unexpected modal dialog"))
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.foundation = open_foundation(AppPaths(self.root / "data"), vault=FakeVault())
        self.accounts = self.foundation.accounts
        self.alice = self.accounts.save("Alice", "fake-alice")
        self.bob = self.accounts.save("Bob", "fake-bob")
        self.accounts.activate(self.alice.id)
        self.artwork = FakeArtwork()
        self.library = FakeLibrary()
        self.sync = FakeSync()
        self.launch = FakeLaunch()
        self.services = Services(self.foundation, self.library, self.sync,
                                 self.artwork, self.launch, None)
        self.window = self._make_window()
        self.page = self.window._pages["library"]
        self.settings_page = self.window._pages["settings"]
        self.addCleanup(self._close_window)

    def _make_window(self) -> MainWindow:
        def factory(services, shell):
            return {
                "home": DummyPage("home"),
                "library": create_library(services, shell),
                "lists": DummyPage("lists"),
                "settings": DummyPage("settings"),
            }

        window = MainWindow(self.services, self.accounts.all(), WindowState(),
                            "", QIcon(), factory)
        window.apply_window_state()
        return window

    def _close_window(self) -> None:
        if self.window is None:
            return
        try:
            self.window.close()
            deadline = time.monotonic() + 1.5
            while (not getattr(self.window, "_allow_close", False)
                   and time.monotonic() < deadline):
                pump(1)
            while self.window.isVisible() and time.monotonic() < deadline:
                pump(1)
        except RuntimeError:
            pass

    def poll(self, condition, message: str = "Condition did not settle") -> None:
        deadline = time.monotonic() + 2.5
        while not condition() and time.monotonic() < deadline:
            pump(1)
        self.assertTrue(condition(), message)

    def show_library(self) -> None:
        self.window.show()
        self.load_library()
        pump(10)

    def load_library(self) -> None:
        self.load_library_for(self.alice.id)

    def load_library_for(self, account_id: int) -> None:
        self.window.navigate("library")
        self.poll(lambda: self.page._has_data
                  and self.page._loaded_account_id == account_id,
                  "Library did not load")

    def add_console(self, console_id: int, name: str) -> None:
        self.foundation.catalog.save_consoles((Console(console_id, name),))

    def add_game(self, game_id: int, console_id: int, title: str,
                 icon: str | None = None) -> Game:
        game = Game(game_id, console_id, title, icon)
        self.foundation.catalog.save_games((game,))
        return game

    def add_copy(self, filename: str, console_id: int, *, digest: str | None = None,
                 game_id: int | None = None, account_id: int | None = None,
                 manual: bool = False, content: bytes = b"rom data") -> RomCopy:
        account_id = account_id if account_id is not None else self.alice.id
        path = self.root / "roms" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(content)
        info = path.stat()
        copy = self.foundation.roms.save_scan(
            account_id, path, console_id, digest,
            Fingerprint(info.st_size, info.st_mtime_ns), datetime.now(UTC), game_id,
        )
        if manual and game_id is not None:
            copy = self.foundation.roms.set_match(account_id, copy.id, game_id, manual=True)
        return copy

    def add_completion(self, game_id: int, unlocked: int | None, total: int | None,
                       *, percentage: float | None = None, award: str | None = None,
                       account_id: int | None = None) -> None:
        account_id = account_id if account_id is not None else self.alice.id
        if percentage is None:
            completion = Completion.from_counts(game_id, unlocked, total, award)
        else:
            completion = Completion(game_id, percentage, award, unlocked, total)
        self.foundation.progress.save_completions(account_id, (completion,))

    def configure_emulator(self, console_id: int) -> EmulatorConfig:
        config = EmulatorConfig(console_id, self.root / "emulator")
        self.foundation.emulators.save(config)
        return config

    def make_entry(self, title: str, *, game: Game | None = None,
                   copy: RomCopy | None = None, completion: Completion | None = None,
                   console_id: int = 5) -> LibraryEntry:
        if copy is None:
            copy = RomCopy(1, 1, self.root / f"{title}.gba", console_id, digest="abc")
        return LibraryEntry(title, console_id, (copy,), game, completion)
