"""Offscreen acceptance tests for desktop composition and Settings."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QRect, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QMessageBox, QWidget

from trophytracker.accounts import VAULT_SERVICE
from trophytracker.domain import EmulatorConfig
from trophytracker.foundation import open_foundation
from trophytracker.jobs import JobProgress
from trophytracker.paths import AppPaths
from trophytracker.sync import SyncSummary
from trophytracker.ui_shell import (
    Button, FlowLayout, MetricCard, ModeProgress, Page, Services, apply_theme, create_settings,
)
from trophytracker.ui_shell.discovery import DiscoveryDialog
from trophytracker.ui_shell.window import MainWindow, WindowState


class FakeVault:
    def __init__(self):
        self.keys = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise RuntimeError("vault unavailable")

    def get(self, service, username):
        self._check()
        return self.keys.get((service, username))

    def set(self, service, username, key):
        self._check()
        self.keys[service, username] = key

    def delete(self, service, username):
        self._check()
        self.keys.pop((service, username), None)


class TestPage(Page):
    def __init__(self):
        super().__init__()
        self.events = []
        self.query = ""
        self.explorer_requests = 0

    def set_display(self, display):
        self.events.append(("display", display.generation))

    def refresh(self):
        self.events.append(("refresh",))

    def set_visible(self, visible):
        self.events.append(("visible", visible))

    def reset_root(self):
        self.query = ""
        self.events.append(("reset",))

    def open_explorer(self, text=""):
        self.query = text
        self.explorer_requests += 1

    def job_changed(self, snapshot):
        self.events.append(("job", snapshot.name, snapshot.state))

    def data_changed(self, areas):
        self.events.append(("change", areas))


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = FakeVault()
        self.foundation = open_foundation(AppPaths(self.root), vault=self.vault)
        self.accounts = self.foundation.accounts
        self.alice = self.accounts.save("Alice", "fake-alice")
        self.bob = self.accounts.save("Bob", "fake-bob")
        self.accounts.activate(self.alice.id)
        self.home, self.library, self.lists = TestPage(), TestPage(), TestPage()
        launch = SimpleNamespace()
        sync = SimpleNamespace(profile=lambda ctx: SyncSummary(values=1),
                               fetch_catalog=lambda ctx, console_ids, if_stale: SyncSummary())
        self.services = Services(self.foundation, None, sync, None, launch, None)
        self.ui_thread = get_ident()
        self.window = self.make_window()
        self.settings = self.window._pages["settings"]

    def make_window(self, state=WindowState(), *, clock=monotonic, area=None):
        window = MainWindow(
            self.services, self.accounts.all(), state, "", QIcon(), self.page_factory, clock=clock)
        screen = window.screen() if area is None else SimpleNamespace(availableGeometry=lambda: area)
        with patch.object(window, "screen", return_value=screen):
            window.apply_window_state()
        window.show()
        self.addCleanup(self.close_window, window)
        return window

    def page_factory(self, services, shell):
        return {
            "home": self.home, "library": self.library, "lists": self.lists,
            "settings": create_settings(services, shell),
        }

    def close_window(self, window):
        if window.isVisible():
            window.close()
            self.poll(lambda: not window.isVisible())

    def poll(self, condition):
        deadline = monotonic() + 8.0
        while not condition() and monotonic() < deadline:
            QTest.qWait(5)
        self.assertTrue(condition(), "Background result did not settle")

    def settings_ready(self):
        self.window.navigate("settings")
        self.poll(lambda: len(self.settings.saved_accounts) == len(self.accounts.all()))
        self.settings.show_section("Accounts")
        self.poll(lambda: self.window._dispatcher.idle)

    def test_settings_describes_backup_and_restore_coverage(self):
        """PLAN-SAFE-2 and PLAN-SAFE-3 describe the safety copy and cover exclusion."""
        from PySide6.QtWidgets import QFileDialog

        backup = self.foundation.maintenance.backup(self.foundation.paths.backups / "backup.db")
        transfer = SimpleNamespace(backup=lambda: backup)
        settings = self.settings
        covers = "Covers you chose are not included"
        with patch.object(settings, "_services", SimpleNamespace(transfer=transfer)):
            settings._backup()
            self.assertIn(covers, settings.backup_status.text())
            self.poll(lambda: str(backup) in settings.backup_status.text())
            self.assertIn(covers, settings.backup_status.text())

        selections = []
        settings.set_restore_handler(selections.append)
        with (
            patch.object(QFileDialog, "getOpenFileName", return_value=(str(backup), "")),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as question,
        ):
            settings._restore_backup()
            self.poll(lambda: bool(selections))
        message = question.call_args.args[2]
        self.assertIn("A safety copy of the current database is made automatically", message)
        self.assertIn(covers, message)
        self.assertEqual(selections, [backup])

    def test_settings_rejects_invalid_backup_before_confirmation(self):
        """PLAN-SAFE-5 validates the selected backup before showing confirmation."""
        from PySide6.QtWidgets import QFileDialog

        invalid = self.root / "invalid.db"
        invalid.write_bytes(b"invalid")
        selections = []
        self.settings.set_restore_handler(selections.append)
        with (
            patch.object(QFileDialog, "getOpenFileName", return_value=(str(invalid), "")),
            patch.object(QMessageBox, "question") as confirm,
            patch.object(QMessageBox, "warning") as warning,
        ):
            self.settings._restore_backup()
            self.poll(lambda: warning.called)
        self.assertIn("corrupt or unreadable", warning.call_args.args[2])
        confirm.assert_not_called()
        self.assertEqual(selections, [])

    def test_navigation_and_details_preserve_page_state(self):
        """GUI-SHELL-1–7, GUI-ACCESS-1–2."""
        self.assertEqual(tuple(self.window._nav), ("home", "library", "lists", "settings"))
        self.assertEqual(self.window._nav["home"].parentWidget().width(), 220)
        self.window.request_explorer("Metroid")
        self.window.activateWindow()
        self.poll(self.window.isActiveWindow)
        QTest.keyClick(self.window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.window._destination, "library")
        QTest.keyClick(self.window, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.home.query, "Metroid")
        detail = TestPage()
        self.window.open_detail(detail)
        self.window.open_detail(QWidget())
        self.assertTrue(self.window._nav["home"].isChecked())
        refreshes = self.home.events.count(("refresh",))
        QTest.keyClick(self.window, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        self.assertIs(self.window._active_page(), detail)
        self.window.notify_changes(frozenset({"events"}))
        self.assertNotIn(("change", frozenset({"events"})), self.home.events)
        self.window.back()
        self.assertIs(self.window._active_page(), self.home)
        self.assertIn(("change", frozenset({"events"})), self.home.events)
        self.assertEqual(self.home.events.count(("refresh",)), refreshes)
        self.window.navigate("home")
        self.assertEqual(self.home.query, "")

    def test_sidebar_search_opens_the_catalog_from_other_pages(self):
        """PLAN-LOOK-2: the visible Search button and Ctrl+K both open catalog search."""
        self.window.navigate("settings")
        self.window.activateWindow()
        self.poll(self.window.isActiveWindow)
        QTest.keyClick(self.window, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.window._destination, "home")
        self.assertEqual(self.home.explorer_requests, 1)
        self.window.navigate("library")
        QTest.mouseClick(self.window._search_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window._destination, "home")
        self.assertEqual(self.home.explorer_requests, 2)

    def test_sidebar_focus_indicator_tracks_keyboard_and_mouse(self):
        """GUI-ACCESS-2: retain visible keyboard focus when navigating."""
        self.window.activateWindow()
        self.poll(self.window.isActiveWindow)
        home = self.window._nav["home"]
        self.window._nav["settings"].setFocus()
        home.setFocus(Qt.FocusReason.TabFocusReason)
        self.assertTrue(home.property("keyboardFocus"))
        QTest.mouseClick(home, Qt.MouseButton.LeftButton)
        self.assertFalse(home.property("keyboardFocus"))
        QTest.mouseClick(self.window._nav["library"], Qt.MouseButton.LeftButton)
        self.assertFalse(home.isChecked())
        self.assertTrue(self.window._nav["library"].isChecked())

    def test_sidebar_accounts_and_sign_out(self):
        """GUI-ACCT-1–5, GUI-DLG-3."""
        self.window.request_explorer("Metroid")
        self.window.navigate("library")
        self.window.open_detail(TestPage())
        initial_geometry = self.window.size()
        self.window._open_accounts()
        menu = self.window._account_button.findChild(QMenu)
        self.assertEqual(menu.actions()[0].text(), "Alice")
        actions = menu.actions()[0].menu().actions()
        self.assertEqual([a.isChecked() for a in actions], [True, False])
        menu.close()
        self.window._select_account(self.bob.id)
        self.poll(lambda: self.window.display().account.id == self.bob.id)
        self.assertEqual(self.window._destination, "home")
        self.assertEqual(self.home.query, "")
        self.assertEqual(self.window.size(), initial_geometry)
        self.assertEqual(self.window._details, [])
        self.window._select_account(None)
        self.poll(lambda: self.window.display().account is None)
        self.assertEqual(len(self.accounts.all()), 2)
        self.assertIn("Choose an account", self.window._account_button.accessibleName())

    def test_failed_sidebar_activation_preserves_display(self):
        """GUI-ACCT-4, DATA-32."""
        with patch.object(QMessageBox, "warning") as warning:
            self.window._select_account(12345)
            self.poll(lambda: warning.called)
        self.assertEqual(self.window.display().account.id, self.alice.id)

    def test_settings_activation_stays_in_settings(self):
        """GUI-ACCT-4 errata, GUI-SET-1 and GUI-SET-3."""
        self.settings_ready()
        self.settings.account_actions["display", self.bob.id].click()
        self.poll(lambda: self.window.display().account.id == self.bob.id)
        self.assertEqual(self.window._destination, "settings")
        self.poll(lambda: self.settings._displayed_name.toolTip() == "Bob"
                  or self.settings._displayed_name.text() == "Bob")
        self.assertNotIn(("display", self.bob.id), self.settings.account_actions)
        self.assertIn(("display", self.alice.id), self.settings.account_actions)

    def test_save_account_keeps_display_and_clears_masked_fields(self):
        """GUI-SET-2, GUI-ACCT-6, DATA-29–31."""
        self.settings_ready()
        self.assertFalse(self.settings.username.isVisible())
        self.settings.add_account.click()
        self.assertTrue(self.settings.username.isVisible())
        self.assertEqual(self.settings.key.echoMode(), QLineEdit.EchoMode.Password)
        self.settings.username.setText("  Charlie ")
        self.settings.key.setText(" fake-charlie ")
        with patch.object(QMessageBox, "warning") as warning:
            self.settings.save_account.click()
            self.poll(lambda: warning.called or len(self.settings.saved_accounts) == 3)
            self.assertFalse(warning.called, warning.call_args)
        self.assertEqual(self.accounts.active().id, self.alice.id)
        self.assertEqual(self.settings.username.text(), "")
        self.assertEqual(self.settings.key.text(), "")
        self.assertEqual(self.accounts.credentials(self.accounts.all()[2].id).key, "fake-charlie")
        self.settings.add_account.click()
        self.settings.save_account.click()
        self.assertTrue(self.settings._credential_message.isVisible())
        self.assertIn("both", self.settings._credential_message.body.text())

    def test_fallback_notice_updates_on_save_retry_and_remove(self):
        """PLAN-SAFE-1, PLAN-SET-1, DATA-42, DATA-45, DATA-46, DATA-49."""
        self.settings_ready()
        self.assertTrue(self.settings.fallback_notice.isHidden())
        self.vault.fail = True
        self.settings.add_account.click()
        self.settings.username.setText("Charlie")
        self.settings.key.setText("fallback-secret-9876")
        with patch.object(QMessageBox, "warning") as warning:
            self.settings.save_account.click()
            self.poll(lambda: len(self.settings.saved_accounts) == 3)
            self.poll(lambda: not self.settings.fallback_notice.isHidden())
            self.assertFalse(warning.called, warning.call_args)
        message = self.settings.fallback_message.text()
        self.assertIn("Charlie", message)
        self.assertIn("API key", message)
        self.assertIn("local backups can contain", message)
        self.assertNotIn("fallback-secret", message)
        charlie = next(account for account in self.accounts.all()
                       if account.username == "Charlie")
        self.assertTrue(charlie.key_in_fallback)
        self.assertNotIn("fallback-secret", repr(charlie))

        self.settings.retry_vault.click()
        self.poll(lambda: self.settings.retry_vault.isEnabled() and
                  "retry could not" in self.settings.fallback_status.text())
        self.assertFalse(self.settings.fallback_notice.isHidden())
        self.assertIn("local backups can still contain",
                      self.settings.fallback_status.text())
        self.assertTrue(self.accounts.get(charlie.id).key_in_fallback)

        self.vault.fail = False
        self.settings.retry_vault.click()
        self.poll(lambda: self.settings.fallback_notice.isHidden())
        self.assertEqual(self.vault.keys[VAULT_SERVICE, "Charlie"], "fallback-secret-9876")
        self.assertFalse(self.accounts.get(charlie.id).key_in_fallback)

        self.vault.fail = True
        self.settings.add_account.click()
        self.settings.username.setText("Dana")
        self.settings.key.setText("fallback-dana-secret")
        with patch.object(QMessageBox, "warning") as warning:
            self.settings.save_account.click()
            self.poll(lambda: len(self.settings.saved_accounts) == 4)
            self.poll(lambda: not self.settings.fallback_notice.isHidden())
            self.assertFalse(warning.called, warning.call_args)
        self.assertIn("Dana", self.settings.fallback_message.text())
        dana = next(account for account in self.settings.saved_accounts if account.username == "Dana")
        with (
            patch.object(QMessageBox, "question",
                         return_value=QMessageBox.StandardButton.Yes) as confirm,
            patch.object(QMessageBox, "warning") as warning,
        ):
            self.settings.account_actions["remove", dana.id].click()
            self.poll(lambda: len(self.settings.saved_accounts) == 3)
            self.poll(lambda: self.settings.fallback_notice.isHidden())
            self.assertFalse(warning.called, warning.call_args)
        self.assertTrue(confirm.called)
        self.assertNotIn("Dana", self.settings.fallback_message.text())

    def test_fallback_notice_survives_restart_and_retries_in_background(self):
        """PLAN-SAFE-1, DATA-43, DATA-45, DATA-46."""
        self.settings_ready()
        self.assertTrue(self.settings.fallback_notice.isHidden())
        self.vault.fail = True
        charlie = self.accounts.save("Charlie", "fallback-restart-secret")
        self.assertTrue(charlie.key_in_fallback)
        self.close_window(self.window)

        reopened = open_foundation(AppPaths(self.root), vault=self.vault)
        self.assertTrue(reopened.accounts.get(charlie.id).key_in_fallback)
        self.services = Services(reopened, None, self.services.sync, None,
                                 self.services.launch, None)
        self.home, self.library, self.lists = TestPage(), TestPage(), TestPage()
        self.window = self.make_window()
        self.settings = self.window._pages["settings"]
        self.settings_ready()
        self.poll(lambda: not self.settings.fallback_notice.isHidden())
        self.assertIn("Charlie", self.settings.fallback_message.text())

        started, release = Event(), Event()
        self.addCleanup(release.set)
        worker = []
        original = reopened.accounts.reconcile

        def reconcile():
            worker.append(get_ident())
            started.set()
            release.wait()
            return original()

        self.vault.fail = False
        with patch.object(reopened.accounts, "reconcile", side_effect=reconcile):
            self.settings.retry_vault.click()
            self.poll(started.is_set)
            self.assertFalse(self.settings.retry_vault.isEnabled())
            self.assertFalse(self.settings.fallback_notice.isHidden())
            release.set()
            self.poll(lambda: self.settings.fallback_notice.isHidden())
        self.assertEqual(len(worker), 1)
        self.assertNotEqual(worker[0], self.ui_thread)
        self.assertEqual(self.vault.keys[VAULT_SERVICE, "Charlie"],
                         "fallback-restart-secret")

    def test_removal_counts_and_cancel_default(self):
        """GUI-SET-3, GUI-ACCT-6, DATA-35 errata."""
        self.settings_ready()
        with (patch.object(self.accounts, "removal_counts",
                           return_value={"list entries": 4, "installed ROMs": 12, "badges": 0}),
              patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as confirm):
            self.settings.account_actions["remove", self.alice.id].click()
            self.poll(lambda: confirm.called)
        message = confirm.call_args.args[2]
        self.assertIn("list entries: 4", message)
        self.assertIn("installed ROMs: 12", message)
        self.assertNotIn("badges", message)
        self.assertIn("ROM files on disk", message)
        self.assertIn("cannot be undone", message)
        self.assertEqual(confirm.call_args.args[-1], QMessageBox.StandardButton.Cancel)
        self.assertEqual(self.accounts.active().id, self.alice.id)

    def test_remove_empty_account_clears_display(self):
        """GUI-SET-3, GUI-ACCT-6."""
        self.settings_ready()
        with (patch.object(QMessageBox, "question",
                           return_value=QMessageBox.StandardButton.Yes) as confirm,
              patch.object(QMessageBox, "warning") as warning):
            self.settings.account_actions["remove", self.alice.id].click()
            self.poll(lambda: warning.called or self.window.display().account is None)
            self.assertFalse(warning.called, warning.call_args)
        self.assertIn("no stored data yet", confirm.call_args.args[2])
        self.assertEqual([account.username for account in self.accounts.all()], ["Bob"])
        self.assertEqual(self.window._destination, "settings")

    def test_same_account_new_generation_discards_old_results(self):
        """GUI-ACCT-7 errata, GUI-STATE-2."""
        work_started, release = Event(), Event()
        self.addCleanup(release.set)
        successes, failures = [], []
        original = self.window.display()

        def work(token):
            work_started.set()
            release.wait()
            return get_ident()

        self.window.submit(work, successes.append, failures.append, display=original)
        self.poll(work_started.is_set)
        self.window._select_account(self.bob.id)
        self.poll(lambda: self.window.display().account.id == self.bob.id)
        self.window._select_account(self.alice.id)
        self.poll(lambda: self.window.display().generation == 2)
        release.set()
        self.window.submit(lambda token: get_ident(), successes.append, failures.append)
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(len(successes), 1)
        self.assertNotEqual(successes[0], self.ui_thread)
        self.assertEqual(failures, [])

    def test_profile_sync_slot_survives_navigation(self):
        """PLAN-SET-2 and GUI-STATE-4: a busy job is reported inline and survives navigation."""
        self.settings_ready()
        release = Event()
        self.addCleanup(release.set)
        old_display = self.window.display()

        def synchronize(ctx):
            ctx.report(JobProgress("Catalog", 1, 2))
            release.wait()
            return 2

        done = []
        self.window.coordinate("Sync Everything", synchronize, done.append, self.fail,
                               display=old_display)
        panel = self.settings.sync
        self.settings.show_section("Sync")
        panel.buttons[0].click()
        self.assertIn("Sync Everything is running", panel.busy.text())
        self.window.navigate("library")
        release.set()
        self.poll(lambda: done == [2])
        self.assertTrue(any(event[:2] == ("job", "Sync Everything") for event in self.library.events))
        self.window.navigate("settings")
        self.settings.show_section("Sync")
        panel.buttons[0].click()
        self.assertFalse(panel.buttons[0].isEnabled())
        self.poll(lambda: panel.result.text() == "Profile synchronized.")
        self.assertTrue(panel.buttons[0].isEnabled())

    def test_emulator_configure_persist_and_remove(self):
        """PLAN-SYS-2–4, GUI-SET-4: a routed editor saves and confirms a shared emulator."""
        self.window.configure_emulator(3)
        systems = self.settings.systems
        editor = systems._editor
        emulator = editor.emulator
        self.poll(lambda: emulator.console.currentData() == 3)
        executable = self.root / "native"
        core = self.root / "core.so"
        emulator.executable.setText(str(self.root / "retroarch"))
        emulator.core.setText(str(core))
        emulator.arguments.setText("--fullscreen {rom_path}")
        emulator._set_flatpak("org.example.RetroArch", None)
        self.assertIn("automatic installation", emulator.flatpak_info.text())
        with patch("trophytracker.ui_shell.emulator_settings.QFileDialog.getOpenFileName",
                   return_value=(str(executable), "")):
            emulator._browse_executable()
        self.assertTrue(emulator.flatpak_info.isHidden())
        editor.save.click()
        self.poll(lambda: systems._editor is None and systems._rows.count() == 1)
        self.assertEqual(self.foundation.emulators.get(3), EmulatorConfig(
            3, executable, "--fullscreen {rom_path}", core))
        self.assertIn("Saved Super Nintendo", systems.status.text())
        self.poll(lambda: systems._rows.itemAt(0).widget().property("highlighted") is True)
        card = systems._rows.itemAt(0).widget()
        more = next(button for button in card.findChildren(Button)
                    if button.accessibleName().startswith("More actions"))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            more.menu().actions()[0].trigger()
        self.assertIsNotNone(self.foundation.emulators.get(3))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            more.menu().actions()[0].trigger()
        self.poll(lambda: self.foundation.emulators.get(3) is None)
        self.poll(lambda: "Removed" in systems.status.text())

    def test_discovery_accept_waits_for_worker_and_clears_native_core(self):
        """GUI-SET-5, GUI-SET-4 and GUI-DLG-4."""
        self.window.configure_emulator(3)
        emulator = self.settings.systems._editor.emulator
        self.poll(lambda: emulator.console.currentData() == 3)
        self.poll(lambda: self.window._dispatcher.idle)
        from trophytracker.launch import DiscoveryResult, EmulatorCandidate
        candidate = EmulatorCandidate("Native emulator", self.root / "native", False)
        stopping, finish = Event(), Event()
        self.addCleanup(finish.set)

        def discover(console_id, token, *, root, publish):
            publish(candidate)
            while not token.cancelled and not finish.wait(0.005):
                pass
            stopping.set()
            finish.wait()
            return DiscoveryResult((candidate,), False)

        self.services.launch.discover = discover
        emulator.core.setText(str(self.root / "core.so"))
        emulator._set_flatpak("org.example.Emulator", "user")
        emulator._find()
        dialog = emulator.findChild(DiscoveryDialog)
        self.poll(lambda: dialog.results.count() == 1)
        self.assertEqual(dialog.results.currentRow(), 0)
        dialog.use.click()
        self.poll(stopping.is_set)
        self.assertTrue(dialog.isVisible())
        self.assertIn("Stopping", dialog.status.text())
        finish.set()
        self.poll(lambda: emulator.executable.text() == str(candidate.executable))
        self.assertTrue(emulator.flatpak_info.isHidden())
        self.assertEqual(emulator.core.text(), "")

    def test_first_and_minimum_size_fit_the_screen(self):
        """GUI-WIN-1: W-05, a normal window opens within the usable screen area."""
        for area in (QRect(0, 0, 1536, 780), QRect(0, 0, 1097, 583), QRect(0, 0, 960, 492),
                     QRect(0, 0, 1920, 1020)):
            with self.subTest(area=area), patch.object(MainWindow, "screen") as screen:
                screen.return_value.availableGeometry.return_value = area
                self.window.resize(1200, 800)
                self.window._normal_size = QSize(1200, 800)
                self.window.apply_window_state()
                margins = self.window.windowHandle().frameMargins()
                width = area.width() - margins.left() - margins.right()
                height = area.height() - margins.top() - margins.bottom()
                self.assertEqual((self.window.width(), self.window.height()),
                                 (min(1200, width), min(800, height)))
                self.assertEqual(self.window.minimumSize(), QSize(min(1024, width), min(720, height)))

    def test_restoring_down_from_maximized_fits_the_screen(self):
        """GUI-WIN-1: W-05, a window that starts maximized also restores within the screen."""
        area = QRect(0, 0, 1097, 583)
        with patch.object(MainWindow, "screen") as screen:
            screen.return_value.availableGeometry.return_value = area
            self.window._normal_size = QSize(1200, 800)
            self.window._loaded_state = WindowState(1200, 800, True, False)
            self.window.apply_window_state()
            self.assertTrue(self.window.isMaximized())
            self.window.showNormal()
            QApplication.processEvents()
            self.assertEqual(self.window.size(), self.window.size().boundedTo(area.size()))

    def test_window_state_is_global_and_maximized_restores_normal_size(self):
        """GUI-WIN-1–3 and README global-geometry precedence."""
        self.window.resize(1250, 810)
        self.window.showMaximized()
        self.poll(self.window.isMaximized)
        self.window._select_account(None)
        self.poll(lambda: self.window.display().account is None)
        self.close_window(self.window)
        state = WindowState.read(self.foundation.preferences)
        self.assertEqual((state.width, state.height, state.maximized), (1250, 810, True))
        # A new instance gets a new coordinator and new widgets.
        self.services = Services(open_foundation(AppPaths(self.root), vault=FakeVault()),
                                 None, self.services.sync, None, self.services.launch, None)
        self.home, self.library, self.lists = TestPage(), TestPage(), TestPage()
        # The offscreen test screen is smaller than the saved size.
        reopened = self.make_window(state, area=QRect(0, 0, 1920, 1020))
        self.assertTrue(reopened.isMaximized())
        reopened.showNormal()
        self.poll(lambda: reopened.width() == 1250 and reopened.height() == 810)

    def test_close_cancels_and_discards_late_updates(self):
        """GUI-WIN-4 errata, GUI-WIN-5."""
        started, cancelled, finish = Event(), Event(), Event()
        self.addCleanup(finish.set)
        published = []

        def work(token):
            started.set()
            while not token.cancelled and not finish.wait(0.005):
                pass
            cancelled.set()
            finish.wait()
            return "late"

        self.window.submit(work, published.append, published.append)
        self.poll(started.is_set)
        self.window.close()
        self.assertFalse(self.window.isEnabled())
        self.assertTrue(self.window.isVisible())
        self.poll(cancelled.is_set)
        finish.set()
        self.poll(lambda: not self.window.isVisible())
        self.assertEqual(published, [])

    def test_update_strip_dismisses_specific_version_globally(self):
        """GUI-SHELL-8 and README global-dismissal precedence."""
        self.assertTrue(self.window._notice.isHidden())
        url = QUrl("https://example.invalid/releases")
        self.window.show_release("2.0.0", url)
        self.assertFalse(self.window._notice.isHidden())
        self.window._dismiss_release()
        self.poll(lambda: self.window._storage.idle)
        self.assertEqual(self.foundation.preferences.text("update.dismissed_version", ""), "2.0.0")
        self.window.show_release("2.0.0", url)
        self.assertTrue(self.window._notice.isHidden())
        self.window.show_release("2.0.1", url)
        self.assertFalse(self.window._notice.isHidden())

    def test_shared_controls_wrap_and_preserve_missing_progress(self):
        """GUI-VIS-1–7, GUI-STATE-3 and GUI-ACCESS-1–3."""
        apply_theme(self.app, self.root)
        panel = QWidget()
        flow = FlowLayout(panel)
        for _ in range(6):
            flow.addWidget(Button("Status filter", variant="chip"))
        self.assertGreater(flow.heightForWidth(250), flow.heightForWidth(900))
        metric = MetricCard("Points", None)
        self.assertIn("unavailable", metric.accessibleName().lower())
        metric.set_value(0)
        self.assertEqual(metric.accessibleName(), "Points, 0")
        progress = ModeProgress("Hardcore", None, 12)
        self.assertTrue(progress.bar.isHidden())
        progress.set_progress(0, 12)
        self.assertFalse(progress.bar.isHidden())
        self.assertEqual(progress.bar.value(), 0)
        self.assertIn("Hardcore", progress.accessibleName())
        self.assertIn("0/12 achievements", progress.accessibleName())
        softcore = ModeProgress("Softcore", 3, 12)
        self.assertEqual(softcore.bar.property("mode"), "softcore")

    def test_shutdown_stops_waiting_after_five_seconds(self):
        """GUI-WIN-4 errata, including work that ignores an early cancellation."""
        from trophytracker.ui_shell.window import _retained_workers

        started, finish = Event(), Event()
        clock = [0.0]
        self.window._clock = lambda: clock[0]

        def work(token):
            started.set()
            return finish.wait()

        try:
            self.window.submit(work, self.fail, self.fail)
            self.poll(started.is_set)
            self.window.close()
            clock[0] = 4.9
            self.window._pump()
            self.assertTrue(self.window.isVisible())
            clock[0] = 5.0
            self.window._pump()
            self.assertFalse(self.window.isVisible())
            self.assertFalse(self.window._dispatcher.idle)
        finally:
            finish.set()
            self.poll(lambda: self.window._dispatcher._results.qsize() > 0)
            self.window._dispatcher.drain(lambda _: True)

            def storage_drained():
                self.window._storage.drain(lambda _: True)
                return self.window._storage.idle

            self.poll(storage_drained)
            _retained_workers.clear()

    def test_avatar_never_publishes_previous_account_photo(self):
        """GUI-ACCT-2 and GUI-ACCT-7."""
        from trophytracker.artwork import ArtworkImage
        from trophytracker.domain import ProfileStats

        old_started, release_old = Event(), Event()
        self.addCleanup(release_old.set)

        def load(request, token):
            if request.username == "Alice":
                old_started.set()
                release_old.wait()
                return ArtworkImage(1, 1, bytes((255, 0, 0, 255)))
            return ArtworkImage(1, 1, bytes((0, 0, 255, 255)))

        self.foundation.progress.profile = lambda account_id: ProfileStats(avatar="/avatar.png")
        self.window.services = Services(self.foundation, None, self.services.sync,
                                        SimpleNamespace(load=load), self.services.launch, None)
        self.window._load_avatar()
        self.poll(old_started.is_set)
        self.window._select_account(self.bob.id)

        def center_color():
            image = self.window._avatar.pixmap().toImage()
            return image.pixelColor(image.width() // 2, image.height() // 2)

        self.poll(lambda: center_color() == QColor("blue"))
        release_old.set()
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(center_color(), QColor("blue"))

    def test_icon_prepares_all_sizes_from_variants_and_fallback(self):
        """GUI-SHELL-9 and GUI-ASSET-1, GUI-ASSET-4."""
        from trophytracker.ui_shell.application import _icon

        branding = self.root / "branding"
        branding.mkdir()
        fallback = QPixmap(512, 512)
        fallback.fill(QColor("gold"))
        self.assertTrue(fallback.save(str(branding / "icon.png")))
        variant = QPixmap(24, 24)
        variant.fill(QColor("red"))
        self.assertTrue(variant.save(str(branding / "trophytracker-24.png")))
        with self.assertLogs("trophytracker.ui_shell.application", level="INFO"):
            icon = _icon(self.root)
        sizes = sorted(size.width() for size in icon.availableSizes())
        self.assertEqual(sizes, [16, 24, 32, 48, 64, 128, 256])
        self.assertEqual(icon.pixmap(24).toImage().pixelColor(12, 12), QColor("red"))
        self.assertEqual(icon.pixmap(32).toImage().pixelColor(16, 16), QColor("gold"))

    def test_application_restores_offline_before_rebuilding_pages(self):
        """PLAN-SAFE-2, GUI-WIN-3 and DATA-74–76 show the result on a rebuilt window."""
        from PySide6.QtCore import QTimer
        from trophytracker.errors import StorageError
        from trophytracker.ui_shell import application

        self.close_window(self.window)
        events = []
        paths = AppPaths(self.root)
        restore_source = paths.backups / "restore.db"
        safety_copy = paths.backups / "pre-restore" / "safety copy.db"
        vault = FakeVault()
        self.addCleanup(self.app.setQuitOnLastWindowClosed, False)
        problem = "Restore stopped because a verified safety copy could not be saved."

        def prepare(app_paths, *, preserve_backup=None):
            events.append(("prepare", get_ident()))
            foundation = open_foundation(app_paths, vault=vault)
            services = Services(foundation, None, self.services.sync, None, self.services.launch, None)
            return services, foundation.accounts.all(), WindowState(), ""

        def restore(source, target):
            events.append(("restore", get_ident(), source, target))
            if safety_copy_failed:
                raise StorageError(problem)
            return safety_copy

        def notice(window, title, message, icon):
            self.assertTrue(window.isVisible())
            events.append(("notice", get_ident(), window.services.foundation.jobs, icon, message))

        def pages(services, shell):
            events.append(("pages", get_ident(), services.foundation.jobs))
            if sum(event[0] == "pages" for event in events) == 1:
                QTimer.singleShot(0, shell, lambda: shell.request_restore(restore_source))
            else:
                QTimer.singleShot(0, shell, shell.close)
            return {name: TestPage() for name in ("home", "library", "lists", "settings")}

        with (
            patch.object(application, "QApplication", return_value=self.app),
            patch.object(application, "resolve_paths", return_value=paths),
            patch.object(application, "configure_logging"),
            patch.object(application, "enable_native_crash_log"),
            patch.object(application, "_prepare", side_effect=prepare),
            patch.object(application, "_asset_root", return_value=self.root),
            patch.object(application, "_icon", return_value=QIcon()),
            patch.object(application, "apply_theme"),
            patch.object(application, "_pages", side_effect=pages),
            patch("trophytracker.transfer.restore_offline", side_effect=restore),
            patch.object(application, "_message", side_effect=notice) as message,
        ):
            for safety_copy_failed in (False, True):
                with self.subTest(safety_copy_failed=safety_copy_failed):
                    events.clear()
                    message.reset_mock()
                    self.assertEqual(application.run([]), 0)
                    self.assertEqual([event[0] for event in events],
                                     ["prepare", "pages", "restore", "prepare", "pages", "notice"])
                    self.assertEqual(events[2][2:], (restore_source, paths.database))
                    self.assertNotEqual(events[0][1], self.ui_thread)
                    self.assertNotEqual(events[2][1], self.ui_thread)
                    self.assertIsNot(events[1][2], events[4][2])
                    self.assertIs(events[4][2], events[5][2])
                    self.assertFalse((self.root / ".trophytracker.lock").exists())
                    message.assert_called_once()
                    if safety_copy_failed:
                        self.assertEqual(events[5][3], QMessageBox.Icon.Warning)
                        self.assertIn(problem, events[5][4])
                    else:
                        self.assertEqual(events[5][3], QMessageBox.Icon.Information)
                        self.assertEqual(Path(events[5][4].splitlines()[1]), safety_copy)

    def test_startup_keeps_old_storage_byte_identical(self):
        """DATA-20–22, DATA-41 and LEGACY-1/11 under the storage and vault erratum."""
        from contextlib import closing
        import logging
        import sqlite3
        import sys
        import threading

        from PySide6.QtCore import QTimer
        from tests.support import FakeVault as RecordingVault
        from trophytracker import diagnostics
        from trophytracker.paths import resolve_paths
        from trophytracker.transfer.discovery import LEGACY_VAULT_SERVICE
        from trophytracker.ui_shell import application

        self.close_window(self.window)
        self.addCleanup(self.app.setQuitOnLastWindowClosed, False)

        def pages(services, shell):
            self.assertEqual(services.foundation.accounts.all(), ())
            QTimer.singleShot(0, shell, shell.close)
            return {name: TestPage() for name in ("home", "library", "lists", "settings")}

        def tree(root):
            return {path.relative_to(root): None if path.is_dir() else path.read_bytes()
                    for path in root.rglob("*")}

        for mode, platform, packaged, use_env in (
            ("source", "linux", False, False),
            ("linux-xdg", "linux", True, True),
            ("linux-home", "linux", True, False),
            ("windows", "win32", True, True),
        ):
            with self.subTest(mode=mode):
                base = self.root / mode
                project = base / "project"
                home = base / "home"
                env = {"LOCALAPPDATA": str(base / "local"), "XDG_DATA_HOME": str(base / "xdg")}
                legacy_root = (project if not packaged else base / "local" / LEGACY_VAULT_SERVICE
                               if use_env else home / f".{LEGACY_VAULT_SERVICE.lower()}")
                old = legacy_root / "database" / f"{LEGACY_VAULT_SERVICE.lower()}.db"
                old.parent.mkdir(parents=True)
                old_logs = legacy_root / "logs"
                old_logs.mkdir()
                (old_logs / f"{LEGACY_VAULT_SERVICE.lower()}.log").write_bytes(b"historical log")
                (old_logs / "crash.log").write_bytes(b"historical crash")
                vault = RecordingVault()
                vault.values[LEGACY_VAULT_SERVICE, "Nora"] = "historical-key"

                with closing(sqlite3.connect(old)) as legacy:
                    legacy.execute("PRAGMA journal_mode=WAL").fetchone()
                    legacy.execute("PRAGMA wal_autocheckpoint=0")
                    legacy.execute("CREATE TABLE accounts(username TEXT)")
                    legacy.execute("INSERT INTO accounts VALUES ('Nora')")
                    legacy.commit()
                    before = tree(legacy_root)
                    with patch("trophytracker.paths.sys.platform", platform):
                        paths = resolve_paths(packaged=packaged, source_root=project,
                                              environ=env if use_env else {}, home=home)
                    logger = logging.getLogger("trophytracker")
                    with (
                        patch.object(application, "QApplication", return_value=self.app),
                        patch.object(application, "resolve_paths", return_value=paths),
                        patch.object(application, "KeyringVault", return_value=vault),
                        patch("trophytracker.foundation.KeyringVault", return_value=vault),
                        patch.object(application, "_icon", return_value=QIcon()),
                        patch.object(application, "_message",
                                     side_effect=lambda parent, title, text, *args: self.fail(text)),
                        patch.object(application, "apply_theme"),
                        patch.object(application, "_pages", side_effect=pages),
                        patch.object(logger, "handlers", []),
                        patch.object(logger, "level", logger.level),
                        patch.object(logger, "propagate", logger.propagate),
                        patch.object(sys, "excepthook", sys.excepthook),
                        patch.object(threading, "excepthook", threading.excepthook),
                        patch.object(diagnostics, "_crash_file", None),
                        patch.object(diagnostics.faulthandler, "enable"),
                    ):
                        try:
                            self.assertEqual(application.run([]), 0)
                        finally:
                            for handler in logger.handlers:
                                handler.close()
                            if diagnostics._crash_file is not None:
                                diagnostics._crash_file.close()
                    after = tree(legacy_root)
                    if not packaged:
                        after = {path: value for path, value in after.items()
                                 if path.parts[0] != ".local-data"}
                    self.assertEqual(after, before)
                    self.assertTrue(paths.database.is_file())
                    self.assertIn("TrophyTracker starting", paths.log.read_text(encoding="utf-8"))
                    self.assertEqual(paths.crash_log.read_bytes(), b"")
                    self.assertEqual(vault.calls, [])
                    self.assertEqual(vault.values, {(LEGACY_VAULT_SERVICE, "Nora"): "historical-key"})
