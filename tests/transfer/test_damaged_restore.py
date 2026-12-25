"""Offline recovery and interruption checks for PLAN-SAFE-5."""
from contextlib import closing
from errno import ENOSPC
import os
from pathlib import Path
import shutil
import sqlite3
from unittest.mock import patch

from trophytracker.database import Database, _prune, verify_snapshot
from trophytracker.database_files import database_files, restore_marker
from trophytracker.errors import DatabaseDamageError, StorageError
from trophytracker.transfer import restore_offline

from tests.support import FoundationTest


def damage_table_page(path: Path, table: str) -> None:
    with closing(sqlite3.connect(path)) as db:
        root, = db.execute("SELECT rootpage FROM sqlite_schema WHERE name=?", (table,)).fetchone()
        size, = db.execute("PRAGMA page_size").fetchone()
    with path.open("r+b") as output:
        output.seek((root - 1) * size)
        output.write(b"\x00")


class DamagedRestoreTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.add_account("Alice")
        self.source = self.app.maintenance.backup(self.paths.backups / "restore.db")
        self.target = self.paths.database
        self.add_account("Bob")

    def damage_with_companions(self) -> dict[Path, bytes]:
        files = database_files(self.target)
        contents = (b"damaged header", b"old WAL", b"old index", b"old journal")
        for file, data in zip(files, contents, strict=True):
            file.write_bytes(data)
        return dict(zip(files, contents, strict=True))

    def assert_restored(self) -> None:
        self.assertFalse(restore_marker(self.target).exists())
        self.assertFalse(any(file.exists() for file in database_files(self.target)[1:]))
        with closing(sqlite3.connect(self.target)) as db:
            verify_snapshot(db)
            self.assertEqual(db.execute("SELECT username FROM account").fetchall(), [("Alice",)])

    def assert_kept(self, folder: Path, originals: dict[Path, bytes]) -> None:
        self.assertEqual(folder.parent, self.target.parent)
        self.assertEqual({file.name: file.read_bytes() for file in folder.iterdir()},
                         {file.name: data for file, data in originals.items()})
        if os.name != "nt":
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_damage_requires_consent_and_keeps_all_bytes_before_sqlite(self) -> None:
        """PLAN-SAFE-5 cancellation creates no files and consent keeps all companion bytes."""
        originals = self.damage_with_companions()
        tree = set(self.target.parent.rglob("*"))
        source_bytes = self.source.read_bytes()
        with self.assertRaises(DatabaseDamageError):
            restore_offline(self.source, self.target)
        self.assertEqual(set(self.target.parent.rglob("*")), tree)
        self.assertEqual({file: file.read_bytes() for file in originals}, originals)

        connect = sqlite3.connect

        def connect_only_to_copies(path, *args, **kwargs):
            self.assertNotEqual(Path(path), self.target)
            return connect(path, *args, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=connect_only_to_copies):
            kept = restore_offline(self.source, self.target, allow_damaged=True)
        self.assert_kept(kept, originals)
        self.assert_restored()
        self.assertEqual(self.source.read_bytes(), source_bytes)
        for number in range(6):
            (self.paths.backups / f"backup-{number}.db").touch()
        _prune(self.paths.backups)
        self.assert_kept(kept, originals)

    def test_readable_header_and_damaged_table(self) -> None:
        """PLAN-SAFE-5 detects page corruption in a database with a readable header."""
        damage_table_page(self.target, "account")
        before = self.target.read_bytes()
        with closing(sqlite3.connect(self.target)) as db:
            self.assertGreater(db.execute("PRAGMA user_version").fetchone()[0], 0)
        with self.assertRaises(DatabaseDamageError):
            restore_offline(self.source, self.target)
        kept = restore_offline(self.source, self.target, allow_damaged=True)
        self.assert_kept(kept, {self.target: before})
        self.assert_restored()

    def test_foreign_key_check_fails_without_sqlite_exception(self) -> None:
        """PLAN-SAFE-5 treats rows returned by the foreign-key check as damage."""
        with closing(sqlite3.connect(self.target)) as db:
            db.execute("INSERT INTO supported_hash VALUES (123, 'orphan')")
            db.commit()
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        with self.assertRaises(DatabaseDamageError):
            restore_offline(self.source, self.target)
        kept = restore_offline(self.source, self.target, allow_damaged=True)
        self.assertTrue((kept / self.target.name).is_file())
        self.assert_restored()

    def test_startup_opens_database_with_wal_and_foreign_key_violation(self) -> None:
        """PLAN-SAFE-5 startup opens readable data even when restore verification fails."""
        reopened = self.target.with_name("reopened.db")
        wal = database_files(self.target)[1]
        with closing(sqlite3.connect(self.target)) as db:
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("INSERT INTO supported_hash VALUES (123, 'orphan')")
            db.commit()
            shutil.copyfile(self.target, reopened)
            shutil.copyfile(wal, database_files(reopened)[1])
        database = Database(reopened)
        database.initialize()
        with database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM supported_hash").fetchone()[0], 1)
        with self.assertRaises(DatabaseDamageError):
            restore_offline(self.source, reopened)

    def test_startup_opens_database_with_unread_damaged_page_and_companion(self) -> None:
        """PLAN-SAFE-5 startup probes only the schema, even with companions present."""
        damage_table_page(self.target, "supported_hash")
        database_files(self.target)[1].touch()
        database = Database(self.target)
        database.initialize()
        with database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM account").fetchone()[0], 2)
        with self.assertRaises(DatabaseDamageError):
            restore_offline(self.source, self.target)

    def test_startup_skips_scratch_copy_when_temporary_storage_is_full(self) -> None:
        """PLAN-SAFE-5 startup can open the live database when scratch storage is full."""
        database_files(self.target)[1].touch()
        database = Database(self.target)
        with (
            patch("trophytracker.database.copy_database_files",
                  side_effect=OSError(ENOSPC, "No space left on device")) as copy,
            self.assertLogs("trophytracker.database", "WARNING") as logs,
        ):
            database.initialize()
        copy.assert_called_once()
        self.assertTrue(any("scratch" in line for line in logs.output))
        with database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM account").fetchone()[0], 2)

    def test_invalid_backup_is_rejected_before_inspecting_or_keeping_target(self) -> None:
        """PLAN-SAFE-5 and DATA-75 validate the backup even on a consented retry."""
        originals = self.damage_with_companions()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("INSERT INTO supported_hash VALUES (123, 'orphan')")
            db.commit()
        for consent in (False, True):
            with self.subTest(consent=consent):
                with patch("trophytracker.transfer.restore.verify_detached_database") as inspect:
                    with self.assertRaisesRegex(StorageError, "selected backup") as failure:
                        restore_offline(self.source, self.target, allow_damaged=consent)
                self.assertNotIsInstance(failure.exception, DatabaseDamageError)
                inspect.assert_not_called()
                self.assertEqual({file: file.read_bytes() for file in originals}, originals)
                self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])

    def test_locked_healthy_database_keeps_safety_copy_requirement(self) -> None:
        """PLAN-SAFE-2 and PLAN-SAFE-5 leave a locked database in use even with consent."""
        with closing(sqlite3.connect(self.target, isolation_level=None)) as locked:
            locked.execute("PRAGMA journal_mode=DELETE")
            locked.execute("BEGIN EXCLUSIVE")
            before = self.target.read_bytes()
            with self.assertRaisesRegex(StorageError, "verified safety copy") as failure:
                restore_offline(self.source, self.target, allow_damaged=True)
            self.assertNotIsInstance(failure.exception, DatabaseDamageError)
            self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])

    def test_healthy_unknown_and_newer_formats_use_verified_copy(self) -> None:
        """PLAN-SAFE-2 and PLAN-SAFE-5 retain verified copies for healthy formats."""
        for version in (0, 900):
            with self.subTest(version=version):
                self.target.unlink()
                with closing(sqlite3.connect(self.target)) as db:
                    db.execute("CREATE TABLE unfamiliar (id INTEGER)")
                    db.execute(f"PRAGMA user_version={version}")
                    db.commit()
                safety = restore_offline(self.source, self.target, allow_damaged=True)
                self.assertEqual(safety.parent, self.paths.backups / "pre-restore")
                with closing(sqlite3.connect(safety)) as db:
                    verify_snapshot(db)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
                self.assert_restored()
        self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])

    def test_damage_discovered_by_live_backup_keeps_pre_open_bytes(self) -> None:
        """PLAN-SAFE-5 preserves the consented files before a live backup touches SQLite."""
        before = self.target.read_bytes()

        def damage_during_backup(destination):
            if consent:
                self.target.write_bytes(b"changed by backup")
            raise DatabaseDamageError("Database verification found damage.")

        with patch("trophytracker.maintenance.DatabaseMaintenance.backup", side_effect=damage_during_backup):
            consent = False
            with self.assertRaises(DatabaseDamageError):
                restore_offline(self.source, self.target)
            self.assertEqual(list(self.target.parent.glob("damaged-database-*")), [])
            consent = True
            kept = restore_offline(self.source, self.target, allow_damaged=True)
        self.assert_kept(kept, {self.target: before})
        self.assert_restored()

    def test_only_damage_codes_allow_recovery(self) -> None:
        """PLAN-SAFE-5 classifies primary and extended SQLite result codes."""
        for code in (sqlite3.SQLITE_CORRUPT | (4 << 8), sqlite3.SQLITE_NOTADB,
                     sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY,
                     sqlite3.SQLITE_IOERR | (2 << 8), sqlite3.SQLITE_FULL):
            with self.subTest(code=code):
                error = sqlite3.DatabaseError("detail")
                error.sqlite_errorcode = code
                damage = code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
                with patch("trophytracker.database.Database._connect", side_effect=error):
                    with self.assertRaises(StorageError) as initialization:
                        Database(self.target).initialize()
                self.assertEqual(isinstance(initialization.exception, DatabaseDamageError), damage)
                with patch("trophytracker.transfer.restore.verify_detached_database", side_effect=error):
                    with self.assertRaises(StorageError) as restore:
                        restore_offline(self.source, self.target)
                self.assertEqual(isinstance(restore.exception, DatabaseDamageError), damage)

    def test_failed_preservation_cleans_only_new_files(self) -> None:
        """PLAN-SAFE-5 aborts if any original file cannot be copied or kept durably."""
        originals = self.damage_with_companions()
        prior = self.target.parent / "damaged-database-existing"
        prior.mkdir()
        (prior / "keep").touch()
        copy_file = shutil.copyfileobj
        for failed_file in originals:
            def fail_partway(reader, writer):
                if (Path(writer.name).parent.name.startswith("damaged-database-")
                        and Path(reader.name) == failed_file):
                    writer.write(b"partial")
                    raise OSError("copy failed")
                copy_file(reader, writer)

            with self.subTest(file=failed_file.name), patch.object(shutil, "copyfileobj", fail_partway):
                with self.assertRaisesRegex(StorageError, "Could not keep"):
                    restore_offline(self.source, self.target, allow_damaged=True)
                self.assertEqual({file: file.read_bytes() for file in originals}, originals)
                self.assertEqual(set(self.target.parent.glob("damaged-database-*")), {prior})
        failure_points = (
            ("mkdtemp", OSError("create failed")),
            ("sync_directory", OSError("sync failed")),
        )
        for operation, error in failure_points:
            with self.subTest(operation=operation), patch(
                f"trophytracker.transfer.restore.{operation}", side_effect=error
            ):
                with self.assertRaisesRegex(StorageError, "Could not keep"):
                    restore_offline(self.source, self.target, allow_damaged=True)
            self.assertEqual({file: file.read_bytes() for file in originals}, originals)
            self.assertTrue((prior / "keep").is_file())
            self.assertEqual(set(self.target.parent.glob("damaged-database-*")), {prior})
        with patch.object(os, "fsync", side_effect=OSError("flush failed")):
            with self.assertRaisesRegex(StorageError, "Could not keep"):
                restore_offline(self.source, self.target, allow_damaged=True)
        self.assertEqual({file: file.read_bytes() for file in originals}, originals)
        self.assertEqual(set(self.target.parent.glob("damaged-database-*")), {prior})

    def test_staging_and_marker_publication_fail_before_touching_originals(self) -> None:
        """PLAN-SAFE-5 keeps the originals through pre-publication failures."""
        import trophytracker.transfer.restore as recovery

        originals = self.damage_with_companions()
        for operation in ("TemporaryDirectory", "write_snapshot", "os.replace"):
            with self.subTest(operation=operation), patch(
                f"trophytracker.transfer.restore.{operation}", side_effect=OSError("failed")
            ):
                with self.assertRaisesRegex(StorageError, "Could not replace") as failure:
                    restore_offline(self.source, self.target, allow_damaged=True)
                kept = Path(str(failure.exception).splitlines()[3])
                self.assert_kept(kept, originals)
                self.assertFalse(restore_marker(self.target).exists())
                self.assertEqual({file: file.read_bytes() for file in originals}, originals)
        verify = recovery._verify_native_connection

        def fail_staged_verification(db):
            path = Path(db.execute("PRAGMA database_list").fetchone()[2])
            if path.parent.name.startswith(".restore-"):
                raise DatabaseDamageError("verification failed")
            verify(db)

        with patch.object(recovery, "_verify_native_connection", fail_staged_verification):
            with self.assertRaisesRegex(StorageError, "Could not replace") as failure:
                restore_offline(self.source, self.target, allow_damaged=True)
        self.assert_kept(Path(str(failure.exception).splitlines()[3]), originals)
        self.assertEqual({file: file.read_bytes() for file in originals}, originals)

    def test_failed_publication_or_cleanup_can_retry_with_original_bundle(self) -> None:
        """PLAN-SAFE-5 recovers after each companion deletion, replacement or marker cleanup fails."""
        unlink = Path.unlink
        replace = os.replace
        marker = restore_marker(self.target)
        points = (*database_files(self.target)[1:], self.target, marker)
        for path in points:
            with self.subTest(path=path.name):
                originals = self.damage_with_companions()

                def fail_unlink(file, *args, **kwargs):
                    if file == path:
                        raise OSError("unlink failed")
                    return unlink(file, *args, **kwargs)

                def fail_replace(source, destination):
                    if destination == path == self.target:
                        raise OSError("replace failed")
                    return replace(source, destination)

                with patch.object(Path, "unlink", fail_unlink), patch.object(os, "replace", fail_replace):
                    with self.assertRaisesRegex(StorageError, "Could not replace") as failure:
                        restore_offline(self.source, self.target, allow_damaged=True)
                kept = Path(str(failure.exception).splitlines()[3])
                self.assert_kept(kept, originals)
                self.assertTrue(marker.exists())
                self.assertTrue(self.target.is_file())
                with self.assertRaises(DatabaseDamageError):
                    Database(self.target).initialize()
                with self.assertRaises(DatabaseDamageError):
                    restore_offline(self.source, self.target)
                self.assertEqual(restore_offline(self.source, self.target, allow_damaged=True), kept)
                self.assert_restored()

    def test_retry_keeps_current_files_when_marker_cannot_identify_kept_database(self) -> None:
        """PLAN-SAFE-5 replaces an unusable marker while preserving prior kept folders."""
        prior = self.target.parent / "damaged-database-existing"
        prior.mkdir(mode=0o700)
        prior_contents = {self.target: b"previous recovery files"}
        (prior / self.target.name).write_bytes(prior_contents[self.target])
        marker = restore_marker(self.target)
        read_text = Path.read_text

        def unreadable(path, *args, **kwargs):
            if path == marker:
                raise PermissionError("cannot read marker")
            return read_text(path, *args, **kwargs)

        for contents in (b"../outside", b"\xff", b"damaged-database-removed", None):
            with self.subTest(contents=contents):
                originals = self.damage_with_companions()
                marker.write_bytes(contents if contents is not None else prior.name.encode())
                before = set(self.target.parent.glob("damaged-database-*"))
                with patch.object(Path, "read_text", unreadable if contents is None else read_text):
                    kept = restore_offline(self.source, self.target, allow_damaged=True)
                self.assertNotIn(kept, before)
                self.assertEqual(set(self.target.parent.glob("damaged-database-*")), before | {kept})
                self.assert_kept(prior, prior_contents)
                self.assert_kept(kept, originals)
                self.assert_restored()

    def test_interruption_with_wal_only_damage_cannot_start_an_empty_database(self) -> None:
        """PLAN-SAFE-5 the marker guards a main file whose entire schema was in the WAL."""
        wal_only = self.paths.root / "wal-only.db"
        with closing(sqlite3.connect(wal_only, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE child (id REFERENCES parent)")
            db.execute("INSERT INTO child VALUES (1)")
            main, wal = database_files(wal_only)[:2]
            originals = dict(zip(database_files(self.target)[:2], (main.read_bytes(), wal.read_bytes()),
                                 strict=True))
        for file, data in originals.items():
            file.write_bytes(data)
        replace = os.replace

        def interrupt(source, destination):
            if destination == self.target:
                raise KeyboardInterrupt
            return replace(source, destination)

        with patch.object(os, "replace", interrupt), self.assertRaises(KeyboardInterrupt):
            restore_offline(self.source, self.target, allow_damaged=True)
        self.assertEqual(self.target.read_bytes(), originals[self.target])
        self.assertFalse(any(file.exists() for file in database_files(self.target)[1:]))
        with self.assertRaisesRegex(DatabaseDamageError, "interrupted"):
            Database(self.target).initialize()
        self.assertEqual(self.target.read_bytes(), originals[self.target])
        kept = restore_offline(self.source, self.target, allow_damaged=True)
        self.assert_kept(kept, originals)
        self.assert_restored()

    def test_directory_sync_failures_preserve_recoverable_state(self) -> None:
        """PLAN-SAFE-5 keeps a recoverable database at each publication sync boundary."""
        from trophytracker.database_files import sync_directory

        for fail_at in (3, 4, 5, 6):
            with self.subTest(fail_at=fail_at):
                originals = self.damage_with_companions()
                syncs = 0

                def fail_sync(path):
                    nonlocal syncs
                    syncs += 1
                    if syncs == fail_at:
                        raise OSError("sync failure")
                    sync_directory(path)

                with patch("trophytracker.transfer.restore.sync_directory", side_effect=fail_sync):
                    with self.assertRaisesRegex(StorageError, "Could not replace") as failure:
                        restore_offline(self.source, self.target, allow_damaged=True)
                kept = Path(str(failure.exception).splitlines()[3])
                self.assert_kept(kept, originals)
                if fail_at == 6:
                    self.assert_restored()
                else:
                    with self.assertRaises(DatabaseDamageError):
                        Database(self.target).initialize()
                    self.assertEqual(restore_offline(self.source, self.target, allow_damaged=True), kept)
                    self.assert_restored()
