"""Account selection, credential fallback, and deferred vault cleanup."""
from collections.abc import Callable
from datetime import UTC, datetime
import logging
from typing import Protocol

from .database import Database, read_time, timestamp
from .diagnostics import redactor
from .domain import Account, Credentials
from .errors import NotFoundError, StorageError, ValidationError
from .paths import AppPaths

_log = logging.getLogger(__name__)
VAULT_SERVICE = "Retrocheevos"
IMPORTED_VAULT_SERVICE = "TrophyTracker.Imported"


def _service(isolated: bool) -> str:
    return IMPORTED_VAULT_SERVICE if isolated else VAULT_SERVICE

_REMOVAL_COUNTS = (
    ("game completions", "completion"),
    ("installed ROMs", "rom"),
    ("ROM folders", "folder"),
    ("list definitions", "game_list"),
    ("badges", "award"),
    ("unlocked achievements", "unlock"),
    ("notifications", "notification"),
)


class Vault(Protocol):
    def get(self, service: str, username: str) -> str | None: ...
    def set(self, service: str, username: str, key: str) -> None: ...
    def delete(self, service: str, username: str) -> None:
        """Return if deleted or confirmed absent. Raise when the outcome is unknown."""


class KeyringVault:
    def get(self, service: str, username: str) -> str | None:
        import keyring

        return keyring.get_password(service, username)

    def set(self, service: str, username: str, key: str) -> None:
        import keyring

        keyring.set_password(service, username, key)

    def delete(self, service: str, username: str) -> None:
        import keyring

        if keyring.get_password(service, username) is not None:
            keyring.delete_password(service, username)


def _account(row) -> Account:
    return Account(row["id"], row["username"], bool(row["active"]), read_time(row["last_sync"]))


class Accounts:
    def __init__(self, db: Database, vault: Vault, paths: AppPaths,
                 *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._db = db
        self._vault = vault
        self._paths = paths
        self._clock = clock

    def all(self) -> tuple[Account, ...]:
        with self._db.transaction() as db:
            return tuple(map(_account, db.execute("SELECT * FROM account ORDER BY username COLLATE NOCASE,id")))

    def active(self) -> Account | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM account WHERE active=1").fetchone()
            return _account(row) if row else None

    def get(self, account_id: int) -> Account:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM account WHERE id=?", (account_id,)).fetchone()
            if row is None:
                raise NotFoundError("The account no longer exists.")
            return _account(row)

    def credentials(self, account_id: int) -> Credentials:
        with self._db.credentials_lock:
            with self._db.transaction() as db:
                row = db.execute("SELECT * FROM account WHERE id=?", (account_id,)).fetchone()
                if row is None:
                    raise NotFoundError("The account no longer exists.")
            key = row["fallback"]
            if not key:
                try:
                    key = self._vault.get(_service(row["isolated_vault"]), row["username"]) or ""
                except Exception:
                    _log.warning("Could not read from the credential vault")
            redactor.register(key)
            return Credentials(_account(row), key)

    def _require_outer_commit(self) -> None:
        if self._db.in_transaction:
            raise StorageError("Account changes require an independent transaction.")

    def save(self, username: str, key: str, *, activate: bool = False) -> Account:
        self._require_outer_commit()
        username, key = username.strip(), key.strip()
        if not username or not key:
            raise ValidationError("Username and API key are both required.")
        redactor.register(key)
        with self._db.credentials_lock:
            with self._db.transaction(write=True) as db:
                row = db.execute(
                    """INSERT INTO account(username,fallback,isolated_vault)
                    VALUES (?,?,EXISTS(SELECT 1 FROM isolated_username WHERE username=?))
                    ON CONFLICT(username) DO UPDATE SET fallback=excluded.fallback RETURNING id,isolated_vault""",
                    (username, key, username)).fetchone()
                account_id = row["id"]
                db.execute("DELETE FROM credential_deletion WHERE username=?", (username,))
                if activate:
                    db.execute("UPDATE account SET active=0 WHERE active=1")
                    db.execute("UPDATE account SET active=1 WHERE id=?", (account_id,))
            _log.info("Saved account %d", account_id)
            if self._move(account_id, username, key, row["isolated_vault"]):
                self._compact()
            self._retry_deletions()
            return self.get(account_id)

    def activate(self, account_id: int) -> Account:
        self._require_outer_commit()
        with self._db.credentials_lock:
            with self._db.transaction(write=True) as db:
                self.get(account_id)
                db.execute("UPDATE account SET active=0 WHERE active=1")
                db.execute("UPDATE account SET active=1 WHERE id=?", (account_id,))
            self._retry_deletions()
            return self.get(account_id)

    def sign_out(self) -> None:
        self._require_outer_commit()
        with self._db.credentials_lock:
            with self._db.transaction(write=True) as db:
                db.execute("UPDATE account SET active=0 WHERE active=1")
            self._retry_deletions()

    def removal_counts(self, account_id: int) -> dict[str, int]:
        with self._db.transaction() as db:
            self.get(account_id)
            counts = {
                label: db.execute(f"SELECT count(*) FROM {table} WHERE account_id=?",
                                  (account_id,)).fetchone()[0]
                for label, table in _REMOVAL_COUNTS
            }
            counts["list entries"] = db.execute(
                """SELECT count(*) FROM membership JOIN game_list ON game_list.id=membership.list_id
                WHERE game_list.account_id=?""", (account_id,)).fetchone()[0]
            return {label: count for label, count in counts.items() if count}

    def remove(self, account_id: int) -> None:
        """Remove a confirmed account and schedule vault cleanup."""
        self._require_outer_commit()
        with self._db.credentials_lock:
            with self._db.transaction(write=True) as db:
                account = self.get(account_id)
                rom_ids = [row[0] for row in db.execute("SELECT id FROM rom WHERE account_id=?", (account_id,))]
                isolated = db.execute("SELECT isolated_vault FROM account WHERE id=?", (account_id,)).fetchone()[0]
                db.execute("DELETE FROM account WHERE id=?", (account_id,))
                db.execute("INSERT OR REPLACE INTO credential_deletion VALUES (?,?,?)",
                           (account.username, timestamp(self._clock()), isolated))
            _log.info("Removed account %d", account_id)
            for rom_id in rom_ids:
                try:
                    self._paths.local_cover(rom_id).unlink(missing_ok=True)
                except OSError:
                    _log.warning("Could not delete a user cover for ROM %d", rom_id)
            self._retry_deletions()

    def reconcile(self) -> int:
        self._require_outer_commit()
        with self._db.credentials_lock:
            with self._db.transaction() as db:
                rows = db.execute("SELECT id,username,fallback,isolated_vault FROM account WHERE fallback<>''").fetchall()
            moved = 0
            for account_id, username, key, isolated in rows:
                moved += self._move(account_id, username, key, isolated)
            if moved:
                self._compact()
            self._retry_deletions()
            return moved

    def _move(self, account_id: int, username: str, key: str, isolated: bool) -> bool:
        redactor.register(key)
        try:
            self._vault.set(_service(isolated), username, key)
        except Exception:
            _log.warning("Credential vault write deferred")
            return False
        try:
            with self._db.transaction(write=True) as db:
                return bool(db.execute("UPDATE account SET fallback='' WHERE id=? AND fallback=?",
                                       (account_id, key)).rowcount)
        except StorageError:
            _log.warning("Clearing the database credential fallback was deferred")
            return False

    def _compact(self) -> None:
        try:
            self._db.compact()
        except StorageError:
            _log.warning("Could not compact the database after credential migration")

    def _retry_deletions(self) -> None:
        try:
            with self._db.transaction() as db:
                deletions = db.execute("SELECT username,isolated_vault FROM credential_deletion").fetchall()
            for username, isolated in deletions:
                with self._db.transaction(write=True) as db:
                    if db.execute("SELECT 1 FROM account WHERE username=?", (username,)).fetchone() is None:
                        try:
                            self._vault.delete(_service(isolated), username)
                        except Exception:
                            _log.warning("Credential vault deletion deferred")
                            continue
                    db.execute("DELETE FROM credential_deletion WHERE username=?", (username,))
        except StorageError:
            _log.warning("Could not update deferred credential deletions")
