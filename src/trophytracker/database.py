"""SQLite lifecycle, transactions, and verified pre-upgrade snapshots."""
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from .errors import SchemaError, StorageError
from .schema import MIGRATIONS, SCHEMA_VERSION

_log = logging.getLogger(__name__)


def timestamp(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def read_time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def verify_snapshot(connection: sqlite3.Connection) -> None:
    result = [row[0] for row in connection.execute("PRAGMA integrity_check")]
    if result != ["ok"] or connection.execute("PRAGMA foreign_key_check").fetchone():
        raise StorageError("Database verification failed.")


def copy_database(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    """Copy a SQLite database without retrying indefinitely on a lock."""
    def check_status(status: int, _remaining: int, _total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise StorageError("The database is in use.")

    source.backup(target, progress=check_status)


def write_snapshot(source: sqlite3.Connection, destination: Path) -> Path:
    if source.in_transaction:
        raise StorageError("Finish the database transaction before backing up.")
    created = False
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        created = True
        os.close(descriptor)
        with closing(sqlite3.connect(destination)) as target:
            target.execute("PRAGMA synchronous=EXTRA")
            copy_database(source, target)
            target.execute("PRAGMA journal_mode=DELETE")
            verify_snapshot(target)
    except (OSError, sqlite3.Error, StorageError):
        if created:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                _log.warning("Could not remove the incomplete backup")
        raise StorageError("Could not create a verified backup.") from None
    _log.info("Created database backup %s", destination)
    return destination


def automatic_backup(source: sqlite3.Connection, directory: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return write_snapshot(source, directory / f"trophytracker-{stamp}-{uuid4().hex}.db")


def _prune(directory: Path) -> None:
    try:
        paths = sorted(directory.glob("*.db"),
                       key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        for path in paths[5:]:
            try:
                path.unlink()
            except OSError:
                _log.warning("Could not prune an old database backup")
    except OSError:
        _log.warning("Could not inspect database backups for pruning")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._thread = threading.local()
        self.credentials_lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA secure_delete=ON")
        except BaseException:
            connection.close()
            raise
        return connection

    def initialize(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(descriptor)
            with closing(self._connect()) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")}
                if version > SCHEMA_VERSION:
                    raise SchemaError("This database requires a newer TrophyTracker version.")
                if version == 0 and tables:
                    self._backup_before_upgrade(db)
                if (version or tables) and (
                    "tracker_format" not in tables or (version != 0 and version not in MIGRATIONS)
                ):
                    raise SchemaError("Unrecognized database. Use legacy import for historical data.")
                if 0 < version < SCHEMA_VERSION:
                    self._backup_before_upgrade(db)
                if version == 0:
                    self._apply(db, tuple(MIGRATIONS))
                else:
                    for target in MIGRATIONS:
                        if target > version:
                            self._apply(db, (target,))
                if db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                    raise StorageError("The database does not support WAL journal mode.")
        except (OSError, sqlite3.Error, StorageError) as error:
            _log.error("Database initialization failed")
            if isinstance(error, SchemaError):
                raise
            raise SchemaError("Could not initialize the database. Check storage access and restart.") from None

    def _backup_before_upgrade(self, db: sqlite3.Connection) -> None:
        directory = self.path.parent / "backups"
        automatic_backup(db, directory)
        _prune(directory)

    def _apply(self, db: sqlite3.Connection, versions: tuple[int, ...]) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            for version in versions:
                _log.info("Applying database migration %d", version)
                for statement in MIGRATIONS[version]:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={version}")
            db.commit()
        except BaseException:
            db.rollback()
            raise

    @property
    def in_transaction(self) -> bool:
        return getattr(self._thread, "connection", None) is not None

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        current = getattr(self._thread, "connection", None)
        if current is not None:
            if write and not self._thread.write:
                raise StorageError("A read transaction cannot be promoted to a write.")
            current.execute("SAVEPOINT repository_call")
            try:
                yield current
            except BaseException:
                current.execute("ROLLBACK TO repository_call")
                raise
            finally:
                current.execute("RELEASE repository_call")
            return
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                self._thread.connection = connection
                self._thread.write = write
                try:
                    yield connection
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    self._thread.connection = None
        except sqlite3.Error:
            raise StorageError("A database operation failed.") from None

    def compact(self) -> None:
        if self.in_transaction:
            raise StorageError("Finish the database transaction before compacting.")
        try:
            with closing(self._connect()) as db:
                db.execute("VACUUM")
                if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise StorageError("Could not truncate the database journal.")
        except sqlite3.Error:
            raise StorageError("Could not compact the database.") from None
