from __future__ import annotations

from contextlib import closing, contextmanager
import io
import logging
import os
from pathlib import Path
import sqlite3
import sys
import threading
from unittest.mock import Mock, patch

from trophytracker.database import Database, verify_snapshot
from trophytracker.diagnostics import configure_logging
from trophytracker.errors import Cancelled, StorageError, TrackerError
from trophytracker.jobs import Cancellation
from trophytracker.transfer import Transfer, restore_offline
from trophytracker.transfer.restore import _verify_native_connection
from trophytracker.transfer.snapshot import snapshot_database

from tests.support import FoundationTest
from .support import FakeLegacyVault, create_legacy_database


class BackupRestoreTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.transfer = Transfer(self.app, FakeLegacyVault())

    def test_backup_delegation_retention_rules_and_transaction_guard(self) -> None:
        """DATA-67 through DATA-70, DATA-72, DATA-73."""
        explicit = self.paths.root / "manual-backup.db"
        self.assertEqual(self.transfer.backup(explicit), explicit)
        self.assertTrue(explicit.exists())
        original = explicit.read_bytes()
        with self.assertRaises(StorageError):
            self.transfer.backup(explicit)
        self.assertEqual(explicit.read_bytes(), original)
        self.assertTrue(self.transfer.backup().parent == self.paths.backups)
        with self.app.database.transaction(write=True):
            with self.assertRaises(StorageError):
                self.transfer.backup(self.paths.root / "in-transaction.db")
        self.assertFalse((self.paths.root / "in-transaction.db").exists())

    def test_export_is_sanitized_unique_and_never_modifies_source(self) -> None:
        """DATA-49, DATA-77 through DATA-80."""
        self.vault.fail = True
        alice = self.app.accounts.save("Alice", "ALICE-SECRET-1234").id
        bob = self.app.accounts.save("Bob", "BOB-SECRET-5678").id
        self.app.accounts.remove(bob)
        self.vault.fail = False
        source_db = self.paths.database
        source_before = source_db.read_bytes()

        first = self.transfer.export(Cancellation())
        second = self.transfer.export(Cancellation())
        self.assertEqual(first.parent, self.paths.exports)
        self.assertEqual(second.parent, self.paths.exports)
        self.assertNotEqual(first, second)
        for exported in (first, second):
            data = exported.read_bytes()
            self.assertNotIn(b"ALICE-SECRET-1234", data)
            self.assertNotIn(b"BOB-SECRET-5678", data)
            with closing(sqlite3.connect(exported)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute(
                    "SELECT fallback FROM account WHERE username='Alice'").fetchone()[0], "")
                self.assertEqual(db.execute(
                    "SELECT count(*) FROM credential_deletion").fetchone()[0], 0)
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")

        self.assertEqual(source_db.read_bytes(), source_before)
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute(
                "SELECT fallback FROM account WHERE id=?", (alice,)).fetchone()[0],
                "ALICE-SECRET-1234")
            self.assertEqual(db.execute(
                "SELECT count(*) FROM credential_deletion").fetchone()[0], 1)
        self.assertEqual(self.app.accounts.credentials(alice).key, "ALICE-SECRET-1234")

        explicit = self.paths.root / "exported" / "portable.db"
        self.assertEqual(self.transfer.export(Cancellation(), explicit), explicit)
        with self.assertRaises(StorageError):
            self.transfer.export(Cancellation(), explicit)
        with self.assertRaises(StorageError):
            self.transfer.export(Cancellation(), source_db)

        token = Cancellation()
        token.cancel()
        missing = self.paths.root / "cancelled.db"
        with self.assertRaises(Cancelled):
            self.transfer.export(token, missing)
        self.assertFalse(missing.exists())

        failed = self.paths.root / "never-created.db"
        with patch.object(self.app.maintenance, "scrub_export_snapshot",
                          side_effect=StorageError("scrub failed")):
            with self.assertRaises(StorageError):
                self.transfer.export(Cancellation(), failed)
        self.assertFalse(failed.exists())
        self.assertTrue(explicit.exists())

    def test_fallback_key_is_absent_from_portable_export_and_logs(self) -> None:
        """PLAN-SAFE-1, DATA-49, DATA-77 through DATA-79."""
        secret = "FALLBACK-EXPORT-SECRET-77"
        stream = io.StringIO()
        logger = logging.getLogger("trophytracker")
        saved = (sys.excepthook, threading.excepthook, logger.level, logger.propagate)
        try:
            configure_logging(self.paths, stream=stream)
            self.vault.fail = True
            account = self.app.accounts.save("Alice", secret)
            self.assertTrue(account.key_in_fallback)
            self.assertEqual(self.app.accounts.reconcile(), 0)
            exported = self.transfer.export(Cancellation())
            self.assertNotIn(secret.encode(), exported.read_bytes())
            with closing(sqlite3.connect(exported)) as db:
                self.assertEqual(db.execute(
                    "SELECT fallback FROM account WHERE username='Alice'").fetchone()[0], "")
            self.assertEqual(self.app.accounts.credentials(account.id).key, secret)
            self.assertTrue(self.app.accounts.get(account.id).key_in_fallback)
            for content in (stream.getvalue(), self.paths.log.read_text(encoding="utf-8")):
                self.assertNotIn(secret, content)
                self.assertIn("Credential vault write deferred", content)
        finally:
            sys.excepthook, threading.excepthook, level, logger.propagate = saved
            logger.setLevel(level)
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
                handler.close()

    def test_restore_round_trip_replaces_contents_and_rejects_bad_sources(self) -> None:
        """DATA-74 through DATA-76 and PLAN-SAFE-2, including committed target WAL data."""
        account = self.add_account("Alice")
        backup = self.transfer.backup(self.paths.root / "native-backup.db")
        backup_bytes = backup.read_bytes()

        target = self.paths.root / "restored" / "database" / "trophytracker.db"
        self.assertIsNone(restore_offline(backup, target))
        self.assertEqual(backup.read_bytes(), backup_bytes)
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 30)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute(
                "SELECT username FROM account").fetchall(), [("Alice",)])
            db.execute("INSERT INTO account(username,fallback,isolated_vault) VALUES ('Bob','',0)")
            db.commit()

        # Restore over an existing WAL-mode target with uncheckpointed data.
        live = sqlite3.connect(target, isolation_level=None)
        try:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("PRAGMA wal_autocheckpoint=0")
            live.execute("UPDATE account SET username='Changed' WHERE username='Alice'")
            self.assertGreater(target.with_name(target.name + "-wal").stat().st_size, 0)
            safety_copy = restore_offline(backup, target)
            with closing(sqlite3.connect(safety_copy)) as check:
                verify_snapshot(check)
                self.assertEqual(check.execute(
                    "SELECT username FROM account ORDER BY id").fetchall(), [("Changed",), ("Bob",)])
            with closing(sqlite3.connect(target)) as check:
                self.assertEqual(check.execute(
                    "SELECT username FROM account").fetchall(), [("Alice",)])
                self.assertEqual(check.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            live.close()

        # Source/target identity and missing source are rejected without changing target.
        before = target.read_bytes()
        with self.assertRaises(StorageError):
            restore_offline(target, target)
        with self.assertRaises(StorageError):
            restore_offline(self.paths.root / "missing-backup.db", target)
        self.assertEqual(target.read_bytes(), before)

        # Corrupt and foreign databases are rejected without changing target.
        corrupt = self.paths.root / "corrupt.db"
        corrupt.write_bytes(b"garbage")
        with self.assertRaises(StorageError):
            restore_offline(corrupt, target)
        self.assertEqual(target.read_bytes(), before)

        foreign = self.paths.root / "foreign" / "legacy.db"
        foreign.parent.mkdir()
        connection = create_legacy_database(foreign, 28)
        connection.close()
        with self.assertRaises(StorageError):
            restore_offline(foreign, target)
        self.assertEqual(target.read_bytes(), before)

    def test_restore_stops_when_safety_copy_fails_verification(self) -> None:
        """PLAN-SAFE-2 requires verification before any restore writes."""
        self.add_account("Alice")
        backup = self.transfer.backup()
        self.add_account("Bob")
        target = self.paths.database
        before = target.read_bytes()
        with patch("trophytracker.database.verify_snapshot", side_effect=StorageError("failed")):
            with self.assertRaisesRegex(StorageError, "verified safety copy.*current data"):
                restore_offline(backup, target)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list((self.paths.backups / "pre-restore").glob("*.db")), [])

    def test_interrupted_copy_rolls_back_the_target(self) -> None:
        """PLAN-SAFE-2 and DATA-75 preserve the target and report the verified copy after interruption."""
        self.add_account("Alice")
        backup = self.transfer.backup()
        self.add_account("Bob")

        def interrupt(status, remaining, total):
            self.assertEqual(status, sqlite3.SQLITE_OK)
            self.assertLess(remaining, total)
            self.assertGreater(remaining, 0)
            raise sqlite3.OperationalError("Interrupted backup")

        @contextmanager
        def interruptible_snapshot(source, *, label):
            with snapshot_database(source, label=label) as reader:
                proxy = Mock(wraps=reader)
                proxy.backup.side_effect = lambda target, **_: reader.backup(
                    target, pages=1, progress=interrupt)
                yield proxy

        with patch("trophytracker.transfer.restore.snapshot_database", interruptible_snapshot):
            with self.assertRaisesRegex(StorageError, "Could not copy the backup") as failure:
                restore_offline(backup, self.paths.database)
        safety_copy, = (self.paths.backups / "pre-restore").glob("*.db")
        self.assertIn(str(safety_copy), str(failure.exception))
        for path in (self.paths.database, safety_copy):
            with closing(sqlite3.connect(path)) as db:
                verify_snapshot(db)
                self.assertEqual(db.execute("SELECT username FROM account ORDER BY username").fetchall(),
                                 [("Alice",), ("Bob",)])

    def test_error_after_copy_keeps_the_committed_restore_and_safety_copy(self) -> None:
        """PLAN-SAFE-2 and DATA-75 report a verification failure after an atomic copy."""
        self.add_account("Alice")
        backup = self.transfer.backup()
        self.add_account("Bob")
        with patch("trophytracker.transfer.restore._verify_native_connection", side_effect=(
            None, StorageError("Could not verify the restored database."),
        )) as verify:
            with self.assertRaisesRegex(StorageError, "Could not verify") as failure:
                restore_offline(backup, self.paths.database)
        self.assertEqual(verify.call_count, 2)
        safety_copy, = (self.paths.backups / "pre-restore").glob("*.db")
        self.assertIn(str(safety_copy), str(failure.exception))
        for path, usernames in ((self.paths.database, [("Alice",)]),
                                (safety_copy, [("Alice",), ("Bob",)])):
            with closing(sqlite3.connect(path)) as db:
                _verify_native_connection(db)
                self.assertEqual(db.execute("SELECT username FROM account ORDER BY username").fetchall(),
                                 usernames)

    def test_restore_old_schema_upgrades_and_includes_wal_source(self) -> None:
        """DATA-75, DATA-76, LEGACY-1 and PLAN-SAFE-2 retention through an upgrade."""
        self.add_account("Alice")
        backup = self.transfer.backup(self.paths.backups / "v26.db")
        with closing(sqlite3.connect(backup)) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE metadata_fetch")
            db.execute("DROP TABLE credential_deletion")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=26")
            db.commit()
        self.add_account("Bob")
        source_bytes = backup.read_bytes()
        old_target = self.paths.database
        safety_copy = restore_offline(backup, old_target)
        self.assertEqual(safety_copy.parent, self.paths.backups / "pre-restore")
        self.assertEqual(backup.read_bytes(), source_bytes)
        os.utime(safety_copy, (1_000_000, 1_000_000))
        for number in range(6):
            self.transfer.backup(self.paths.backups / f"retention-{number}.db")
        with closing(sqlite3.connect(old_target)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 26)
        database = Database(old_target)
        database.initialize()
        with database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 30)
            self.assertEqual(db.execute("SELECT username FROM account").fetchone()[0], "Alice")
        self.assertEqual(len(list(self.paths.backups.glob("*.db"))), 5)
        with closing(sqlite3.connect(safety_copy)) as db:
            verify_snapshot(db)
            self.assertEqual(db.execute("SELECT username FROM account ORDER BY username").fetchall(),
                             [("Alice",), ("Bob",)])

        # A native backup with uncheckpointed WAL contents restores those contents.
        wal_source = self.paths.root / "wal-source" / "trophytracker.db"
        wal_source.parent.mkdir()
        connection = sqlite3.connect(wal_source, isolation_level=None)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA wal_autocheckpoint=0")
            connection.execute("CREATE TABLE tracker_format (id INTEGER PRIMARY KEY CHECK(id=1))")
            connection.execute("INSERT INTO tracker_format VALUES (1)")
            connection.execute("""CREATE TABLE account (
                id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
                fallback TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 0
                    CHECK(active IN (0,1)), last_sync TEXT,
                isolated_vault INTEGER NOT NULL DEFAULT 0)""")
            connection.execute("CREATE UNIQUE INDEX one_active ON account(active) WHERE active=1")
            for suffix in ("credential_deletion",):
                connection.execute(f"""CREATE TABLE {suffix} (
                    username TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL,
                    isolated_vault INTEGER NOT NULL DEFAULT 0)""")
            connection.execute("CREATE TABLE metadata_fetch (game_id INTEGER, kind TEXT)")
            connection.execute("PRAGMA user_version=28")
            connection.execute(
                "INSERT INTO account(username,fallback,isolated_vault) VALUES ('WalUser','',0)")
            self.assertTrue(wal_source.with_name("trophytracker.db-wal").exists())
            wal_target = self.paths.root / "wal-restored" / "trophytracker.db"
            restore_offline(wal_source, wal_target)
            with closing(sqlite3.connect(wal_target)) as db:
                self.assertEqual(db.execute("SELECT username FROM account").fetchall(),
                                 [("WalUser",)])
        finally:
            connection.close()
