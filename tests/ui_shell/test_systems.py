"""Systems through the Settings and Library entry points."""
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox

from trophytracker.domain import EmulatorConfig, Fingerprint
from trophytracker.launch.discovery import emudeck_rom_folder
from trophytracker.systems import save_system
from trophytracker.ui_library import create_library
from trophytracker.ui_shell import Button, Page, create_settings
from trophytracker.ui_shell.window import MainWindow, WindowState

from tests.support import NOW
from tests.ui_library.support import LibraryGuiCase, pump


class SystemsGuiTests(LibraryGuiCase):
    def _make_window(self) -> MainWindow:
        self.home = self.root / "fake-home"
        self.launch.home_directory = lambda: self.home
        self.launch.suggested_rom_folder = lambda cid, path: emudeck_rom_folder(
            cid, path, home=self.home, platform="linux")

        def factory(services, shell):
            return {"home": Page(), "library": create_library(services, shell),
                    "lists": Page(), "settings": create_settings(services, shell)}

        return MainWindow(self.services, self.accounts.all(), WindowState(), "", QIcon(), factory)

    @property
    def systems(self):
        return self.settings_page.systems

    def show_systems(self) -> None:
        self.window.resize(1024, 720)
        self.window.show()
        self.window.navigate("settings")
        self.poll(lambda: self.systems._rows.count() > 0)
        pump(5)

    def open_add(self, console_id: int):
        QTest.keyClick(self.systems.add, Qt.Key.Key_Return)
        editor = self.systems._editor
        self.assertIsNotNone(editor)
        self.poll(editor.fields.isEnabled)
        editor.console.setCurrentIndex(editor.console.findData(console_id))
        return editor

    def test_sections_overview_counts_paths_and_account_scoping(self) -> None:
        """PLAN-SYS-1, PLAN-SYS-2, PLAN-SYS-5: sections and readable account-scoped rows."""
        self.add_console(3, "Console 3")
        with self.foundation.database.transaction(write=True) as db:
            db.execute("UPDATE console SET name='Console 3' WHERE id=3")
        self.foundation.emulators.save(EmulatorConfig(
            3, self.home / "apps" / "retroarch", core=self.home / "cores" / "snes9x_libretro.so"))
        local_path = self.home / "snes"
        bob_path = self.home / "bob"
        self.foundation.roms.save_folder(self.alice.id, local_path, 3)
        self.foundation.roms.save_folder(self.bob.id, bob_path, 16)
        loose_path = self.home / "legacy-any-console"
        self.foundation.import_store.folder(self.alice.id, loose_path, None)
        self.foundation.roms.save_scan(self.alice.id, local_path / "one.sfc", 3, None,
                                       Fingerprint(1, 2), NOW, None)
        self.show_systems()

        def visible_labels():
            return [item for item in self.systems.findChildren(QLabel) if item.isVisible()]

        self.assertTrue(self.settings_page._section_buttons["Systems"].isChecked())
        self.assertGreater(self.systems.width(), 670)
        self.assertFalse(self.settings_page.username.isVisible())
        for name, widget in (("Accounts", self.settings_page.username),
                             ("Sync", self.settings_page.sync_button),
                             ("Backup", self.settings_page.backup_status)):
            QTest.keyClick(self.settings_page._section_buttons[name], Qt.Key.Key_Return)
            self.assertTrue(widget.isVisible(), name)
            self.assertFalse(self.systems.add.isVisible(), name)
        self.settings_page.show_section("Systems")
        self.assertIn("Super Nintendo", [item.text() for item in visible_labels()])
        self.assertIn("RetroArch · Snes9x", [item.text() for item in visible_labels()])
        row = next(item for item in visible_labels() if "1 ROM" in item.text())
        self.assertEqual(row.text(), f"{Path('~') / 'snes'} · 1 ROM")
        self.assertEqual(row.toolTip(), str(local_path))
        self.assertIn(str(local_path), row.accessibleName())
        self.assertIn("Folders for any console", [item.text() for item in visible_labels()])
        self.assertTrue(any("legacy-any-console" in item.text() for item in visible_labels()))
        self.window._select_account(self.bob.id)
        self.poll(lambda: self.window.display().account.id == self.bob.id)
        self.show_systems()
        self.assertIn("Super Nintendo", [item.text() for item in visible_labels()])
        self.assertIn("GameCube", [item.text() for item in visible_labels()])
        self.assertFalse(any("legacy-any-console" in item.text() for item in visible_labels()))

    def test_combined_save_highlights_and_scans_only_on_request(self) -> None:
        """PLAN-SYS-2–4: one Save confirms both changes and offers a selected-root scan."""
        self.show_systems()
        self.assertIn("No systems configured", [item.text() for item in self.systems.findChildren(QLabel)])
        unrelated = self.foundation.roms.save_folder(self.alice.id, self.root / "unrelated", 5)
        editor = self.open_add(3)
        editor.save.click()
        self.assertIn("at least one ROM folder", editor.status.text())
        self.assertIsNone(self.foundation.emulators.get(3))
        editor.emulator.executable.setText(str(self.home / "retroarch"))
        for folder in (self.home / "roms A", self.home / "roms B"):
            folder.mkdir(parents=True)
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)):
                editor.add_folder.click()
        self.assertEqual(self.foundation.roms.folders(self.alice.id), (unrelated,))
        worker_threads = []
        ui_thread = get_ident()

        def tracked(*args, **kwargs):
            worker_threads.append(get_ident())
            return save_system(*args, **kwargs)

        with patch("trophytracker.ui_shell.system_editor.save_system", side_effect=tracked):
            QTest.keyClick(editor.save, Qt.Key.Key_Return)
            editor.save.click()
            self.poll(lambda: self.systems._editor is None)
        self.assertEqual(len(worker_threads), 1)
        self.assertNotEqual(worker_threads[0], ui_thread)
        self.assertEqual(self.foundation.emulators.get(3).executable, self.home / "retroarch")
        self.poll(lambda: self.systems._rows.itemAt(0).widget().property("highlighted") is True)
        self.assertIn("Saved Super Nintendo", self.systems.status.text())
        self.assertEqual(self.library.scan_calls, [])
        self.assertEqual(self.library.selected_scan_calls, [])
        self.assertTrue(self.systems.scan.isVisible())
        self.systems.scan.click()
        self.poll(lambda: bool(self.library.selected_scan_calls))
        new_folders = self.library.selected_scan_calls[0]
        self.assertEqual(set(new_folders), {item.id for item in self.foundation.roms.folders(self.alice.id)
                                            if item.console_id == 3})
        self.assertEqual(self.window._destination, "library")

    def test_failed_save_keeps_draft_and_existing_assignment(self) -> None:
        """PLAN-SYS-3: a collision leaves the draft open and rolls back the emulator."""
        occupied = self.foundation.roms.save_folder(self.alice.id, self.root / "used", 16)
        self.show_systems()
        editor = self.open_add(3)
        executable = self.root / "retroarch"
        editor.emulator.executable.setText(str(executable))
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(occupied.path)):
            editor.add_folder.click()
        editor.save.click()
        self.poll(lambda: "already configured for GameCube" in editor.status.text())
        self.assertTrue(editor.isVisible())
        self.assertTrue(editor.save.isEnabled())
        self.assertEqual(editor.emulator.executable.text(), str(executable))
        self.assertEqual(self.foundation.roms.folders(self.alice.id), (occupied,))
        self.assertIsNone(self.foundation.emulators.get(3))

    def test_account_change_during_save_drops_result_and_cancels_transaction(self) -> None:
        """PLAN-SYS-3, PLAN-SYS-4: a pending save cannot publish into another account."""
        self.show_systems()
        editor = self.open_add(3)
        editor.emulator.executable.setText(str(self.root / "retroarch"))
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def deferred(*args, **kwargs):
            started.set()
            release.wait()
            return save_system(*args, **kwargs)

        with patch("trophytracker.ui_shell.system_editor.save_system", side_effect=deferred):
            editor.save.click()
            try:
                self.poll(started.is_set)
                self.window._select_account(self.bob.id)
                self.poll(lambda: self.window.display().account.id == self.bob.id)
                self.assertIsNone(self.systems._editor)
            finally:
                release.set()
            self.poll(lambda: self.window._dispatcher.idle)
        self.assertIsNone(self.foundation.emulators.get(3))
        self.show_systems()
        self.assertFalse(self.systems.status.isVisible())

    def test_emudeck_folder_is_a_removable_draft_and_hidden_without_account(self) -> None:
        """PLAN-SYS-3: EmuDeck suggestions are optional and folders need an account."""
        base = self.home / "Emulation"
        emulator = base / "tools" / "launchers" / "retroarch.sh"
        emulator.parent.mkdir(parents=True)
        emulator.touch()
        suggested = base / "roms" / "snes"
        suggested.mkdir(parents=True)
        self.show_systems()
        editor = self.open_add(3)
        editor.emulator.executable.setText(str(emulator))
        self.poll(editor.suggestion.isVisible)
        editor.use_suggestion.click()
        self.assertEqual(editor._paths, [suggested])
        remove = next(button for button in editor.findChildren(Button)
                      if button.accessibleName().startswith("Remove ROM folder"))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            remove.click()
        self.assertEqual(editor._paths, [])
        editor.reject()
        self.assertEqual(self.foundation.roms.folders(self.alice.id), ())
        self.window._select_account(None)
        self.poll(lambda: self.window.display().account is None)
        self.show_systems()
        editor = self.open_add(3)
        editor.emulator.executable.setText(str(emulator))
        self.assertFalse(editor.add_folder.isVisible())
        self.assertFalse(editor.suggestion.isVisible())
        self.assertIn("Choose a displayed account to configure ROM folders.",
                      [item.text() for item in editor.folder_panel.findChildren(QLabel)])
        editor.save.click()
        self.poll(lambda: self.systems._editor is None)
        self.assertEqual(self.foundation.emulators.get(3).executable, emulator)

    def test_library_folder_offers_the_same_system_editor(self) -> None:
        """PLAN-SYS-4: accepting Library's offer opens the populated editor for that console."""
        self.add_console(3, "Super Nintendo")
        self.show_library()
        self.page.open_folders()
        folders = self.page._folders_dialog
        self.poll(lambda: folders.console.findData(3) != -1)
        folders.console.setCurrentIndex(folders.console.findData(3))
        folder = self.root / "snes"
        folder.mkdir()
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)),
              patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes)):
            folders.add_button.click()
            self.poll(lambda: self.systems._editor is not None)
        self.assertEqual(self.window._destination, "settings")
        editor = self.systems._editor
        self.poll(editor.fields.isEnabled)
        self.assertEqual(editor.console.currentData(), 3)
        self.assertEqual(editor._paths, [folder])
        self.assertIsNone(self.foundation.emulators.get(3))
