"""Offline verified restore of native database backups."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import os
import sqlite3
from uuid import uuid4

from ..database import Database, copy_database, verify_snapshot
from ..errors import StorageError
from ..maintenance import DatabaseMaintenance
from ..schema import MIGRATIONS, SCHEMA_VERSION
from .snapshot import snapshot_database


def _same_file(source: Path, target: Path) -> bool:
    try:
        if source.resolve(strict=False) == target.resolve(strict=False):
            return True
        return source.exists() and target.exists() and os.path.samefile(source, target)
    except OSError:
        return False


def _verify_native_connection(connection: sqlite3.Connection) -> None:
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_schema WHERE type='table'")}
    if "tracker_format" not in tables:
        raise StorageError("The selected file is not a TrophyTracker backup.")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version < min(MIGRATIONS) or version > SCHEMA_VERSION:
        raise StorageError("The selected backup uses an unsupported database version.")
    verify_snapshot(connection)


def restore_offline(source: Path, target: Path) -> Path | None:
    """Replace *target* with a verified copy of the native backup *source*.

    The caller owns exclusive application access to the target data root. The
    target and its WAL file are never unlinked before the SQLite copy succeeds.
    Return the verified safety copy path when the target already existed.
    """
    source, target = Path(source), Path(target)
    if not source.exists() or not source.is_file():
        raise StorageError("Choose an existing backup file to restore.")
    if _same_file(source, target):
        raise StorageError("The restore source and target must be different files.")
    if target.exists() and not target.is_file():
        raise StorageError("The restore target is not a database file.")
    target_existed = target.exists()
    created_target = False
    safety_copy = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("Could not create the restore target directory.") from None
    try:
        with snapshot_database(source, label="backup file") as reader:
            _verify_native_connection(reader)
            if target_existed:
                destination = (target.parent / "backups" / "pre-restore"
                               / f"trophytracker-{uuid4().hex}.db")
                try:
                    safety_copy = DatabaseMaintenance(Database(target)).backup(destination)
                except StorageError:
                    raise StorageError("Restore stopped because a verified safety copy could not be "
                                       "saved. Your current data is still in use.") from None
            else:
                try:
                    descriptor = os.open(
                        target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except OSError:
                    raise StorageError("Could not create the restore target file.") from None
                os.close(descriptor)
                created_target = True
            try:
                with closing(sqlite3.connect(target, timeout=0.0)) as writer:
                    writer.execute("PRAGMA synchronous=FULL")
                    copy_database(reader, writer)
            except sqlite3.Error:
                raise StorageError("Could not copy the backup into the current database.") from None
        with closing(sqlite3.connect(target)) as restored:
            restored.row_factory = sqlite3.Row
            _verify_native_connection(restored)
    except (StorageError, sqlite3.Error, OSError) as error:
        if created_target:
            _remove_created(target)
        message = str(error) if isinstance(error, StorageError) else "Could not restore the database backup."
        if safety_copy is not None:
            message += f"\n\nSafety copy saved to:\n{safety_copy}\n\nKeep this file private."
        raise StorageError(message) from None
    return safety_copy


def _remove_created(target: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(target) + suffix).unlink(missing_ok=True)
        except OSError:
            pass
