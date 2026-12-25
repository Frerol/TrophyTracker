"""Offscreen tests of startup recovery under an exclusive data-directory lock."""
from contextlib import ExitStack, closing
import os
from pathlib import Path
import sqlite3
from threading import get_ident
from unittest.mock import patch

from PySide6.QtCore import QLockFile, QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from trophytracker.database import Database
from trophytracker.database_files import database_files
from trophytracker.diagnostics import Redactor
from trophytracker.errors import DatabaseDamageError, StorageError
from trophytracker.ui_shell import application
from trophytracker.ui_shell.ports import Page

from tests.support import FoundationTest
from tests.transfer.test_damaged_restore import damage_table_page


class StartupRecoveryTests(FoundationTest):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gui = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        redactor = Redactor()
        for module in ("accounts", "ui_shell.application", "ui_shell.dispatch"):
            self.enterContext(patch(f"trophytracker.{module}.redactor", redactor))
        super().setUp()
        self.add_account()
        self.backup = self.app.maintenance.backup(self.paths.backups / "restore.db")
        self.target = self.paths.database
        self.lock_path = self.paths.root / ".trophytracker.lock"
        self.ui_thread = get_ident()
        self.dialogs: list[tuple[str, str]] = []
        self.prepare_threads: list[int] = []
        self.shown_accounts: list[str] = []
        self.addCleanup(self.gui.setQuitOnLastWindowClosed, False)

    def run_recovery(self, answers: list[QMessageBox.StandardButton], *,
                     choices: list[Path | None] | None = None,
                     restore_from_settings: bool = False,
                     startup_error: StorageError | None = None) -> int:
        prepare = application._prepare
        titles: list[str] = []

        def prepare_in_worker(*args, **kwargs):
            self.prepare_threads.append(get_ident())
            if startup_error is not None and len(self.prepare_threads) > 1:
                raise startup_error
            return prepare(*args, **kwargs)

        def pages(services, shell):
            self.shown_accounts.extend(account.username for account in shell._accounts)
            if restore_from_settings and len(self.prepare_threads) == 1:
                QTimer.singleShot(0, shell, lambda: shell.request_restore(self.backup))
            else:
                QTimer.singleShot(0, shell, shell.close)
            return {name: Page() for name in ("home", "library", "lists", "settings")}

        def respond(box):
            self.assertEqual(get_ident(), self.ui_thread)
            title = box.windowTitle()
            titles.append(title)
            self.dialogs.append((title, box.text()))
            self.assertEqual(box.textFormat(), Qt.TextFormat.PlainText)
            if box.standardButtons() & QMessageBox.StandardButton.Yes:
                self.assertTrue(self.lock_path.is_file())
                self.assertEqual(box.standardButton(box.defaultButton()), QMessageBox.StandardButton.Cancel)
                self.assertEqual(box.standardButton(box.escapeButton()), QMessageBox.StandardButton.Cancel)
                if title == "Database recovery":
                    self.assertEqual(box.defaultButton().text(), "Quit")
                self.assertTrue(answers, titles)
                return answers.pop(0)
            return QMessageBox.StandardButton.Ok

        with ExitStack() as patches:
            for name, options in {
                "QApplication": {"return_value": self.gui},
                "resolve_paths": {"return_value": self.paths},
                "configure_logging": {},
                "enable_native_crash_log": {},
                "_icon": {"return_value": QIcon()},
                "apply_theme": {},
                "_pages": {"side_effect": pages},
                "_prepare": {"side_effect": prepare_in_worker},
                "KeyringVault": {"return_value": self.vault},
                "choose_restore_source": {"side_effect": [self.backup] if choices is None else choices},
            }.items():
                patches.enter_context(patch.object(application, name, **options))
            patches.enter_context(patch("trophytracker.foundation.KeyringVault", return_value=self.vault))
            patches.enter_context(patch("trophytracker.sync.WebApi"))
            patches.enter_context(patch.object(QMessageBox, "exec", respond))
            result = application.run([])
        self.assertEqual(answers, [])
        self.assertTrue(all(thread != self.ui_thread for thread in self.prepare_threads))
        return result

    def test_startup_accepts_recovery_for_damage_discovered_after_initialize(self) -> None:
        """PLAN-SAFE-5 offers recovery for a damaged page read during startup."""
        damage_table_page(self.target, "account")
        before = self.target.read_bytes()
        Database(self.target).initialize()
        yes = QMessageBox.StandardButton.Yes
        self.assertEqual(self.run_recovery([yes, yes]), 0)
        self.assertEqual([title for title, _ in self.dialogs],
                         ["Database recovery", "Restore damaged database", "Backup restored"])
        kept = Path(self.dialogs[-1][1].splitlines()[1])
        self.assertEqual((kept / self.target.name).read_bytes(), before)
        self.assertIn("Keep this folder private.", self.dialogs[-1][1])
        self.assertEqual(self.shown_accounts, ["Alice"])
        self.assertFalse(self.lock_path.exists())

    def test_startup_cancel_leaves_damaged_files_exactly_as_found(self) -> None:
        """PLAN-SAFE-5 supports quitting, cancelling the picker and declining consent."""
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        originals = dict(zip(database_files(self.target),
                             (b"damaged header", b"WAL", b"SHM", b"journal"), strict=True))
        for file, data in originals.items():
            file.write_bytes(data)
        for answers, choices in (([cancel], []), ([yes], [None]), ([yes, cancel], [self.backup])):
            with self.subTest(choices=choices):
                self.assertEqual(self.run_recovery(answers, choices=choices), 1)
                self.assertEqual({file: file.read_bytes() for file in originals}, originals)
                self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])
                self.assertFalse(self.lock_path.exists())
        self.assertEqual(len(self.prepare_threads), 3)

    def test_settings_cancel_rebuilds_window_with_current_data(self) -> None:
        """PLAN-SAFE-5 declining the restore keeps the current database in use."""
        self.add_account("Bob")
        with closing(sqlite3.connect(self.target)) as db:
            db.execute("INSERT INTO supported_hash VALUES (123, 'orphan')")
            db.commit()
        cancel = QMessageBox.StandardButton.Cancel
        self.assertEqual(self.run_recovery([cancel], restore_from_settings=True), 0)
        self.assertEqual([title for title, _ in self.dialogs], ["Restore damaged database"])
        self.assertEqual(len(self.prepare_threads), 2)
        self.assertEqual(self.shown_accounts, ["Alice", "Bob", "Alice", "Bob"])
        with closing(sqlite3.connect(self.target)) as db:
            self.assertEqual(db.execute("SELECT * FROM supported_hash").fetchall(), [(123, "orphan")])
        self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])

    def test_settings_cancel_followed_by_startup_damage_allows_quitting(self) -> None:
        """PLAN-SAFE-5 shows startup recovery if preparing the current data fails."""
        with closing(sqlite3.connect(self.target)) as db:
            db.execute("INSERT INTO supported_hash VALUES (123, 'orphan')")
            db.commit()
        cancel = QMessageBox.StandardButton.Cancel
        self.assertEqual(self.run_recovery(
            [cancel, cancel], restore_from_settings=True,
            startup_error=DatabaseDamageError("Cannot open the current database.")), 1)
        self.assertEqual([title for title, _ in self.dialogs],
                         ["Restore damaged database", "Database recovery"])
        self.assertEqual(len(self.prepare_threads), 2)
        self.assertEqual(self.shown_accounts, ["Alice"])

    def test_recovery_reports_failure_and_allows_quitting(self) -> None:
        """PLAN-SAFE-5 a failed restore shows its error and waits for another choice."""
        before = b"damaged file"
        self.target.write_bytes(before)
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        error = StorageError("Could not stage the restore.")
        with patch("trophytracker.transfer.restore.write_snapshot", side_effect=error) as write:
            self.assertEqual(self.run_recovery([yes, yes, cancel]), 1)
        write.assert_called_once()
        self.assertEqual([title for title, _ in self.dialogs],
                         ["Database recovery", "Restore damaged database", "Restore backup",
                          "Database recovery"])
        warning = self.dialogs[2][1]
        self.assertIn("Could not replace", warning)
        kept = Path(warning.splitlines()[3])
        self.assertEqual((kept / self.target.name).read_bytes(), before)
        self.assertIn("Keep this folder private.", warning)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(len(self.prepare_threads), 1)
        self.assertFalse(self.lock_path.exists())

    def test_startup_failure_after_restore_reports_kept_files(self) -> None:
        """PLAN-SAFE-5 reports the kept folder even if preparation later fails."""
        self.target.write_bytes(b"damaged file")
        yes = QMessageBox.StandardButton.Yes
        error = StorageError("Cannot start. test-key-12345")
        self.assertEqual(self.run_recovery([yes, yes], startup_error=error), 1)
        title, text = self.dialogs[-1]
        self.assertEqual(title, "TrophyTracker startup failed")
        self.assertIn("Cannot start.", text)
        self.assertNotIn("test-key-12345", text)
        kept = Path(text.splitlines()[3])
        self.assertEqual((kept / self.target.name).read_bytes(), b"damaged file")
        self.assertIn("Keep this folder private.", text)

    def test_bad_backup_is_rejected_before_consent(self) -> None:
        """PLAN-SAFE-5 invalid selections return to the recovery choice before consent."""
        self.target.write_bytes(b"damaged file")
        invalid = self.paths.backups / "invalid.db"
        invalid.write_bytes(b"invalid backup")
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        self.assertEqual(self.run_recovery([yes, cancel], choices=[invalid]), 1)
        self.assertEqual([title for title, _ in self.dialogs],
                         ["Database recovery", "Restore backup", "Database recovery"])
        self.assertEqual(self.target.read_bytes(), b"damaged file")

    def test_startup_requires_own_data_directory_lock_to_offer_recovery(self) -> None:
        """PLAN-SAFE-5 startup never offers recovery with another instance holding the lock."""
        self.target.write_bytes(b"damaged file")
        owner = QLockFile(str(self.lock_path))
        self.assertTrue(owner.tryLock(0))
        self.addCleanup(owner.unlock)
        self.assertEqual(self.run_recovery([]), 1)
        self.assertEqual([title for title, _ in self.dialogs], ["TrophyTracker startup failed"])
        self.assertEqual(self.prepare_threads, [])

    def test_upgrade_after_restore_preserves_selected_backup(self) -> None:
        """PLAN-SAFE-5 and DATA-76 keep the chosen source through post-restore retention."""
        with closing(sqlite3.connect(self.backup)) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=28")
            db.commit()
        os.utime(self.backup, (1_000_000, 1_000_000))
        original = self.backup.read_bytes()
        for number in range(6):
            (self.paths.backups / f"newer-{number}.db").touch()
        self.target.write_bytes(b"damaged file")
        yes = QMessageBox.StandardButton.Yes
        self.assertEqual(self.run_recovery([yes, yes]), 0)
        self.assertEqual(self.backup.read_bytes(), original)
        self.assertEqual(len(list(self.paths.backups.glob("*.db"))), 5)
