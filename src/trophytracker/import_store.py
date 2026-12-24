"""Native write boundary for normalized historical records.

Source parsing, ID mapping, and filesystem staging belong to the legacy package.
"""
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PureWindowsPath
import os

from .database import Database, timestamp
from .diagnostics import redactor
from .domain import Award, MetadataFetch, Notification, ProfileStats, RomCopy
from .errors import StorageError, ValidationError
from .roms import _rom


def _historical_path_key(path: Path) -> str:
    raw_path = str(path)
    if PureWindowsPath(raw_path).is_absolute() and not path.is_absolute():
        return "windows:" + str(PureWindowsPath(raw_path)).casefold()
    return os.path.normcase(os.path.normpath(raw_path))


class ImportStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    @contextmanager
    def merge(self) -> Iterator[None]:
        """Group destination repository calls into one credential-serialized commit."""
        if self._db.in_transaction:
            raise StorageError("Legacy merge requires an independent transaction.")
        with self._db.credentials_lock, self._db.transaction(write=True):
            yield

    def account(self, username: str, key: str, active: bool,
                last_sync: datetime | None) -> int:
        if not username.strip():
            raise ValidationError("A source account has an empty username.")
        redactor.register(key)
        with self._db.credentials_lock, self._db.transaction(write=True) as db:
            row = db.execute("SELECT id FROM account WHERE username=?", (username,)).fetchone()
            if row is None:
                db.execute("INSERT OR IGNORE INTO isolated_username VALUES (?)", (username,))
                row = db.execute(
                    """INSERT INTO account(username,fallback,last_sync,isolated_vault)
                    VALUES (?,?,?,1) RETURNING id""", (username, key, timestamp(last_sync))).fetchone()
                db.execute("DELETE FROM credential_deletion WHERE username=?", (username,))
            elif last_sync is not None:
                db.execute("UPDATE account SET last_sync=COALESCE(last_sync,?) WHERE id=?",
                           (timestamp(last_sync), row[0]))
            if active:
                db.execute("""UPDATE account SET active=1 WHERE id=?
                              AND NOT EXISTS(SELECT 1 FROM account WHERE active=1)""", (row[0],))
            return row[0]

    def rom(self, record: RomCopy, *, present: frozenset[str]) -> RomCopy:
        """Merge mapped owner and game IDs. The source ROM ID is ignored."""
        raw_path = str(record.path)
        key = _historical_path_key(record.path)
        fields = {
            "console_id": record.console_id,
            "digest": record.digest.lower() if record.digest else None,
            "game_id": record.game_id,
            "detected_at": timestamp(record.detected_at),
            "last_launch": timestamp(record.last_launch),
            "size": record.fingerprint.size if record.fingerprint else None,
            "mtime_ns": record.fingerprint.mtime_ns if record.fingerprint else None,
            "manual": record.manual and record.game_id is not None,
        }
        if not present <= fields.keys():
            raise ValidationError("Unknown historical ROM fields.")
        with self._db.transaction(write=True) as db:
            db.execute("INSERT OR IGNORE INTO console(id,name) VALUES (?,?)",
                       (record.console_id, f"Console {record.console_id}"))
            old = db.execute("SELECT * FROM rom WHERE account_id IS ? AND path_key=?",
                             (record.account_id, key)).fetchone()
            if old is None:
                return _rom(db.execute(
                    """INSERT INTO rom(account_id,path,path_key,console_id,digest,game_id,detected_at,
                    last_launch,size,mtime_ns,manual) VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
                    (record.account_id, raw_path, key, *fields.values())).fetchone())
            if not present:
                return _rom(old)
            columns = sorted(present)
            assignments = ",".join(f"{column}=?" for column in columns)
            db.execute(f"UPDATE rom SET {assignments} WHERE id=?",
                       (*(fields[column] for column in columns), old["id"]))
            return _rom(db.execute("SELECT * FROM rom WHERE id=?", (old["id"],)).fetchone())

    def folder(self, account_id: int | None, path: Path, console_id: int | None) -> int:
        raw_path = str(path)
        key = _historical_path_key(path)
        with self._db.transaction(write=True) as db:
            if console_id is not None:
                db.execute("INSERT OR IGNORE INTO console(id,name) VALUES (?,?)",
                           (console_id, f"Console {console_id}"))
            row = db.execute("SELECT id FROM folder WHERE account_id IS ? AND path_key=?",
                             (account_id, key)).fetchone()
            if row is None:
                row = db.execute(
                    "INSERT INTO folder(account_id,path,path_key,console_id) VALUES (?,?,?,?) RETURNING id",
                    (account_id, raw_path, key, console_id)).fetchone()
            elif console_id is not None:
                db.execute("UPDATE folder SET console_id=? WHERE id=?", (console_id, row[0]))
            return row[0]

    def preference(self, account_id: int, key: str, value: str | None) -> None:
        """Preserve the historical row independently of global runtime settings."""
        with self._db.transaction(write=True) as db:
            db.execute("""INSERT INTO account_pref VALUES (?,?,?) ON CONFLICT(account_id,key)
                          DO UPDATE SET value=excluded.value""", (account_id, key, value))
            if key in {"window.width", "window.height", "window.maximized", "window.fullscreen",
                       "update.dismissed_version"} and value is not None:
                db.execute("""INSERT OR IGNORE INTO global_pref SELECT ?,? FROM account
                              WHERE id=? AND active=1""", (key, value, account_id))

    def metadata(self, record: MetadataFetch) -> None:
        with self._db.transaction(write=True) as db:
            db.execute(
                """INSERT INTO metadata_fetch VALUES (?,?,?,?) ON CONFLICT(game_id,kind) DO UPDATE
                SET outcome=excluded.outcome,checked_at=excluded.checked_at""",
                (record.game_id, record.kind, record.outcome, timestamp(record.checked_at)))

    def notification(self, account_id: int, record: Notification) -> None:
        with self._db.transaction(write=True) as db:
            db.execute(
                """INSERT INTO notification(account_id,kind,game_id,message,created_at,read)
                SELECT ?,?,?,?,?,? WHERE NOT EXISTS(
                    SELECT 1 FROM notification WHERE account_id=? AND kind=? AND game_id IS ?
                    AND message=? AND created_at IS ?) ON CONFLICT DO NOTHING""",
                (account_id, record.kind, record.game_id, record.message, timestamp(record.created_at),
                 record.read, account_id, record.kind, record.game_id, record.message, timestamp(record.created_at)))

    def hashes(self, game_id: int, digests: Iterable[str]) -> None:
        with self._db.transaction(write=True) as db:
            db.executemany("INSERT OR IGNORE INTO supported_hash VALUES (?,?)",
                           ((game_id, digest.strip().lower()) for digest in digests if digest.strip()))

    def profile(self, account_id: int, stats: ProfileStats, *, present: frozenset[str]) -> None:
        fields = {
            "points": stats.points,
            "hardcore_points": stats.hardcore_points,
            "true_points": stats.true_points,
            "games_beaten": stats.games_beaten,
            "games_mastered": stats.games_mastered,
            "average": stats.average,
            "synced_at": timestamp(stats.synced_at),
            "avatar": stats.avatar,
            "revision": stats.revision,
        }
        if not present <= fields.keys():
            raise ValidationError("Unknown historical profile fields.")
        with self._db.transaction(write=True) as db:
            db.execute("INSERT OR IGNORE INTO profile VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (account_id, *fields.values()))
            if present:
                columns = sorted(present)
                assignments = ",".join(f"{column}=?" for column in columns)
                db.execute(f"UPDATE profile SET {assignments} WHERE account_id=?",
                           (*(fields[column] for column in columns), account_id))

    def award(self, account_id: int, award: Award) -> None:
        with self._db.transaction(write=True) as db:
            row = db.execute("SELECT id FROM award WHERE account_id=? AND name=? ORDER BY id LIMIT 1",
                             (account_id, award.name)).fetchone()
            if row is None:
                db.execute("""INSERT INTO award(account_id,name,icon,kind,console_id,awarded_at,event,owned,progress)
                              VALUES (?,?,?,?,?,?,?,?,?)""",
                           (account_id, award.name, award.icon, award.kind, award.console_id,
                            timestamp(award.awarded_at), award.event, award.owned, award.progress))
            else:
                db.execute("""UPDATE award SET icon=COALESCE(?,icon),kind=COALESCE(?,kind),
                              console_id=COALESCE(?,console_id),awarded_at=COALESCE(?,awarded_at),
                              event=?,owned=?,progress=COALESCE(?,progress) WHERE id=?""",
                           (award.icon, award.kind, award.console_id, timestamp(award.awarded_at),
                            award.event, award.owned, award.progress, row[0]))
