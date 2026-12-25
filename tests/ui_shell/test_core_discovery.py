from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from trophytracker.domain import EmulatorConfig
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
        self.platform = "linux"
        self.flatpak_homes: dict[str, Path] = {}
        self.gates: dict[str, tuple[Event, Event]] = {}
        self.calls: list[tuple[int, Path, str | None]] = []
        self.discover_result = DiscoveryResult((), False)
        self._lock = Lock()

    def home_directory(self) -> Path:
        return self.home

    def discover(self, console_id, token: Cancellation, *, root=None, publish=None):
        return self.discover_result

    def discover_cores(self, console_id: int, executable: Path, token: Cancellation, *,
                       flatpak_id: str | None = None) -> CoreDiscoveryResult:
        with self._lock:
            self.calls.append((console_id, Path(executable), flatpak_id))
            gate = self.gates.get(str(executable))
        if gate is not None:
            started, release = gate
            started.set()
            release.wait()
            token.check()
        home = self.home
        if flatpak_id is not None and flatpak_id in self.flatpak_homes:
            home = self.flatpak_homes[flatpak_id]
        return discover_cores(
            console_id, executable, token, flatpak_id=flatpak_id,
            home=home, platform=self.platform, environment={},
        )


class StubPage(Page):
    pass


class CoreSettingsTests(unittest.TestCase):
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

    def select_console(self, console_id: int, *, wait_for_idle: bool = True) -> None:
        index = self.emulator.console.findData(console_id)
        self.assertGreaterEqual(index, 0)
        self.emulator.console.setCurrentIndex(index)
        if wait_for_idle:
            self.poll(lambda: self.window._dispatcher.idle)

    def native_folders(self) -> tuple[Path, Path]:
        base = self.home / ".config" / "retroarch"
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
        return cores, info

    def add_core(self, cores: Path, info: Path, stem: str, corename: str,
                 database: str, suffix: str = ".so") -> Path:
        core = cores / f"{stem}{suffix}"
        core.write_bytes(b"core")
        (info / f"{stem}.info").write_text(
            f'corename = "{corename}"\ndatabase = "{database}"\n',
            encoding="utf-8",
        )
        return core

    def test_single_match_is_offered_preselected_and_browse_uses_cores_folder(self) -> None:
        """LIB-44, GUI-SET-4: one installed core is preselected and offered."""
        cores, info = self.native_folders()
        core = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        self.select_console(3)
        self.emulator.executable.setText(str(self.root / "retroarch"))
        self.poll(lambda: self.emulator.core.text() == display_path(core, self.home))
        self.assertFalse(self.emulator.core_choices.isHidden())
        self.assertEqual(self.emulator.core_choices.count(), 2)
        self.assertEqual(self.emulator.core_choices.itemText(1), "Snes9x")
        self.assertEqual(self.emulator.core_choices.currentText(), "Snes9x")
        self.assertIn("Browse", self.emulator.core_status.text())
        with patch(
            "trophytracker.ui_shell.emulator_settings.QFileDialog.getOpenFileName",
            return_value=("", ""),
        ) as dialog:
            self.emulator._browse_core()
        self.assertEqual(dialog.call_args.args[2], str(cores))

    def test_flatpak_retroarch_uses_flatpak_core_folders(self) -> None:
        """LIB-44, GUI-SET-4: a selected Flatpak RetroArch offers its own cores."""
        base = self.home / ".var" / "app" / "org.libretro.RetroArch" / "config" / "retroarch"
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True)
        info.mkdir()
        core = self.add_core(
            cores, info, "mgba_libretro", "mGBA", "Nintendo - Game Boy Advance",
        )
        self.select_console(5)
        self.emulator.executable.setText(str(self.root / "flatpak"))
        self.emulator._set_flatpak("org.libretro.RetroArch", "user")
        self.poll(lambda: self.emulator.core.text() == display_path(core, self.home))
        self.assertTrue(any(
            call[2] == "org.libretro.RetroArch" for call in self.launch.calls
        ))

    def test_several_matches_default_and_ask_when_no_default(self) -> None:
        """LIB-44: defaults are used when known; several without a default ask the user."""
        cores, info = self.native_folders()
        snes = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        self.add_core(
            cores, info, "bsnes_libretro", "bsnes",
            "Nintendo - Super Nintendo Entertainment System",
        )
        self.add_core(
            cores, info, "beetle_psx_libretro", "Beetle PSX", "Sony - PlayStation",
        )
        self.add_core(
            cores, info, "duckstation_libretro", "DuckStation", "Sony - PlayStation",
        )
        self.select_console(3)
        self.emulator.executable.setText(str(self.root / "retroarch"))
        self.poll(lambda: self.emulator.core.text() == display_path(snes, self.home))
        self.assertEqual(self.emulator.core_choices.count(), 3)

        self.select_console(12)
        self.assertEqual(self.emulator.core.text(), "")
        self.emulator.executable.setText(str(self.root / "retroarch"))
        self.poll(lambda: self.emulator.core_choices.count() == 3)
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), "")
        self.assertEqual(self.emulator.core_choices.currentIndex(), 0)
        self.assertIn("Several", self.emulator.core_status.text())
        self.assertFalse(self.emulator.core_choices.isHidden())

    def test_no_match_and_missing_info_guide_to_core_downloader(self) -> None:
        """LIB-44: no matching core is explained and missing .info files are skipped."""
        cores, info = self.native_folders()
        (cores / "missing_info_libretro.so").write_bytes(b"core")
        self.add_core(
            cores, info, "nes_libretro", "FCEUmm",
            "Nintendo - Nintendo Entertainment System",
        )
        self.select_console(3)
        self.emulator.executable.setText(str(self.root / "retroarch"))
        self.poll(lambda: not self.emulator.core_status.isHidden())
        self.assertEqual(self.emulator.core.text(), "")
        self.assertTrue(self.emulator.core_choices.isHidden())
        status = self.emulator.core_status.text()
        self.assertIn("No installed RetroArch core", status)
        self.assertIn("core downloader", status)
        self.assertIn("does not download", status)
        self.assertIn("Browse", status)

    def test_saved_core_is_preserved_when_retroarch_loads(self) -> None:
        """LIB-44: discovery never replaces a saved core."""
        cores, info = self.native_folders()
        default = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        saved = self.root / "saved" / "core.so"
        self.foundation.emulators.save(EmulatorConfig(
            3, self.root / "retroarch", core=saved,
        ))
        self.editor.reject()
        self.window.configure_emulator(3)
        self.editor = self.window._pages["settings"].systems._editor
        self.emulator = self.editor.emulator
        self.poll(lambda: not self.emulator.core_choices.isHidden())
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertNotEqual(self.emulator.core.text(), display_path(default, self.home))
        self.assertEqual(self.emulator.core.text(), str(saved))

    def test_find_retroarch_again_keeps_valid_core(self) -> None:
        """LIB-44, GUI-SET-4: choosing RetroArch again in Find does not discard a core."""
        self.select_console(3)
        self.emulator.executable.setText(str(self.root / "retroarch"))
        saved = self.root / "saved" / "core.so"
        self.emulator.core.setText(str(saved))
        self.emulator._set_flatpak("org.libretro.RetroArch", "user")
        candidate = EmulatorCandidate(
            "RetroArch", self.root / "retroarch", True,
        )
        self.launch.discover_result = DiscoveryResult((candidate,), False)
        self.emulator._find()
        dialog = self.emulator.findChild(DiscoveryDialog)
        self.poll(lambda: dialog.results.count() == 1)
        dialog.use.click()
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), str(saved))
        self.assertTrue(self.emulator.flatpak_info.isHidden())

    def test_stale_core_result_is_dropped_after_executable_or_console_changes(self) -> None:
        """LIB-44, GUI-SET-4: results for an old console or executable are ignored."""
        first_home = self.root / "first"
        first_base = first_home / ".config" / "retroarch"
        (first_base / "cores").mkdir(parents=True)
        (first_base / "info").mkdir()
        first_core = self.add_core(
            first_base / "cores", first_base / "info", "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        second_home = self.root / "second"
        second_base = second_home / ".config" / "retroarch"
        (second_base / "cores").mkdir(parents=True)
        (second_base / "info").mkdir()
        second_core = self.add_core(
            second_base / "cores", second_base / "info", "bsnes_libretro", "bsnes",
            "Nintendo - Super Nintendo Entertainment System",
        )
        first_executable = self.root / "one" / "retroarch"
        second_executable = self.root / "two" / "retroarch"
        started, release = Event(), Event()
        self.addCleanup(release.set)
        self.select_console(3)

        def routed(console_id, executable, token, *, flatpak_id=None):
            if str(executable) == str(first_executable) and flatpak_id is None:
                started.set()
                release.wait()
                token.check()
                return discover_cores(
                    console_id, executable, token,
                    home=first_home, platform="linux", environment={},
                )
            if str(executable) == str(second_executable) and flatpak_id is None:
                return discover_cores(
                    console_id, executable, token,
                    home=second_home, platform="linux", environment={},
                )
            return discover_cores(
                console_id, executable, token, flatpak_id=flatpak_id,
                home=self.home, platform="linux", environment={},
            )

        self.launch.discover_cores = routed  # type: ignore[method-assign]
        self.emulator.executable.setText(str(first_executable))
        self.poll(started.is_set)
        self.emulator.executable.setText(str(second_executable))
        self.poll(lambda: self.emulator.core.text() == display_path(second_core, self.home))
        release.set()
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), display_path(second_core, self.home))
        self.assertNotEqual(first_core, second_core)
        self.assertIn("bsnes", [
            self.emulator.core_choices.itemText(index)
            for index in range(self.emulator.core_choices.count())
        ])

    def test_stale_core_result_is_dropped_after_console_change(self) -> None:
        """LIB-44, GUI-SET-4: a result for a previous console is ignored."""
        cores, info = self.native_folders()
        snes = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        gba = self.add_core(
            cores, info, "mgba_libretro", "mGBA",
            "Nintendo - Game Boy Advance",
        )
        executable = self.root / "retroarch"
        started, release = Event(), Event()
        self.addCleanup(release.set)
        self.launch.gates[str(executable)] = (started, release)
        self.select_console(3)
        self.emulator.executable.setText(str(executable))
        self.poll(started.is_set)
        self.launch.gates.pop(str(executable), None)
        self.select_console(5, wait_for_idle=False)
        self.emulator.executable.setText(str(executable))
        self.poll(lambda: self.emulator.core.text() == display_path(gba, self.home))
        release.set()
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), display_path(gba, self.home))
        self.assertNotEqual(snes, gba)

    def test_typing_and_paste_work_and_typed_core_survives_discovery(self) -> None:
        """LIB-44, GUI-SET-4: Core stays an editable text entry for typing and paste."""
        cores, info = self.native_folders()
        core = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        executable = self.root / "retroarch"
        started, release = Event(), Event()
        self.addCleanup(release.set)
        self.launch.gates[str(executable)] = (started, release)
        self.select_console(3)
        self.emulator.executable.setText(str(executable))
        self.poll(started.is_set)
        self.assertIsInstance(self.emulator.core, QLineEdit)
        self.emulator.core.setFocus()
        QTest.keyClicks(self.emulator.core, "/typed/core.so")
        self.assertEqual(self.emulator.core.text(), "/typed/core.so")
        release.set()
        self.poll(lambda: not self.emulator.core_choices.isHidden())
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.emulator.core.text(), "/typed/core.so")
        self.assertNotEqual(self.emulator.core.text(), display_path(core, self.home))

        self.emulator.core.selectAll()
        QApplication.clipboard().setText("/pasted/core.so")
        QTest.keyClick(self.emulator.core, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.emulator.core.text(), "/pasted/core.so")

    def test_editing_executable_clears_flatpak_identity(self) -> None:
        """LIB-44, GUI-SET-4: typing in Executable clears a Flatpak selection."""
        self.select_console(3)
        self.emulator.executable.setText(str(self.root / "retroarch"))
        self.emulator._set_flatpak("org.libretro.RetroArch", "user")
        self.assertFalse(self.emulator.flatpak_info.isHidden())
        self.emulator.executable.setFocus()
        self.emulator.executable.setCursorPosition(len(self.emulator.executable.text()))
        QTest.keyClicks(self.emulator.executable, "x")
        self.assertTrue(self.emulator.flatpak_info.isHidden())
        self.assertIsNone(self.emulator._flatpak)


if __name__ == "__main__":
    unittest.main()
