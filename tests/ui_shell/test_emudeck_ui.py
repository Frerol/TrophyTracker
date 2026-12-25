from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from trophytracker.foundation import open_foundation
from trophytracker.jobs import Cancellation
from trophytracker.launch import (
    CoreDiscoveryResult, DiscoveryResult, EmulatorCandidate,
)
from trophytracker.launch.cores import discover_cores
from trophytracker.paths import AppPaths
from trophytracker.ui_shell import Page, Services, create_settings
from trophytracker.ui_shell.discovery import DiscoveryDialog
from trophytracker.ui_shell.path_text import display_path
from trophytracker.ui_shell.window import MainWindow, WindowState
from tests.support import FakeVault


class FakeLaunch:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.discover_result = DiscoveryResult((), False)

    def home_directory(self) -> Path:
        return self.home

    def discover(self, console_id, token: Cancellation, *, root=None, publish=None):
        return self.discover_result

    def discover_cores(
        self, console_id: int, executable: Path, token: Cancellation, *,
        flatpak_id: str | None = None,
    ) -> CoreDiscoveryResult:
        return discover_cores(
            console_id, executable, token, flatpak_id=flatpak_id,
            home=self.home, platform="linux", environment={},
        )


class StubPage(Page):
    pass


class EmuDeckSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.foundation = open_foundation(AppPaths(self.root / "data"), vault=FakeVault())
        self.launch = FakeLaunch(self.home)
        self.services = Services(self.foundation, None, None, None, self.launch, None)
        self.window = MainWindow(
            self.services, self.foundation.accounts.all(), WindowState(), "",
            QIcon(), self.page_factory,
        )
        self.window.apply_window_state()
        self.window.show()
        self.addCleanup(self.close_window)
        self.window.navigate("settings")
        settings = self.window._pages["settings"]
        settings.systems.add.click()
        self.editor = settings.systems._editor
        self.emulator = self.editor.emulator
        self.poll(lambda: self.editor.fields.isEnabled())
        self.poll(lambda: self.window._dispatcher.idle)

    def page_factory(self, services, shell):
        return {
            "home": StubPage(), "library": StubPage(),
            "lists": StubPage(), "settings": create_settings(services, shell),
        }

    def close_window(self) -> None:
        if self.window.isVisible():
            self.window.close()
            self.poll(lambda: not self.window.isVisible())

    def poll(self, condition) -> None:
        deadline = monotonic() + 3.0
        while not condition() and monotonic() < deadline:
            QTest.qWait(5)
        self.assertTrue(condition(), "Background result did not settle")

    def select_console(self, console_id: int) -> None:
        index = self.emulator.console.findData(console_id)
        self.assertGreaterEqual(index, 0)
        self.emulator.console.setCurrentIndex(index)
        self.poll(lambda: self.window._dispatcher.idle)

    def open_find(self, expected_results: int) -> DiscoveryDialog:
        self.emulator._find()

        def current_dialog() -> DiscoveryDialog | None:
            visible = [
                dialog for dialog in self.emulator.findChildren(DiscoveryDialog)
                if dialog.isVisible()
            ]
            return visible[-1] if visible else None

        self.poll(lambda: current_dialog() is not None)
        dialog = current_dialog()
        assert dialog is not None
        self.poll(lambda: dialog.results.count() == expected_results)
        self.poll(lambda: self.window._dispatcher.idle)
        return dialog

    def flatpak_core(
        self, stem: str, name: str, database: str,
    ) -> Path:
        base = (
            self.home / ".var" / "app" / "org.libretro.RetroArch"
            / "config" / "retroarch"
        )
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True, exist_ok=True)
        info.mkdir(exist_ok=True)
        core = cores / f"{stem}.so"
        core.write_bytes(b"core")
        (info / f"{stem}.info").write_text(
            f'corename = "{name}"\ndatabase = "{database}"\n',
            encoding="utf-8",
        )
        return core

    def test_find_dialog_labels_and_explains_emudeck_launcher(self) -> None:
        """LIB-41, GUI-SET-5 errata: Find labels the launcher and explains cloud saves."""
        launcher_path = (
            self.home / "Emulation" / "tools" / "launchers" / "retroarch.sh"
        )
        launcher_path.parent.mkdir(parents=True)
        launcher_path.write_bytes(b"#!/bin/sh\nexit 0\n")
        launcher_path.chmod(0o755)
        direct = self.root / "apps" / "retroarch"
        self.launch.discover_result = DiscoveryResult((
            EmulatorCandidate(
                "RetroArch", launcher_path, True,
                emudeck_launcher=True, recommended=True,
            ),
            EmulatorCandidate("RetroArch", direct, True),
        ), False)
        self.select_console(3)
        dialog = self.open_find(2)
        first = dialog.results.item(0).text()
        second = dialog.results.item(1).text()
        self.assertIn("EmuDeck launcher", first)
        self.assertIn("recommended", first)
        self.assertIn("libretro core required", first)
        self.assertIn(display_path(launcher_path, self.home), first)
        self.assertIn(str(launcher_path), dialog.results.item(0).toolTip())
        self.assertNotIn("EmuDeck launcher", second)
        self.assertNotIn("recommended", second)
        self.assertEqual(dialog.results.currentRow(), 0)
        self.assertTrue(dialog.use.isEnabled())
        self.assertFalse(dialog.launcher_note.isHidden())
        note = dialog.launcher_note.text()
        self.assertIn("cloud saves", note)
        self.assertIn("longer to start", note)
        dialog.reject()
        self.poll(lambda: not dialog.isVisible())

    def test_launcher_core_suggestions_use_flatpak_folders(self) -> None:
        """LIB-44, GUI-SET-4 errata: RetroArch's launcher offers Flatpak cores."""
        core = self.flatpak_core(
            "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        self.select_console(3)
        launcher_path = (
            self.home / "Emulation" / "tools" / "launchers" / "retroarch.sh"
        )
        self.emulator.executable.setText(str(launcher_path))
        self.poll(lambda: self.emulator.core.text() == display_path(core, self.home))
        self.assertFalse(self.emulator.core_choices.isHidden())
        self.assertEqual(self.emulator.core_choices.count(), 2)
        self.assertEqual(self.emulator.core_choices.itemText(1), "Snes9x")
        self.assertEqual(self.emulator._cores_directory, core.parent)

    def test_core_is_kept_when_switching_between_retroarch_and_launcher(self) -> None:
        """LIB-44, GUI-SET-4 errata: switching RetroArch and its launcher keeps the core."""
        self.flatpak_core(
            "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        direct = self.root / "apps" / "retroarch"
        launcher_path = (
            self.home / "Emulation" / "tools" / "launchers" / "retroarch.sh"
        )
        saved_core = self.root / "saved cores" / "custom_libretro.so"
        self.select_console(3)
        self.emulator.executable.setText(str(direct))
        self.emulator.core.setText(str(saved_core))
        self.poll(lambda: self.window._dispatcher.idle)

        self.launch.discover_result = DiscoveryResult((
            EmulatorCandidate(
                "RetroArch", launcher_path, True,
                emudeck_launcher=True, recommended=True,
            ),
        ), False)
        dialog = self.open_find(1)
        dialog.use.click()
        self.poll(lambda: self.emulator.executable.text() == display_path(launcher_path, self.home))
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), str(saved_core))
        self.assertTrue(self.emulator.flatpak_info.isHidden())

        self.launch.discover_result = DiscoveryResult((
            EmulatorCandidate("RetroArch", direct, True),
        ), False)
        dialog = self.open_find(1)
        dialog.use.click()
        self.poll(lambda: self.emulator.executable.text() == str(direct))
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), str(saved_core))
        self.assertTrue(self.emulator.flatpak_info.isHidden())


if __name__ == "__main__":
    unittest.main()
