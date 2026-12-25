"""Database snapshot and maintenance entry points for the backup package."""
from contextlib import closing
from pathlib import Path
import sqlite3

from .database import Database, automatic_backup, is_database_damage, verify_snapshot, write_snapshot
from .errors import DatabaseDamageError, StorageError


class DatabaseMaintenance:
    def __init__(self, database: Database) -> None:
        self.database = database

    def backup(self, destination: Path | None = None) -> Path:
        if self.database.in_transaction:
            raise StorageError("Finish the transaction before backing up.")
        source = self.database.path
        try:
            with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
                if destination is None:
                    return automatic_backup(connection, source.parent / "backups")
                return write_snapshot(connection, destination)
        except (OSError, sqlite3.Error) as error:
            if is_database_damage(error):
                raise DatabaseDamageError("The current database is damaged.") from None
            raise StorageError("Could not open the database for backup.") from None

    def scrub_export_snapshot(self, path: Path) -> None:
        """Scrub a private, staged native snapshot before publication."""
        try:
            source = self.database.path
            if source.exists() and path.samefile(source):
                raise StorageError("Choose a separate staged export snapshot.")
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True,
                                         isolation_level=None)) as db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE account SET fallback=''")
                db.execute("DELETE FROM credential_deletion")
                db.commit()
                db.execute("VACUUM")
                if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise StorageError("Could not truncate the export journal.")
                db.execute("PRAGMA journal_mode=DELETE")
                verify_snapshot(db)
        except (OSError, sqlite3.Error):
            raise StorageError("Could not sanitize the staged export.") from None
