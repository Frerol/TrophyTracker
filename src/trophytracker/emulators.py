"""Shared emulator configuration persistence."""
from pathlib import Path

from .database import Database
from .domain import EmulatorConfig
from .errors import ValidationError


class Emulators:
    def __init__(self, db: Database) -> None:
        self._db = db

    def all(self) -> tuple[EmulatorConfig, ...]:
        with self._db.transaction() as db:
            return tuple(EmulatorConfig(row[0], Path(row[1]), row[2], Path(row[3]) if row[3] else None,
                                        row[4], row[5])
                         for row in db.execute("SELECT * FROM emulator ORDER BY console_id"))

    def get(self, console_id: int) -> EmulatorConfig | None:
        return next((config for config in self.all() if config.console_id == console_id), None)

    def save(self, config: EmulatorConfig) -> None:
        if config.console_id < 1 or str(config.executable).strip() in ("", "."):
            raise ValidationError("A console and emulator executable are required.")
        with self._db.transaction(write=True) as db:
            db.execute("INSERT OR IGNORE INTO console(id,name) VALUES (?,?)",
                       (config.console_id, f"Console {config.console_id}"))
            db.execute(
                """INSERT INTO emulator VALUES (?,?,?,?,?,?) ON CONFLICT(console_id) DO UPDATE SET
                executable=excluded.executable,arguments=excluded.arguments,core=excluded.core,
                flatpak_id=excluded.flatpak_id,installation=excluded.installation""",
                (config.console_id, str(config.executable), config.arguments,
                 str(config.core) if config.core else None, config.flatpak_id or None,
                 config.installation if config.flatpak_id else None))

    def remove(self, console_id: int) -> None:
        with self._db.transaction(write=True) as db:
            db.execute("DELETE FROM emulator WHERE console_id=?", (console_id,))
