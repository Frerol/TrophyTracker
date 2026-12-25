"""Systems through the Settings and Library entry points."""
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox

from trophytracker.domain import EmulatorConfig, Fingerprint
from trophytracker.errors import RequestError
from trophytracker.jobs import Cancellation, JobProgress
from trophytracker.launch.discovery import emudeck_rom_folder
from trophytracker.systems import save_system
from trophytracker.sync import SyncSummary, WebApi
from trophytracker.ui_library import create_library
from trophytracker.ui_shell import Button, Page, create_settings
from trophytracker.ui_shell.window import MainWindow, WindowState

from tests.support import NOW
from tests.sync.test_api import Response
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

        self.assertEqual(self.settings_page.tabs.tabText(self.settings_page.tabs.currentIndex()), "Systems")
        self.assertGreater(self.systems.width(), 670)
        self.assertFalse(self.settings_page.username.isVisible())
        self.settings_page.tabs.setFocus()
        for name, widget in (("Accounts", self.settings_page.displayed),
                             ("Sync", self.settings_page.sync.buttons[0]),
                             ("Backup", self.settings_page.backup_status)):
            QTest.keyClick(self.settings_page.tabs, Qt.Key.Key_Right)
            self.assertEqual(self.settings_page.tabs.tabText(self.settings_page.tabs.currentIndex()), name)
            self.assertTrue(widget.isVisible(), name)
            self.assertFalse(self.systems.add.isVisible(), name)
        self.assertFalse(self.settings_page.username.isVisible())
        self.settings_page.show_section("Systems")
        self.assertIn("Super Nintendo", [item.text() for item in visible_labels()])
        self.assertIn("Emulator: RetroArch · Snes9x", [item.text() for item in visible_labels()])
        self.assertIn("1 indexed ROM", [item.text() for item in visible_labels()])
        row = next(item for item in visible_labels() if item.toolTip() == str(local_path))
        self.assertEqual(row.text(), str(Path("~") / "snes"))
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

    def test_console_icons_are_local_and_fallback_by_id(self) -> None:
        """PLAN-LOOK-7: the four bundled consoles draw artwork and others draw initials."""
        from trophytracker.paths import checkout_root
        from trophytracker.ui_shell.console_icons import console_tile, load_console_icons

        load_console_icons(checkout_root() / "assets")
        for console_id in (1, 3, 5, 12):
            tile = console_tile(console_id, "Any label")
            self.assertFalse(tile.pixmap().isNull())
            self.assertEqual(tile.focusPolicy(), Qt.FocusPolicy.NoFocus)
            self.assertFalse(tile.accessibleName())
        fallback = console_tile(16, "GameCube")
        self.assertTrue(fallback.pixmap().isNull())
        self.assertEqual(fallback._tile_text, "GC")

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
                editor._folder_editor.browse.click()
                editor._folder_editor.save.click()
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
            editor._folder_editor.browse.click()
            editor._folder_editor.save.click()
        editor.save.click()
        self.poll(lambda: "already configured for GameCube" in editor.status.text())
        self.assertTrue(editor.isVisible())
        self.assertTrue(editor.save.isEnabled())
        self.assertEqual(editor.emulator.executable.text(), str(executable))
        self.assertEqual(self.foundation.roms.folders(self.alice.id), (occupied,))
        self.assertIsNone(self.foundation.emulators.get(3))

    def test_offline_catalog_fetch_keeps_saved_system_and_offers_retry(self) -> None:
        """PLAN-NET-3: system save publishes before catalog fetching and survives offline failure."""
        self.show_systems()
        started, release = Event(), Event()
        self.addCleanup(release.set)
        calls = []

        def catalog(ctx, consoles, if_stale):
            calls.append((ctx.account_id, consoles, if_stale))
            started.set()
            if if_stale:
                release.wait(2)
                raise RequestError("Offline")
            self.foundation.catalog.save_console_list(3, (), NOW)
            return SyncSummary(consoles=1)

        self.sync.catalog_hook = catalog
        editor = self.open_add(3)
        editor.emulator.executable.setText(str(self.root / "retroarch"))
        editor.save.click()
        self.poll(started.is_set)
        self.assertIsNone(self.systems._editor)
        self.assertIn("Saved Super Nintendo", self.systems.status.text())
        self.assertEqual(self.foundation.emulators.get(3).executable, self.root / "retroarch")
        release.set()
        self.poll(lambda: self.systems.catalog_status.text() == "Offline")
        self.poll(lambda: any(button.text() == "Fetch Game List" for button in self.systems.findChildren(Button)))
        retry = next(button for button in self.systems.findChildren(Button) if button.text() == "Fetch Game List")
        retry.click()
        self.poll(lambda: self.systems.catalog_status.text() == "Game list and ROM hashes fetched.")
        self.assertEqual(calls, [(self.alice.id, (3,), True), (self.alice.id, (3,), False)])
        self.assertIn(3, self.foundation.catalog.list_coverage())

    def test_close_window_during_rate_limit_wait(self) -> None:
        """PLAN-NET-2, GUI-WIN-4: closing during the visible wait cancels it without retrying."""
        self.show_systems()
        transport = Mock()
        transport.get.return_value = Response(429, hint="30")
        api = WebApi(lambda: transport, monotonic=lambda: 0, clock=lambda: NOW)
        waiting = Event()
        normal_wait = Cancellation.wait

        def wait(token, seconds):
            self.assertEqual(seconds, 30)
            waiting.set()
            normal_wait(token, seconds)

        def work(ctx):
            ctx.report(JobProgress("Catalog", 0, 1))
            api.get("API_GetGameList.php", self.accounts.credentials(ctx.account_id), {"i": 3},
                    ctx.token, bulk=True)
            return SyncSummary()

        self.sync.catalog_hook = lambda ctx, consoles, if_stale: work(ctx)
        with patch.object(Cancellation, "wait", wait):
            self.systems._fetch_catalog(3, if_stale=False)
            self.poll(waiting.is_set)
            self.poll(lambda: "Waiting for RetroAchievements" in self.systems.catalog_status.text())
            self.window.close()
            self.assertFalse(self.window.isEnabled())
            self.poll(lambda: not self.window.isVisible())
        self.assertEqual(transport.get.call_count, 1)
        self.assertTrue(self.foundation.jobs.wait_idle(0))

    def test_system_fetch_waits_for_job_slot_after_save(self) -> None:
        """PLAN-NET-3 and SYNC-39: saving while busy defers the automatic game-list fetch."""
        self.show_systems()
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def busy(ctx):
            started.set()
            release.wait(2)

        self.window.coordinate("Other job", busy, lambda result: None, self.fail, display=self.window.display())
        self.poll(started.is_set)
        self.sync.catalog_hook = Mock(return_value=SyncSummary(consoles=1))
        editor = self.open_add(3)
        editor.emulator.executable.setText(str(self.root / "retroarch"))
        editor.save.click()
        self.poll(lambda: "after Other job finishes" in self.systems.catalog_status.text())
        self.assertEqual(self.foundation.emulators.get(3).executable, self.root / "retroarch")
        self.sync.catalog_hook.assert_not_called()
        release.set()
        self.poll(lambda: self.systems.catalog_status.text() == "Game list and ROM hashes fetched.")
        self.assertEqual(self.sync.catalog_hook.call_args.args[1:], ((3,), True))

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

    def test_editor_opens_at_its_content_height_with_keyboard_access(self) -> None:
        """PLAN-LOOK-6: fields are reachable by Alt shortcuts and not squeezed on opening."""
        self.window.resize(1240, 780)
        self.show_systems()
        editor = self.open_add(3)
        QTest.qWait(20)
        needed = editor.fields.layout().sizeHint().height()
        self.assertGreaterEqual(editor._scroll.viewport().height(), min(needed, 400))
        for key, field in ((Qt.Key.Key_G, editor.emulator.arguments), (Qt.Key.Key_O, editor.emulator.core),
                           (Qt.Key.Key_E, editor.emulator.executable)):
            QTest.keyClick(editor, key, Qt.KeyboardModifier.AltModifier)
            self.assertIs(editor.focusWidget(), field)
        editor.reject()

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
            folders._folder_editor.browse.click()
            folders._folder_editor.save.click()
            self.poll(lambda: self.systems._editor is not None)
        self.assertEqual(self.window._destination, "settings")
        editor = self.systems._editor
        self.poll(editor.fields.isEnabled)
        self.assertEqual(editor.console.currentData(), 3)
        self.assertEqual(editor._paths, [folder])
        self.assertIsNone(self.foundation.emulators.get(3))
