"""Offline verified restore of native database backups."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import os
import sqlite3

from ..database import verify_snapshot
from ..errors import StorageError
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


def restore_offline(source: Path, target: Path) -> None:
    """Replace *target* with a verified copy of the native backup *source*.

    The caller owns exclusive application access to the target data root. The
    target and its WAL file are never unlinked before the SQLite copy succeeds.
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
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("Could not create the restore target directory.") from None
    try:
        with snapshot_database(source, label="backup file") as reader:
            _verify_native_connection(reader)
            if not target_existed:
                try:
                    descriptor = os.open(
                        target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except OSError:
                    raise StorageError("Could not create the restore target file.") from None
                os.close(descriptor)
                created_target = True
            with closing(sqlite3.connect(target, timeout=0.0)) as writer:
                reader.backup(writer)
        with closing(sqlite3.connect(target)) as restored:
            restored.row_factory = sqlite3.Row
            _verify_native_connection(restored)
    except StorageError:
        if created_target:
            _remove_created(target)
        raise
    except (sqlite3.Error, OSError):
        if created_target:
            _remove_created(target)
        raise StorageError("Could not restore the database backup.") from None


def _remove_created(target: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(target) + suffix).unlink(missing_ok=True)
        except OSError:
            pass
