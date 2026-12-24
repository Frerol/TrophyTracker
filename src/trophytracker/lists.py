"""Account list definitions, membership and blocked identity."""
from datetime import UTC, datetime

from .catalog import BLOCKED, _COMPLETION, _catalog_row
from .database import Database, read_time, timestamp
from .domain import CatalogRow, GameList
from .errors import ConflictError, NotFoundError, ValidationError


def _list(row) -> GameList:
    return GameList(row["id"], row["account_id"], row["name"], bool(row["blocked"]),
                    read_time(row["created_at"]))


class Lists:
    def __init__(self, db: Database) -> None:
        self._db = db

    def _blocked(self, db, account_id: int) -> GameList:
        if not db.execute("SELECT 1 FROM account WHERE id=?", (account_id,)).fetchone():
            raise NotFoundError("The account no longer exists.")
        row = db.execute("SELECT * FROM game_list WHERE account_id=? AND blocked=1", (account_id,)).fetchone()
        if row is None:
            name = "Blocked"
            suffix = 2
            while db.execute("SELECT 1 FROM game_list WHERE account_id=? AND name_key=?",
                             (account_id, name.casefold())).fetchone():
                name = f"Blocked ({suffix})"
                suffix += 1
            row = db.execute(
                """INSERT INTO game_list(account_id,name,name_key,blocked,created_at) VALUES (?,?,?,1,?)
                RETURNING *""", (account_id, name, name.casefold(), timestamp(datetime.now(UTC)))).fetchone()
        return _list(row)

    def blocked(self, account_id: int) -> GameList:
        with self._db.transaction(write=True) as db:
            return self._blocked(db, account_id)

    def definitions(self, account_id: int | None) -> tuple[GameList, ...]:
        if account_id is None:
            return ()
        with self._db.transaction(write=True) as db:
            self._blocked(db, account_id)
            return tuple(map(_list, db.execute(
                "SELECT * FROM game_list WHERE account_id=? ORDER BY blocked DESC,name_key,id",
                (account_id,))))

    def _owned(self, db, account_id: int, list_id: int) -> GameList:
        row = db.execute("SELECT * FROM game_list WHERE account_id=? AND id=?", (account_id, list_id)).fetchone()
        if row is None:
            raise NotFoundError("The list no longer exists.")
        return _list(row)

    def _name(self, db, account_id: int, name: str, except_id: int = 0) -> str:
        name = name.strip()
        if not name:
            raise ValidationError("Enter a list name.")
        if db.execute("SELECT 1 FROM game_list WHERE account_id=? AND name_key=? AND id<>?",
                      (account_id, name.casefold(), except_id)).fetchone():
            raise ConflictError("A list with that name already exists.")
        return name

    def create(self, account_id: int, name: str, *, created_at: datetime | None = None) -> GameList:
        with self._db.transaction(write=True) as db:
            self._blocked(db, account_id)
            name = self._name(db, account_id, name)
            return _list(db.execute(
                """INSERT INTO game_list(account_id,name,name_key,blocked,created_at) VALUES (?,?,?,0,?)
                RETURNING *""", (account_id, name, name.casefold(), timestamp(created_at))).fetchone())

    def rename(self, account_id: int, list_id: int, name: str) -> GameList:
        with self._db.transaction(write=True) as db:
            self._owned(db, account_id, list_id)
            name = self._name(db, account_id, name, list_id)
            return _list(db.execute("UPDATE game_list SET name=?,name_key=? WHERE id=? RETURNING *",
                                    (name, name.casefold(), list_id)).fetchone())

    def delete(self, account_id: int, list_id: int) -> None:
        with self._db.transaction(write=True) as db:
            if self._owned(db, account_id, list_id).blocked:
                raise ValidationError("The Blocked list cannot be deleted.")
            db.execute("DELETE FROM game_list WHERE id=?", (list_id,))

    def add(self, account_id: int, list_id: int, game_id: int, *, added_at: datetime | None = None) -> None:
        with self._db.transaction(write=True) as db:
            self._owned(db, account_id, list_id)
            if not db.execute("SELECT 1 FROM game WHERE id=? AND has_achievements=1", (game_id,)).fetchone():
                raise NotFoundError("The game has no local achievement set.")
            db.execute("INSERT OR IGNORE INTO membership VALUES (?,?,?)",
                       (list_id, game_id, timestamp(added_at)))

    def remove(self, account_id: int, list_id: int, game_id: int) -> None:
        with self._db.transaction(write=True) as db:
            self._owned(db, account_id, list_id)
            db.execute("DELETE FROM membership WHERE list_id=? AND game_id=?", (list_id, game_id))

    def games(self, account_id: int, list_id: int) -> tuple[CatalogRow, ...]:
        with self._db.transaction() as db:
            definition = self._owned(db, account_id, list_id)
            visible = "1" if definition.blocked else BLOCKED
            parameters = (list_id, account_id) if definition.blocked else (list_id, account_id, account_id)
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            return tuple(map(_catalog_row, db.execute(
                f"""SELECT g.*,{_COMPLETION} FROM game g JOIN membership m ON m.game_id=g.id AND m.list_id=?
                LEFT JOIN completion c ON c.game_id=g.id AND c.account_id=?
                WHERE g.has_achievements=1 AND {visible} ORDER BY casefold(g.title),g.id""", parameters)))

    def memberships(self, account_id: int, game_id: int) -> tuple[int, ...]:
        with self._db.transaction() as db:
            return tuple(row[0] for row in db.execute(
                """SELECT l.id FROM game_list l JOIN membership m ON m.list_id=l.id
                WHERE l.account_id=? AND m.game_id=? ORDER BY l.id""", (account_id, game_id)))
