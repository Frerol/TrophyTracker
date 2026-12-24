"""Typed preferences with explicit or currently displayed account ownership."""
import logging
import re

from .database import Database

_log = logging.getLogger(__name__)
_GLOBAL = frozenset({
    "window.maximized", "window.fullscreen", "window.width", "window.height",
    "update.dismissed_version",
})


class Preferences:
    def __init__(self, db: Database) -> None:
        self._db = db

    def text(self, key: str, default: str, *, account_id: int | None = None) -> str:
        with self._db.transaction() as db:
            if key in _GLOBAL:
                row = db.execute("SELECT value FROM global_pref WHERE key=?", (key,)).fetchone()
            else:
                row = db.execute(
                    """SELECT p.value FROM account_pref p JOIN account a ON a.id=p.account_id
                    WHERE p.key=? AND a.id=COALESCE(?,(SELECT id FROM account WHERE active=1))""",
                    (key, account_id)).fetchone()
        return row[0] if row is not None and row[0] is not None else default

    def boolean(self, key: str, default: bool, *, account_id: int | None = None) -> bool:
        return self.text(key, "1" if default else "0", account_id=account_id) == "1"

    def integer(self, key: str, default: int, *, account_id: int | None = None) -> int:
        value = self.text(key, str(default), account_id=account_id)
        try:
            if re.fullmatch(r"[+-]?[0-9]+", value.strip()):
                return int(value, 10)
        except ValueError:
            pass
        _log.warning("Malformed integer preference")
        return default

    def set(self, key: str, value: str | int | bool, *, account_id: int | None = None) -> None:
        text = str(int(value)) if isinstance(value, bool) else str(value)
        with self._db.transaction(write=True) as db:
            if key in _GLOBAL:
                db.execute("""INSERT INTO global_pref VALUES (?,?)
                              ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, text))
            else:
                db.execute(
                    """INSERT INTO account_pref
                    SELECT id,?,? FROM account WHERE id=COALESCE(?,(SELECT id FROM account WHERE active=1))
                    ON CONFLICT(account_id,key) DO UPDATE SET value=excluded.value""",
                    (key, text, account_id))
