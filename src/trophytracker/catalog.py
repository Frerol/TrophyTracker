"""Shared catalog and account-aware local search."""
from collections.abc import Iterable
from datetime import datetime, timedelta
import re
import sqlite3

from .console_names import OFFLINE_CONSOLE_NAMES, console_name, ensure_console, is_placeholder
from .database import Database, read_time, timestamp
from .domain import (Achievement, CatalogFilter, CatalogRow, Completion, Console, Game,
                     GameType, MetadataFetch, MetadataKind, Outcome)
from .errors import NotFoundError, ValidationError

BROWSABLE = "g.has_achievements=1 AND g.console_id NOT IN (101,102) AND instr(lower(g.title),'[subset')=0"
BLOCKED = """NOT EXISTS(SELECT 1 FROM membership m JOIN game_list l ON l.id=m.list_id
                         WHERE l.account_id=? AND l.blocked=1 AND m.game_id=g.id)"""
_COMPLETION = "c.game_id AS completion_id,c.percentage,c.award,c.unlocked,c.total,c.synced_at"
_LIST_PREFIX = "catalog.game_list."
_REGISTRY = "catalog.console_registry"


def _game(row: sqlite3.Row) -> Game:
    return Game(row["id"], row["console_id"], row["title"], row["icon"], bool(row["has_achievements"]),
                row["genre"], row["median_seconds"], row["median_samples"], read_time(row["catalog_sync"]),
                read_time(row["detail_sync"]), GameType(row["game_type"]))


def _completion(row: sqlite3.Row) -> Completion:
    return Completion(row["game_id"], row["percentage"], row["award"], row["unlocked"],
                      row["total"], read_time(row["synced_at"]))


def _catalog_row(row: sqlite3.Row) -> CatalogRow:
    completion = None
    if row["completion_id"] is not None:
        completion = Completion(row["id"], row["percentage"], row["award"], row["unlocked"],
                                row["total"], read_time(row["synced_at"]))
    return CatalogRow(_game(row), completion, bool(row["installed"]) if "installed" in row.keys() else False)


def classify_title(title: str) -> GameType:
    tags = re.match(r"\s*((?:~[^~]+~\s*)+)", title)
    if tags:
        recognized = {kind.value.casefold(): kind for kind in GameType if kind != GameType.RETAIL}
        for tag in re.findall(r"~([^~]+)~", tags[1]):
            if tag.strip().casefold() in recognized:
                return recognized[tag.strip().casefold()]
    return GameType.RETAIL


class Catalog:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save_consoles(self, consoles: Iterable[Console]) -> None:
        with self._db.transaction(write=True) as db:
            db.executemany(
                """INSERT INTO console VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET
                name=CASE WHEN ? THEN console.name ELSE excluded.name END,
                icon=COALESCE(excluded.icon,console.icon)""",
                ((item.id, console_name(item.id, item.name), item.icon,
                  is_placeholder(item.id, item.name)) for item in consoles))

    def consoles(self) -> tuple[Console, ...]:
        with self._db.transaction() as db:
            consoles = (Console(row["id"], console_name(row["id"], row["name"]), row["icon"])
                        for row in db.execute("SELECT id,name,icon FROM console"))
            return tuple(sorted(consoles, key=lambda item: (item.name.casefold(), item.id)))

    def save_registry(self, consoles: tuple[Console, ...]) -> None:
        with self._db.transaction(write=True) as db:
            self.save_consoles(consoles)
            db.execute("INSERT OR REPLACE INTO global_pref VALUES (?,?)",
                       (_REGISTRY, ",".join(str(item.id) for item in consoles)))

    def registry_ids(self) -> tuple[int, ...]:
        with self._db.transaction() as db:
            row = db.execute("SELECT value FROM global_pref WHERE key=?", (_REGISTRY,)).fetchone()
        return tuple(dict.fromkeys(int(value) for value in row[0].split(",") if value.isdecimal())) if row else ()

    def list_coverage(self) -> frozenset[int]:
        with self._db.transaction() as db:
            ids = {row[0] for row in db.execute("SELECT DISTINCT console_id FROM game WHERE catalog_sync IS NOT NULL")}
            ids.update(int(row[0][len(_LIST_PREFIX):]) for row in db.execute(
                "SELECT key FROM global_pref WHERE key GLOB ?", (_LIST_PREFIX + "[0-9]*",))
                if row[0][len(_LIST_PREFIX):].isdecimal())
        return frozenset(ids)

    def console_list_fetched_at(self, console_id: int) -> datetime | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT value FROM global_pref WHERE key=?", (f"{_LIST_PREFIX}{console_id}",)).fetchone()
        return read_time(row[0]) if row else None

    def system_console_ids(self, account_id: int) -> tuple[int, ...]:
        with self._db.transaction() as db:
            return tuple(row[0] for row in db.execute(
                """SELECT console_id FROM emulator
                UNION SELECT console_id FROM folder WHERE account_id=? AND console_id IS NOT NULL
                UNION SELECT console_id FROM rom WHERE account_id=? ORDER BY console_id""", (account_id, account_id)))

    def save_console_list(self, console_id: int, entries: tuple[tuple[Game, tuple[str, ...]], ...],
                          checked_at: datetime) -> None:
        with self._db.transaction(write=True) as db:
            ensure_console(db, console_id)
            self.save_games(game for game, _ in entries)
            for game, hashes in entries:
                self.replace_hashes(game.id, hashes, checked_at)
            db.execute("INSERT OR REPLACE INTO global_pref VALUES (?,?)",
                       (f"{_LIST_PREFIX}{console_id}", timestamp(checked_at)))

    def console_name(self, console_id: int, fallback: str | None = None) -> str:
        with self._db.transaction() as db:
            row = db.execute("SELECT name FROM console WHERE id=?", (console_id,)).fetchone()
        stored = row["name"] if row else None
        return console_name(console_id, fallback if is_placeholder(console_id, stored) else stored)

    def configurable_consoles(self) -> tuple[Console, ...]:
        consoles = {key: Console(key, name) for key, name in OFFLINE_CONSOLE_NAMES.items()}
        consoles.update((item.id, item) for item in self.consoles())
        return tuple(sorted(consoles.values(), key=lambda item: (item.name.casefold(), item.id)))

    def save_games(self, games: Iterable[Game]) -> None:
        with self._db.transaction(write=True) as db:
            for item in games:
                kind = classify_title(item.title) if item.game_type == GameType.RETAIL else item.game_type
                db.execute(
                    """INSERT INTO game(id,console_id,title,icon,has_achievements,genre,
                    median_seconds,median_samples,catalog_sync,detail_sync,game_type)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    console_id=excluded.console_id,title=excluded.title,
                    icon=COALESCE(excluded.icon,game.icon),
                    has_achievements=excluded.has_achievements,
                    genre=COALESCE(excluded.genre,game.genre),
                    median_seconds=COALESCE(excluded.median_seconds,game.median_seconds),
                    median_samples=CASE WHEN excluded.median_seconds IS NULL
                        THEN game.median_samples ELSE excluded.median_samples END,
                    catalog_sync=COALESCE(excluded.catalog_sync,game.catalog_sync),
                    detail_sync=COALESCE(excluded.detail_sync,game.detail_sync),game_type=excluded.game_type""",
                    (item.id, item.console_id, item.title, item.icon, item.has_achievements,
                     item.genre, item.median_seconds, item.median_samples, timestamp(item.catalog_sync),
                     timestamp(item.detail_sync), kind))
                if item.console_id == 101:
                    db.execute("INSERT OR IGNORE INTO event_discovery VALUES (?,0)", (item.id,))

    def game(self, game_id: int) -> Game | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM game WHERE id=?", (game_id,)).fetchone()
            return _game(row) if row else None

    def search(self, account_id: int | None, criteria: CatalogFilter = CatalogFilter(),
               *, limit: int | None = None, offset: int = 0) -> tuple[CatalogRow, ...]:
        if offset < 0 or (limit is not None and limit < 0):
            raise ValidationError("Invalid catalog page.")
        if criteria.explorer and account_id is None:
            return ()
        clauses = [BROWSABLE, BLOCKED]
        params = [account_id, account_id, account_id]
        if criteria.text.strip():
            clauses.append("instr(casefold(g.title),?)>0")
            params.append(criteria.text.strip().casefold())
        for column, values in (
            ("console_id", criteria.console_ids or (() if criteria.console_id is None else (criteria.console_id,))),
            ("game_type", criteria.game_types or (() if criteria.game_type is None else (criteria.game_type,))),
        ):
            if values:
                clauses.append(f"g.{column} IN ({','.join('?' for _ in values)})")
                params.extend(values)
        if criteria.installed_only:
            clauses.append("EXISTS(SELECT 1 FROM rom r WHERE r.account_id=? AND r.game_id=g.id)")
            params.append(account_id)
        list_ids = criteria.list_ids or (() if criteria.list_id is None else (criteria.list_id,))
        if list_ids:
            placeholders = ",".join("?" for _ in list_ids)
            clauses.append(f"""EXISTS(SELECT 1 FROM membership m JOIN game_list l ON l.id=m.list_id
                                  WHERE l.account_id=? AND l.blocked=0 AND l.id IN ({placeholders})
                                  AND m.game_id=g.id)""")
            params.extend((account_id, *list_ids))
        if criteria.max_median_seconds is not None:
            clauses.append("g.median_seconds<=?")
            params.append(criteria.max_median_seconds)
        if criteria.explorer:
            clauses.append("""COALESCE(c.percentage,0)<100 AND COALESCE(c.award,'') NOT IN
                              ('beaten-hardcore','beaten-softcore','completed','mastered')""")
        with self._db.transaction() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            rows = db.execute(
                f"""SELECT g.*,{_COMPLETION},
                EXISTS(SELECT 1 FROM rom r WHERE r.account_id=? AND r.game_id=g.id) AS installed
                FROM game g LEFT JOIN completion c ON c.game_id=g.id AND c.account_id=?
                WHERE {' AND '.join(clauses)} ORDER BY casefold(g.title),g.id LIMIT ? OFFSET ?""",
                (*params, -1 if limit is None else limit, offset))
            return tuple(map(_catalog_row, rows))

    def total(self) -> int:
        with self._db.transaction() as db:
            return db.execute(f"SELECT count(*) FROM game g WHERE {BROWSABLE}").fetchone()[0]

    def events(self, account_id: int | None) -> tuple[CatalogRow, ...]:
        with self._db.transaction() as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            return tuple(map(_catalog_row, db.execute(
                f"""SELECT g.*,{_COMPLETION} FROM game g
                LEFT JOIN completion c ON c.game_id=g.id AND c.account_id=? AND c.unlocked>0
                WHERE g.console_id=101 ORDER BY (COALESCE(c.unlocked,0)>0) DESC,
                CASE WHEN c.unlocked>0 THEN c.percentage END DESC,casefold(g.title),g.id""", (account_id,))))

    def save_achievements(self, game_id: int, definitions: Iterable[Achievement]) -> None:
        with self._db.transaction(write=True) as db:
            for item in definitions:
                if item.game_id != game_id:
                    raise ValidationError("Achievement belongs to a different game.")
                db.execute(
                    """INSERT INTO achievement VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    game_id=excluded.game_id,title=excluded.title,description=excluded.description,
                    points=excluded.points,badge=COALESCE(excluded.badge,achievement.badge)""",
                    (item.id, game_id, item.title, item.description, item.points, item.badge))

    def achievements(self, game_id: int) -> tuple[Achievement, ...]:
        with self._db.transaction() as db:
            return tuple(Achievement(*row) for row in db.execute(
                "SELECT * FROM achievement WHERE game_id=? ORDER BY id", (game_id,)))

    def hashes(self, game_id: int) -> tuple[str, ...]:
        with self._db.transaction() as db:
            return tuple(row[0].lower() for row in db.execute(
                "SELECT digest FROM supported_hash WHERE game_id=? ORDER BY digest", (game_id,)))

    def hash_matches(self, digest: str) -> tuple[Game, ...]:
        with self._db.transaction() as db:
            return tuple(map(_game, db.execute(
                """SELECT g.* FROM supported_hash h JOIN game g ON g.id=h.game_id
                WHERE h.digest=? AND g.has_achievements=1 ORDER BY g.id""", (digest.strip(),))))

    def _marker(self, db: sqlite3.Connection, game_id: int, kind: MetadataKind,
                outcome: Outcome, checked_at: datetime) -> None:
        if not db.execute("SELECT 1 FROM game WHERE id=?", (game_id,)).fetchone():
            raise NotFoundError("The game no longer exists.")
        db.execute("""INSERT INTO metadata_fetch VALUES (?,?,?,?)
                      ON CONFLICT(game_id,kind) DO UPDATE SET
                      outcome=excluded.outcome,checked_at=excluded.checked_at""",
                   (game_id, kind, outcome, timestamp(checked_at)))

    def replace_hashes(self, game_id: int, hashes: Iterable[str], checked_at: datetime | None) -> None:
        normalized = {item.strip().lower() for item in hashes if item.strip()}
        with self._db.transaction(write=True) as db:
            db.execute("DELETE FROM supported_hash WHERE game_id=?", (game_id,))
            db.executemany("INSERT INTO supported_hash VALUES (?,?)",
                           ((game_id, digest) for digest in sorted(normalized)))
            if checked_at is not None:
                self._marker(db, game_id, MetadataKind.HASHES,
                             Outcome.VALUE if normalized else Outcome.EMPTY, checked_at)

    def record_median(self, game_id: int, seconds: int | None, samples: int | None,
                      checked_at: datetime) -> None:
        if (seconds is not None and seconds < 0) or (samples is not None and samples < 0):
            raise ValidationError("Median time and sample count must be nonnegative.")
        with self._db.transaction(write=True) as db:
            self._marker(db, game_id, MetadataKind.MEDIAN,
                         Outcome.EMPTY if seconds is None else Outcome.VALUE, checked_at)
            db.execute("UPDATE game SET median_seconds=?,median_samples=? WHERE id=?",
                       (seconds, samples if seconds is not None else None, game_id))

    def record_failure(self, game_id: int, kind: MetadataKind, checked_at: datetime) -> None:
        with self._db.transaction(write=True) as db:
            self._marker(db, game_id, kind, Outcome.FAILED, checked_at)

    def metadata_fetch(self, game_id: int, kind: MetadataKind) -> MetadataFetch | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT outcome,checked_at FROM metadata_fetch WHERE game_id=? AND kind=?",
                             (game_id, kind)).fetchone()
        if row and (checked := read_time(row["checked_at"])) is not None:
            return MetadataFetch(game_id, kind, Outcome(row["outcome"]), checked)
        return None

    def backfill_queue(self, account_id: int, kind: MetadataKind, now: datetime, *,
                       force: bool = False) -> tuple[int, ...]:
        with self._db.transaction() as db:
            rows = db.execute(
                f"""SELECT g.id,m.outcome,m.checked_at,g.median_seconds,
                EXISTS(SELECT 1 FROM supported_hash h WHERE h.game_id=g.id) AS has_hash
                FROM game g LEFT JOIN metadata_fetch m ON g.id=m.game_id AND m.kind=?
                WHERE {BROWSABLE}
                ORDER BY CASE WHEN EXISTS(SELECT 1 FROM rom r WHERE r.account_id=? AND r.game_id=g.id)
                    THEN 0 WHEN g.console_id IN (SELECT console_id FROM rom WHERE account_id=?)
                    THEN 1 ELSE 2 END,g.id""", (kind, account_id, account_id))
            eligible = []
            for row in rows:
                if not force and row["outcome"] != Outcome.FAILED:
                    populated = row["has_hash"] if kind == MetadataKind.HASHES else row["median_seconds"] is not None
                    if populated:
                        continue
                    checked = read_time(row["checked_at"])
                    if (row["outcome"] == Outcome.EMPTY and checked is not None
                            and (checked.utcoffset() is None) == (now.utcoffset() is None)
                            and now - checked < timedelta(days=30)):
                        continue
                eligible.append(row["id"])
            return tuple(eligible)

    def titles(self, console_id: int) -> tuple[str, ...]:
        """Titles of a console's games that have achievements."""
        with self._db.transaction() as db:
            return tuple(row[0] for row in db.execute(
                "SELECT title FROM game WHERE console_id=? AND has_achievements=1", (console_id,)))

    def missing_hash_consoles(self, account_id: int) -> tuple[int, ...]:
        with self._db.transaction() as db:
            return tuple(row[0] for row in db.execute(
                """SELECT DISTINCT r.console_id FROM rom r WHERE r.account_id=? AND r.game_id IS NULL
                AND r.digest IS NOT NULL AND NOT EXISTS(
                    SELECT 1 FROM game g JOIN supported_hash h ON h.game_id=g.id
                    WHERE g.console_id=r.console_id AND g.has_achievements=1) ORDER BY r.console_id""", (account_id,)))
