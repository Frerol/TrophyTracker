"""Indexed paths and folders, including matched library read models."""
from datetime import datetime
import logging
import os
from pathlib import Path
import re

from .catalog import BLOCKED, _COMPLETION, _catalog_row
from .database import Database, read_time, timestamp
from .domain import Fingerprint, LibraryEntry, LibraryStatus, RomCopy, RomFolder
from .errors import NotFoundError, StorageError, ValidationError
from .paths import AppPaths

_log = logging.getLogger(__name__)


def normalize_path(path: Path) -> Path:
    if not path.is_absolute():
        raise ValidationError("Choose an absolute ROM path.")
    return Path(os.path.normpath(path))


def rom_title(path: Path) -> str:
    title = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "", path.stem)
    return " ".join(re.sub(r"[_.]+", " ", title).split()) or path.stem


def _rom(row) -> RomCopy:
    fingerprint = None
    if row["size"] is not None and row["mtime_ns"] is not None:
        fingerprint = Fingerprint(row["size"], row["mtime_ns"])
    return RomCopy(row["id"], row["account_id"], Path(row["path"]), row["console_id"],
                   row["digest"], row["game_id"], read_time(row["detected_at"]),
                   read_time(row["last_launch"]), fingerprint, bool(row["manual"]))


def _folder(row) -> RomFolder:
    return RomFolder(row["id"], row["account_id"], Path(row["path"]), row["console_id"])


class Roms:
    def __init__(self, db: Database, paths: AppPaths) -> None:
        self._db = db
        self._paths = paths

    def _console(self, db, console_id: int | None) -> None:
        if console_id is not None:
            db.execute("INSERT OR IGNORE INTO console(id,name) VALUES (?,?)",
                       (console_id, f"Console {console_id}"))

    def folders(self, account_id: int) -> tuple[RomFolder, ...]:
        with self._db.transaction() as db:
            return tuple(map(_folder, db.execute(
                "SELECT * FROM folder WHERE account_id=? ORDER BY path_key", (account_id,))))

    def save_folder(self, account_id: int | None, path: Path, console_id: int | None = None) -> RomFolder:
        path = normalize_path(path)
        key = os.path.normcase(str(path))
        with self._db.transaction(write=True) as db:
            self._console(db, console_id)
            row = db.execute("SELECT id FROM folder WHERE account_id IS ? AND path_key=?",
                             (account_id, key)).fetchone()
            if row is not None:
                return _folder(db.execute("UPDATE folder SET path=?,console_id=? WHERE id=? RETURNING *",
                                          (str(path), console_id, row[0])).fetchone())
            return _folder(db.execute(
                "INSERT INTO folder(account_id,path,path_key,console_id) VALUES (?,?,?,?) RETURNING *",
                (account_id, str(path), key, console_id)).fetchone())

    def remove_folder(self, account_id: int, folder_id: int) -> None:
        with self._db.transaction(write=True) as db:
            db.execute("DELETE FROM folder WHERE id=? AND account_id=?", (folder_id, account_id))

    def copies(self, account_id: int, *, game_id: int | None = None) -> tuple[RomCopy, ...]:
        with self._db.transaction() as db:
            return tuple(map(_rom, db.execute(
                """SELECT * FROM rom WHERE account_id=? AND (? IS NULL OR game_id=?)
                ORDER BY path_key,id""", (account_id, game_id, game_id))))

    def copy(self, account_id: int, rom_id: int) -> RomCopy:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM rom WHERE id=? AND account_id=?", (rom_id, account_id)).fetchone()
            if row is None:
                raise NotFoundError("The ROM is no longer indexed for this account.")
            return _rom(row)

    def by_path(self, account_id: int, path: Path) -> RomCopy | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM rom WHERE account_id=? AND path_key=?",
                             (account_id, os.path.normcase(str(normalize_path(path))))).fetchone()
            return _rom(row) if row else None

    def save_scan(self, account_id: int, path: Path, console_id: int, digest: str | None,
                  fingerprint: Fingerprint, detected_at: datetime, game_id: int | None, *,
                  verification: bool = False) -> RomCopy:
        path = normalize_path(path)
        key = os.path.normcase(str(path))
        new_digest = digest.strip().lower() or None if digest else None
        with self._db.transaction(write=True) as db:
            if not db.execute("SELECT 1 FROM account WHERE id=?", (account_id,)).fetchone():
                raise NotFoundError("The account no longer exists.")
            self._console(db, console_id)
            old = db.execute("SELECT * FROM rom WHERE account_id=? AND path_key=?", (account_id, key)).fetchone()
            preserve = old is not None and old["manual"] and (
                verification or old["digest"] is None or new_digest is None or old["digest"].lower() == new_digest)
            manual = bool(preserve)
            match = old["game_id"] if preserve else game_id
            return _rom(db.execute(
                """INSERT INTO rom(account_id,path,path_key,console_id,digest,game_id,detected_at,size,mtime_ns,manual)
                VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(account_id,path_key) DO UPDATE SET
                path=excluded.path,console_id=excluded.console_id,digest=excluded.digest,game_id=excluded.game_id,
                detected_at=excluded.detected_at,size=excluded.size,mtime_ns=excluded.mtime_ns,manual=excluded.manual
                RETURNING *""", (account_id, str(path), key, console_id, new_digest, match,
                                 timestamp(detected_at), fingerprint.size, fingerprint.mtime_ns, manual)).fetchone())

    def set_match(self, account_id: int, rom_id: int, game_id: int | None, *, manual: bool) -> RomCopy:
        with self._db.transaction(write=True) as db:
            copy = self.copy(account_id, rom_id)
            if manual and not db.execute(
                "SELECT 1 FROM game WHERE id=? AND has_achievements=1 AND console_id=?",
                (game_id, copy.console_id)).fetchone():
                raise ValidationError("Choose a catalog game with achievements for this console.")
            return _rom(db.execute("UPDATE rom SET game_id=?,manual=? WHERE id=? RETURNING *",
                                   (game_id, manual, rom_id)).fetchone())

    def rematch_unmatched(self, account_id: int, rom_id: int, digest: str, game_id: int) -> bool:
        with self._db.transaction(write=True) as db:
            return bool(db.execute(
                """UPDATE rom SET game_id=? WHERE id=? AND account_id=? AND game_id IS NULL
                AND manual=0 AND digest=? COLLATE NOCASE""", (game_id, rom_id, account_id, digest)).rowcount)

    def record_launch(self, account_id: int, rom_id: int, launched_at: datetime) -> None:
        with self._db.transaction(write=True) as db:
            self.copy(account_id, rom_id)
            db.execute("UPDATE rom SET last_launch=? WHERE id=?", (timestamp(launched_at), rom_id))

    def _forget(self, account_id: int, *, rom_id: int | None = None, game_id: int | None = None) -> int:
        if self._db.in_transaction:
            raise StorageError("Forgetting ROMs requires an independent transaction.")
        with self._db.transaction(write=True) as db:
            ids = [row[0] for row in db.execute(
                """DELETE FROM rom WHERE account_id=? AND (id=? OR game_id=?) RETURNING id""",
                (account_id, rom_id, game_id))]
        for item in ids:
            try:
                self._paths.local_cover(item).unlink(missing_ok=True)
            except OSError:
                _log.warning("Could not delete the local cover for ROM %d", item)
        return len(ids)

    def forget_copy(self, account_id: int, rom_id: int) -> bool:
        return bool(self._forget(account_id, rom_id=rom_id))

    def forget_game(self, account_id: int, game_id: int) -> int:
        return self._forget(account_id, game_id=game_id)

    def entries(self, account_id: int | None, *, text: str = "", console_id: int | None = None,
                status: LibraryStatus = LibraryStatus.ALL) -> tuple[LibraryEntry, ...]:
        if account_id is None:
            return ()
        with self._db.transaction() as db:
            games = {row.game.id: row for row in map(_catalog_row, db.execute(
                f"""SELECT g.*,{_COMPLETION} FROM game g LEFT JOIN completion c
                ON c.game_id=g.id AND c.account_id=? WHERE g.has_achievements=1 AND {BLOCKED}
                AND EXISTS(SELECT 1 FROM rom r WHERE r.game_id=g.id AND r.account_id=?)""",
                (account_id, account_id, account_id)))}
            grouped = {}
            unmatched = []
            for item in self.copies(account_id):
                if item.game_id is None:
                    unmatched.append(LibraryEntry(rom_title(item.path), item.console_id, (item,)))
                elif item.game_id in games:
                    grouped.setdefault(item.game_id, []).append(item)
            matched = [LibraryEntry(games[gid].game.title, games[gid].game.console_id, tuple(copies),
                                    games[gid].game, games[gid].completion) for gid, copies in grouped.items()]
        entries = [item for item in matched + unmatched
                   if (console_id is None or item.console_id == console_id)
                   and _searches(item, text) and _matches_status(item, status)]
        return tuple(sorted(entries, key=lambda item: (item.title.casefold(), item.copies[0].id)))

    def continue_playing(self, account_id: int, limit: int) -> tuple[LibraryEntry, ...]:
        def recency(entry: LibraryEntry) -> float:
            dates = [copy.last_launch for copy in entry.copies if copy.last_launch]
            return max((date.toordinal() * 86400 + date.hour * 3600 + date.minute * 60
                        + date.second + date.microsecond / 1e6
                        - (offset.total_seconds() if (offset := date.utcoffset()) else 0)
                        for date in dates), default=float("-inf"))

        def ordering(entry: LibraryEntry) -> tuple[bool, float, float, str, int]:
            progress = entry.completion
            finished = progress is not None and (
                progress.percentage >= 100 or progress.award in {
                    "beaten-hardcore", "beaten-softcore", "completed", "mastered",
                })
            return (finished, -recency(entry), -(progress.percentage if progress else 0),
                    entry.title.casefold(), entry.copies[0].id)

        entries = [item for item in self.entries(account_id)
                   if item.game is None or item.completion is not None]
        return tuple(sorted(entries, key=ordering)[:max(0, limit)])


def _matches_status(entry: LibraryEntry, status: LibraryStatus) -> bool:
    if status == LibraryStatus.ALL:
        return True
    if status == LibraryStatus.MATCHED:
        return entry.game is not None
    if status == LibraryStatus.UNMATCHED:
        return entry.game is None
    progress = entry.completion
    if progress is None:
        return False
    if status == LibraryStatus.MASTERED:
        return progress.award == "mastered"
    if progress.award == "mastered":
        return False
    if progress.unlocked is not None and progress.total is not None:
        return 0 < progress.unlocked < progress.total
    return 0 < progress.percentage < 100


def _searches(entry: LibraryEntry, text: str) -> bool:
    needle = text.strip().casefold()
    return needle in entry.title.casefold() or any(
        needle in re.split(r"[/\\]", str(copy.path))[-1].casefold() for copy in entry.copies)
