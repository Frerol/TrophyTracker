from contextlib import closing
from dataclasses import replace
from datetime import timedelta
import sqlite3
import unittest

from trophytracker.database import Database
from trophytracker.domain import Console, Fingerprint, Game, PlaySession
from trophytracker.errors import NotFoundError, ValidationError
from trophytracker.jobs import Cancellation
from trophytracker.transfer import Transfer, restore_offline

from .support import FoundationTest, NOW


class SessionRepositoryTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.alice = self.add_account("Alice")
        self.bob = self.add_account("Bob")
        self.app.catalog.save_consoles([Console(5, "Game Boy Advance")])
        self.app.catalog.save_games([Game(42, 5, "Summit")])
        path = self.paths.root / "Summit.gba"
        path.write_bytes(b"rom")
        stat = path.stat()
        self.copy = self.app.roms.save_scan(
            self.alice, path, 5, "abc", Fingerprint(stat.st_size, stat.st_mtime_ns),
            NOW, 42,
        )

    def start(self, account: int | None = None, *, game_id: int | None = 42,
              rom_id: int | None = None, title: str = "Summit",
              started_at=NOW, console_id: int = 5, emulator: str = "RetroArch") -> PlaySession:
        return self.app.sessions.start(
            self.alice if account is None else account, game_id,
            self.copy.id if rom_id is None else rom_id, title, console_id,
            emulator, started_at,
        )

    def test_start_finish_and_period_read_newest_first(self) -> None:
        """PLAN-SESSION-1: typed session repository starts, finishes and reads a period."""
        first = self.start(started_at=NOW)
        second = self.start(title="Later", game_id=None, rom_id=self.copy.id,
                            started_at=NOW + timedelta(hours=1))
        third = self.start(title="Newest", started_at=NOW + timedelta(hours=2), account=self.bob)
        self.assertIsNone(first.duration_seconds)
        self.assertEqual(first.started_at, NOW)
        self.assertIsNotNone(first.started_at.tzinfo)
        self.assertIsNotNone(first.started_at.utcoffset())
        self.assertEqual(self.app.sessions.finish(second, 120).duration_seconds, 120)
        self.assertEqual(self.app.sessions.finish(second, 999).duration_seconds, 120)
        self.assertIsNone(self.app.sessions.finish(replace(first, id=999_999), 10))
        reused = replace(first, started_at=first.started_at - timedelta(days=1))
        self.assertIsNone(self.app.sessions.finish(reused, 10))
        self.assertEqual(self.app.sessions.for_account(self.alice)[0].id, second.id)
        self.assertEqual(self.app.sessions.for_account(self.alice)[1].id, first.id)
        self.assertEqual([row.id for row in self.app.sessions.for_account(self.bob)], [third.id])
        window = self.app.sessions.for_account(
            self.alice, NOW, NOW + timedelta(hours=1),
        )
        self.assertEqual([row.id for row in window], [first.id])
        self.assertEqual(len(self.app.sessions.for_account(
            self.alice, None, NOW + timedelta(hours=2),
        )), 2)
        with self.assertRaises(ValidationError):
            self.app.sessions.finish(first, -1)
        with self.assertRaises(NotFoundError):
            self.app.sessions.start(999_999, 42, None, "Gone", 5, "RetroArch", NOW)

    def test_deleting_game_or_rom_keeps_session_history(self) -> None:
        """PLAN-SESSION-1: game and ROM deletion null references but retain the session."""
        session = self.start()
        self.app.sessions.finish(session, 300)
        with self.app.database.transaction(write=True) as db:
            db.execute("DELETE FROM game WHERE id=42")
        kept = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual((kept.id, kept.game_id, kept.rom_id, kept.title, kept.duration_seconds),
                         (session.id, None, self.copy.id, "Summit", 300))
        self.assertTrue(self.app.roms.forget_copy(self.alice, self.copy.id))
        kept = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual((kept.id, kept.game_id, kept.rom_id, kept.title, kept.console_id),
                         (session.id, None, None, "Summit", 5))
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_account_removal_counts_and_removes_only_its_sessions(self) -> None:
        """PLAN-SESSION-1: removing an account deletes its sessions and reports the count."""
        self.start(account=self.alice)
        self.start(account=self.bob, game_id=None, rom_id=None, title="Other")
        self.assertEqual(self.app.accounts.removal_counts(self.alice)["sessions"], 1)
        self.app.accounts.remove(self.alice)
        self.assertEqual(self.app.sessions.for_account(self.alice), ())
        self.assertEqual(len(self.app.sessions.for_account(self.bob)), 1)

    def test_backup_restore_and_portable_export_include_sessions(self) -> None:
        """PLAN-SESSION-1: full backups, restore and portable export contain sessions."""
        session = self.start()
        self.app.sessions.finish(session, 2400)
        transfer = Transfer(self.app, None)
        backup = transfer.backup(self.paths.root / "sessions-backup.db")
        export = transfer.export(Cancellation(), self.paths.root / "sessions-export.db")
        for path in (backup, export):
            with closing(sqlite3.connect(path)) as db:
                rows = db.execute(
                    """SELECT account_id,game_id,rom_id,title,console_id,emulator,started_at,
                    duration_seconds FROM play_session""",
                ).fetchall()
            self.assertEqual(rows, [(
                self.alice, 42, self.copy.id, "Summit", 5, "RetroArch",
                NOW.isoformat(), 2400,
            )])
        restored = self.paths.root / "restored.db"
        restore_offline(backup, restored)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM play_session").fetchone()[0], 1)

    def test_upgrade_from_previous_schema_preserves_data_and_adds_sessions(self) -> None:
        """PLAN-SESSION-1, DATA-83, DATA-84: migration 30 upgrades a version 29 database."""
        self.app.lists.create(self.alice, "Backlog")
        self.app.accounts.activate(self.alice)
        self.app.preferences.set("library.cover_size", 144)
        with self.app.database.transaction(write=True) as db:
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=29")
        Database(self.paths.database).initialize()
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 30)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM play_session").fetchone()[0], 0)
        self.assertEqual(self.app.accounts.get(self.alice).username, "Alice")
        self.assertEqual(self.app.roms.copy(self.alice, self.copy.id), self.copy)
        self.assertIn("Backlog", [item.name for item in self.app.lists.definitions(self.alice)])
        self.assertEqual(self.app.preferences.integer("library.cover_size", 128), 144)
        session = self.start()
        self.assertEqual(self.app.sessions.finish(session, 10).duration_seconds, 10)


if __name__ == "__main__":
    unittest.main()
