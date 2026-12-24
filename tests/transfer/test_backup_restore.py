from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import patch

from trophytracker.database import Database
from trophytracker.errors import Cancelled, StorageError, TrackerError
from trophytracker.jobs import Cancellation
from trophytracker.transfer import Transfer, restore_offline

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

    def test_restore_round_trip_replaces_contents_and_rejects_bad_sources(self) -> None:
        """DATA-74 through DATA-76."""
        account = self.add_account("Alice")
        backup = self.transfer.backup(self.paths.root / "native-backup.db")
        backup_bytes = backup.read_bytes()

        target = self.paths.root / "restored" / "database" / "trophytracker.db"
        restore_offline(backup, target)
        self.assertEqual(backup.read_bytes(), backup_bytes)
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 29)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute(
                "SELECT username FROM account").fetchall(), [("Alice",)])
            db.execute("INSERT INTO account(username,fallback,isolated_vault) VALUES ('Bob','',0)")
            db.commit()

        # Restore over an existing WAL-mode target with uncheckpointed data.
        live = sqlite3.connect(target, isolation_level=None)
        try:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("UPDATE account SET username='Changed' WHERE username='Alice'")
            restore_offline(backup, target)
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

    def test_restore_old_schema_upgrades_and_includes_wal_source(self) -> None:
        """DATA-75, DATA-76, LEGACY-1."""
        self.add_account("Alice")
        backup = self.transfer.backup(self.paths.root / "v28.db")
        with closing(sqlite3.connect(backup)) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE metadata_fetch")
            db.execute("DROP TABLE credential_deletion")
            db.execute("PRAGMA user_version=26")
            db.commit()
        old_target = self.paths.root / "old-target" / "trophytracker.db"
        restore_offline(backup, old_target)
        with closing(sqlite3.connect(old_target)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 26)
        database = Database(old_target)
        database.initialize()
        with database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 29)
            self.assertEqual(db.execute("SELECT username FROM account").fetchone()[0], "Alice")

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
