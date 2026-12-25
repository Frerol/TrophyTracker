"""Offline verified restore of native database backups."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
import os
import shutil
import sqlite3
from tempfile import TemporaryDirectory, mkdtemp
from uuid import uuid4

from ..database import (
    Database, copy_database, is_database_damage, verify_detached_database, verify_snapshot,
    write_snapshot,
)
from ..database_files import (
    copy_database_files, database_files, file_signature, restore_marker, sync_directory,
)
from ..errors import DatabaseDamageError, StorageError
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


@contextmanager
def _verified_source(source: Path, target: Path) -> Iterator[sqlite3.Connection]:
    if not source.is_file():
        raise StorageError("Choose an existing backup file to restore.")
    if _same_file(source, target):
        raise StorageError("The restore source and target must be different files.")
    with ExitStack() as stack:
        try:
            reader = stack.enter_context(snapshot_database(source, label="backup file"))
            _verify_native_connection(reader)
        except DatabaseDamageError:
            raise StorageError("The selected backup failed database verification.") from None
        yield reader


def validate_restore_source(source: Path, target: Path) -> None:
    """Check that a backup can be restored without opening the current database."""
    with _verified_source(source, target):
        pass


def restore_offline(source: Path, target: Path, *, allow_damaged: bool = False) -> Path | None:
    """Replace *target* with a verified copy of the native backup *source*.

    The caller owns exclusive application access to the target data root.
    Set *allow_damaged* only after the user consents to replacing a damaged
    database. Return a verified safety copy or a folder of kept damaged files.
    """
    source, target = Path(source), Path(target)
    created_target = False
    safety_copy = None
    try:
        with _verified_source(source, target) as reader:
            target_exists = file_signature(target) is not None
            if target_exists and not target.is_file():
                raise StorageError("The restore target is not a database file.")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                raise StorageError("Could not create the restore target directory.") from None
            kept_before_backup = None
            try:
                if file_signature(restore_marker(target)) is not None:
                    raise DatabaseDamageError("The previous database restore was interrupted.")
                if target_exists:
                    verify_detached_database(target)
                    if allow_damaged:
                        # A live backup can encounter damage the scratch copy did
                        # not see. Capture the files before opening SQLite there.
                        kept_before_backup = _keep_damaged_files(target)
                    destination = (target.parent / "backups" / "pre-restore"
                                   / f"trophytracker-{uuid4().hex}.db")
                    safety_copy = DatabaseMaintenance(Database(target)).backup(destination)
            except (OSError, sqlite3.Error, StorageError) as error:
                if not is_database_damage(error):
                    raise StorageError("Restore stopped because a verified safety copy could not be "
                                       "saved. Your current data is still in use.") from None
                if not allow_damaged:
                    raise DatabaseDamageError("The current database is damaged.") from None
                kept, kept_before_backup = kept_before_backup, None
                return _restore_damaged(reader, target, kept=kept)
            finally:
                if kept_before_backup is not None:
                    shutil.rmtree(kept_before_backup, ignore_errors=True)
            if not target_exists:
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
        if isinstance(error, DatabaseDamageError) and not created_target and safety_copy is None:
            raise
        if created_target:
            _remove_created(target)
        message = str(error) if isinstance(error, StorageError) else "Could not restore the database backup."
        if safety_copy is not None:
            message += f"\n\nSafety copy saved to:\n{safety_copy}\n\nKeep this file private."
        raise StorageError(message) from None
    return safety_copy


def damaged_files_notice(folder: Path) -> str:
    return f"Damaged database files saved in:\n{folder}\n\nKeep this folder private."


def _keep_damaged_files(target: Path) -> Path:
    folder = Path(mkdtemp(prefix="damaged-database-", dir=target.parent))
    try:
        copy_database_files(target, folder, durable=True)
        sync_directory(folder)
        sync_directory(folder.parent)
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def _restore_damaged(reader: sqlite3.Connection, target: Path, *, kept: Path | None = None) -> Path:
    marker = restore_marker(target)
    try:
        pending = file_signature(marker) is not None
        if pending:
            kept = _read_kept_folder(marker, target)
            pending = kept is not None
        if kept is None:
            kept = _keep_damaged_files(target)

        with TemporaryDirectory(prefix=".restore-", dir=target.parent) as directory:
            staging = Path(directory)
            restored = write_snapshot(reader, staging / target.name)
            with closing(sqlite3.connect(restored)) as db:
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise StorageError("Could not finalize the replacement database.")
                _verify_native_connection(db)

            if not pending:
                staged_marker = staging / marker.name
                with staged_marker.open("x", encoding="utf-8") as output:
                    output.write(kept.name)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(staged_marker, marker)
                sync_directory(target.parent)

            # Keep the main file in place. The marker blocks SQLite from
            # opening it if we stop after removing any companion.
            for companion in database_files(target)[1:]:
                companion.unlink(missing_ok=True)
            sync_directory(target.parent)
            os.replace(restored, target)
            sync_directory(target.parent)
            marker.unlink()
            sync_directory(target.parent)
    except (OSError, sqlite3.Error, StorageError):
        if kept is None:
            raise StorageError("Could not keep the damaged database files. Restore stopped.") from None
        raise StorageError(f"Could not replace the damaged database.\n\n{damaged_files_notice(kept)}") from None
    return kept


def _read_kept_folder(marker: Path, target: Path) -> Path | None:
    try:
        name = marker.read_text(encoding="utf-8")
        if name.startswith("damaged-database-") and Path(name).name == name:
            folder = target.parent / name
            if (folder / target.name).is_file():
                return folder
    except (OSError, UnicodeError):
        pass
    return None


def _remove_created(target: Path) -> None:
    for path in database_files(target):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
