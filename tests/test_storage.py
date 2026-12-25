from contextlib import closing
from datetime import datetime
import io
import logging
from pathlib import Path
import sqlite3
import sys
import threading
from unittest.mock import patch

from trophytracker.database import Database, read_time, write_snapshot
from trophytracker.diagnostics import configure_logging, redactor
from trophytracker.errors import SchemaError, StorageError
from trophytracker.paths import resolve_paths
from trophytracker.schema import MIGRATIONS

from .support import FoundationTest


class StorageTests(FoundationTest):
    def test_paths(self) -> None:
        """DATA-20 through DATA-23."""
        source = resolve_paths(packaged=False, source_root=self.paths.root)
        root = self.paths.root / ".local-data"
        self.assertEqual(source.database, root / "database/trophytracker.db")
        self.assertEqual(source.log, root / "logs/trophytracker.log")
        self.assertEqual(source.local_cover(9), root / "cache/local_covers/9.png")
        self.assertEqual(source.backups, root / "database/backups")
        self.assertEqual(source.exports, root / "database/exports")
        env = {"LOCALAPPDATA": str(self.paths.root / "local"),
               "XDG_DATA_HOME": str(self.paths.root / "xdg")}
        for platform, base, fallback in (
            ("linux", "xdg", ".local/share"),
            ("win32", "local", "AppData/Local"),
        ):
            with self.subTest(platform=platform), patch("trophytracker.paths.sys.platform", platform):
                self.assertEqual(resolve_paths(packaged=True, environ=env).root,
                                 self.paths.root / base / "TrophyTracker")
                self.assertEqual(resolve_paths(packaged=True, environ={}, home=self.paths.root).root,
                                 self.paths.root / fallback / "TrophyTracker")
                self.assertFalse((self.paths.root / base).exists())
        self.assertFalse(root.exists())

    def test_native_schema_and_legacy_datetime(self) -> None:
        """DATA-19, DATA-81, DATA-89."""
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 30)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(read_time("2026-01-01 12:00:00"), datetime(2026, 1, 1, 12))
        self.assertIsNone(read_time("not-a-date"))

    def test_newer_and_unknown_databases_unchanged(self) -> None:
        """DATA-82."""
        for version in (99, 0):
            path = self.paths.root / f"foreign-{version}.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE unfamiliar (id INTEGER)")
                db.execute(f"PRAGMA user_version={version}")
            original = path.read_bytes()
            with self.assertRaises(SchemaError):
                Database(path).initialize()
            self.assertEqual(path.read_bytes(), original)
            backups = list((path.parent / "backups").glob("*.db"))
            if version == 99:
                self.assertEqual(backups, [])
            else:
                self.assertEqual(len(backups), 1)
                with closing(sqlite3.connect(backups[0])) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM unfamiliar").fetchone()[0], 0)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

    def test_migration_backup_rollback_and_retry(self) -> None:
        """DATA-72, DATA-73, DATA-83, DATA-84, DATA-90."""
        account = self.add_account()
        with self.app.database.transaction(write=True) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE metadata_fetch")
            db.execute("DROP TABLE credential_deletion")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=26")
        broken = (*MIGRATIONS[27], "THIS IS INVALID")
        with patch.dict(MIGRATIONS, {27: broken}), self.assertRaises(SchemaError):
            self.app.database.initialize()
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 26)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='credential_deletion'").fetchone())
        self.app.database.initialize()
        backups = list(self.paths.backups.glob("*.db"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(self.app.accounts.get(account).username, "Alice")
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 26)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_backup_failure_does_not_migrate(self) -> None:
        """DATA-72."""
        with self.app.database.transaction(write=True) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE metadata_fetch")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=27")
        with patch("trophytracker.database.automatic_backup", side_effect=StorageError("failed")):
            with self.assertRaises(SchemaError):
                self.app.database.initialize()
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 27)

    def test_snapshot_checks_and_scrub(self) -> None:
        """DATA-67 through DATA-71, DATA-77, DATA-80."""
        self.vault.fail = True
        account = self.add_account()
        self.app.accounts.remove(account)
        self.add_account("Bob")
        with self.app.database.transaction(write=True) as db:
            with self.assertRaises(StorageError):
                write_snapshot(db, self.paths.root / "pending.db")
        staged = self.app.maintenance.backup()
        with self.assertRaises(StorageError):
            self.app.maintenance.backup(staged)
        self.app.maintenance.scrub_export_snapshot(staged)
        self.assertNotIn(b"test-key-12345", staged.read_bytes())
        with closing(sqlite3.connect(staged)) as db:
            self.assertEqual(db.execute("SELECT fallback FROM account").fetchone()[0], "")
            self.assertEqual(db.execute("SELECT count(*) FROM credential_deletion").fetchone()[0], 0)
        self.assertEqual(self.app.accounts.credentials(self.app.accounts.all()[0].id).key, "test-key-12345")
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM credential_deletion").fetchone()[0], 1)

    def test_log_formats_and_redacts_exception_chains(self) -> None:
        """DATA-24, DATA-25, DATA-27, SYNC-06."""
        stream = io.StringIO()
        logger = logging.getLogger("trophytracker")
        saved = (sys.excepthook, threading.excepthook, logger.level, logger.propagate)
        try:
            configure_logging(self.paths, stream=stream)
            redactor.register("sample+api1234")
            try:
                raise ValueError("sample+api1234 occurs twice sample+api1234")
            except ValueError:
                sys.excepthook(*sys.exc_info())
            logger.info("GET https://example.test/?y=sample%2Bapi1234&u=Alice")
            for content in (stream.getvalue(), self.paths.log.read_text(encoding="utf-8")):
                self.assertIn(" | CRITICAL | trophytracker | Uncaught Python exception", content)
                self.assertIn("Traceback", content)
                self.assertIn("*** occurs twice ***", content)
                self.assertNotIn("api1234", content)
            self.assertEqual(logger.handlers[1].maxBytes, 5 * 1024**2)
            self.assertEqual(logger.handlers[1].backupCount, 3)
        finally:
            sys.excepthook, threading.excepthook, level, logger.propagate = saved
            logger.setLevel(level)
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
                handler.close()

    def test_upgrade_retention_keeps_exports_separate(self) -> None:
        """DATA-73, DATA-78."""
        import os

        self.paths.backups.mkdir()
        self.paths.exports.mkdir()
        export = self.paths.exports / "portable.db"
        export.touch()
        for index in range(7):
            old = self.paths.backups / f"old-{index}.db"
            old.touch()
            os.utime(old, (index + 100, index + 100))
        with self.app.database.transaction(write=True) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE metadata_fetch")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=27")
        self.app.database.initialize()
        retained = {path.name for path in self.paths.backups.glob("*.db")}
        self.assertEqual(len(retained), 5)
        self.assertTrue({f"old-{index}.db" for index in range(3, 7)} <= retained)
        self.assertTrue(export.exists())

    def test_healthy_crash_capture_creates_empty_file(self) -> None:
        """DATA-26."""
        from trophytracker.diagnostics import enable_native_crash_log

        with patch("trophytracker.diagnostics._crash_file", None), patch(
            "trophytracker.diagnostics.faulthandler.enable"
        ) as enable:
            enable_native_crash_log(self.paths)
            enable_native_crash_log(self.paths)
            enable.assert_called_once()
            file = enable.call_args.kwargs["file"]
            self.assertFalse(file.closed)
            self.assertEqual(file.mode, "ab")
            file.close()
        self.assertEqual(self.paths.crash_log.read_bytes(), b"")
