"""Stored play sessions for launches started by TrophyTracker."""
from datetime import UTC, datetime

from .console_names import ensure_console
from .database import Database, read_time, timestamp
from .domain import PlaySession
from .errors import NotFoundError, ValidationError


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _session(row) -> PlaySession:
    return PlaySession(
        row["id"], row["account_id"], row["game_id"], row["rom_id"], row["title"],
        row["console_id"], row["emulator"], read_time(row["started_at"]),
        row["duration_seconds"],
    )


class Sessions:
    def __init__(self, db: Database) -> None:
        self._db = db

    def start(self, account_id: int, game_id: int | None, rom_id: int | None, title: str,
              console_id: int, emulator: str, started_at: datetime) -> PlaySession:
        moment = timestamp(_utc(started_at))
        with self._db.transaction(write=True) as db:
            if not db.execute("SELECT 1 FROM account WHERE id=?", (account_id,)).fetchone():
                raise NotFoundError("The account no longer exists.")
            ensure_console(db, console_id)
            row = db.execute(
                """INSERT INTO play_session(account_id,game_id,rom_id,title,console_id,emulator,
                started_at,duration_seconds) VALUES (?,?,?,?,?,?,?,NULL) RETURNING *""",
                (account_id, game_id, rom_id, title, console_id, emulator, moment)).fetchone()
            return _session(row)

    def finish(self, session: PlaySession, duration_seconds: int | None) -> PlaySession | None:
        """Complete the same session, not another that reused its ID after a restored backup."""
        if duration_seconds is not None and duration_seconds < 0:
            raise ValidationError("A session duration cannot be negative.")
        with self._db.transaction(write=True) as db:
            row = db.execute(
                "SELECT * FROM play_session WHERE id=? AND account_id=? AND started_at=?",
                (session.id, session.account_id, timestamp(_utc(session.started_at)))).fetchone()
            if row is None:
                return None
            if row["duration_seconds"] is None and duration_seconds is not None:
                row = db.execute(
                    """UPDATE play_session SET duration_seconds=? WHERE id=? AND duration_seconds IS NULL
                    RETURNING *""", (duration_seconds, session.id)).fetchone()
            return _session(row)

    def for_account(self, account_id: int, start: datetime | None = None,
                    end: datetime | None = None) -> tuple[PlaySession, ...]:
        clauses = ["account_id=?"]
        parameters: list[object] = [account_id]
        if start is not None:
            clauses.append("started_at>=?")
            parameters.append(timestamp(_utc(start)))
        if end is not None:
            clauses.append("started_at<?")
            parameters.append(timestamp(_utc(end)))
        where = " AND ".join(clauses)
        with self._db.transaction() as db:
            rows = db.execute(
                f"SELECT * FROM play_session WHERE {where} ORDER BY started_at DESC, id DESC",
                parameters,
            )
            return tuple(_session(row) for row in rows)
