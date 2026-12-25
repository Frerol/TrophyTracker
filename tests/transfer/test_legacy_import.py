from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sqlite3
from unittest.mock import patch

from trophytracker.accounts import VAULT_SERVICE
from trophytracker.transfer.discovery import LEGACY_VAULT_SERVICE, discover_legacy_database
from trophytracker.domain import (CatalogFilter, Fingerprint, MetadataKind, Outcome,
                                  ProfileStats)
from trophytracker.errors import Cancelled, StorageError, TrackerError, ValidationError
from trophytracker.jobs import Cancellation
from trophytracker.transfer import LegacySource, Transfer

from tests.support import FoundationTest
from .support import (FakeLegacyVault, create_legacy_database, create_legacy_schema,
                      seed_version28)


class LegacyImportTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.legacy_vault = FakeLegacyVault()
        self.transfer = Transfer(self.app, self.legacy_vault)
        self.source_root = self.paths.root / "legacy"
        self.source_db = self.source_root / "database" / "retrocheevos.db"
        self.source_covers = self.source_root / "cache" / "local_covers"
        self.source_db.parent.mkdir(parents=True)
        self.source_covers.mkdir(parents=True)

    def source(self):
        return LegacySource(self.source_db, self.source_covers)

    def test_discovery_uses_historical_locations(self) -> None:
        """LEGACY-1 and the storage and vault erratum."""
        project = self.source_root
        local = self.paths.root / "windows"
        xdg = self.paths.root / "xdg"
        home = self.paths.root / "home"
        filename = self.source_db.name
        with (
            patch("trophytracker.transfer.discovery.__file__",
                  str(project / "src/trophytracker/transfer/discovery.py")),
            patch("trophytracker.transfer.discovery.Path.home", return_value=home),
            patch.dict(os.environ, {"LOCALAPPDATA": str(local), "XDG_DATA_HOME": str(xdg)},
                       clear=True),
        ):
            self.source_db.touch()
            with patch("trophytracker.transfer.discovery.sys.frozen", False, create=True):
                self.assertEqual(discover_legacy_database(), self.source_db.resolve())
            with patch("trophytracker.transfer.discovery.sys.frozen", True, create=True):
                self.assertEqual(discover_legacy_database(),
                                 local / LEGACY_VAULT_SERVICE / "database" / filename)
                del os.environ["LOCALAPPDATA"]
                self.assertEqual(discover_legacy_database(),
                                 xdg / LEGACY_VAULT_SERVICE / "database" / filename)
                del os.environ["XDG_DATA_HOME"]
                self.assertEqual(discover_legacy_database(),
                                 home / ".retrocheevos" / "database" / filename)

    def test_import_reconcile_and_remove_keep_legacy_vault_entries(self) -> None:
        """DATA-41, LEGACY-9–11 and the storage and vault erratum."""
        seed_version28(self.source_db).close()
        old_entries = {(LEGACY_VAULT_SERVICE, "Nora"): "legacy-nora",
                       (LEGACY_VAULT_SERVICE, "Bob"): "legacy-bob"}
        self.vault.values.update(old_entries)
        importer = Transfer(self.app, self.vault)
        importer.import_legacy(self.source(), Cancellation())
        self.assertEqual(self.vault.calls, [("get", LEGACY_VAULT_SERVICE, "Nora")])
        self.assertEqual(self.app.accounts.reconcile(), 2)
        self.assertEqual(self.vault.values["TrophyTracker", "Nora"], "legacy-nora")
        for account in self.app.accounts.all():
            self.app.accounts.remove(account.id)
        self.assertEqual(self.vault.values, old_entries)
        self.assertEqual([call for call in self.vault.calls if call[1] == LEGACY_VAULT_SERVICE],
                         [("get", LEGACY_VAULT_SERVICE, "Nora")])

    def test_full_version_28_import_is_idempotent_and_source_read_only(self) -> None:
        """LEGACY-1, LEGACY-9 through LEGACY-23."""
        connection = seed_version28(self.source_db)
        connection.close()
        self.legacy_vault.values[(LEGACY_VAULT_SERVICE, "Nora")] = "OLD-NORA-KEY"
        self.legacy_vault.values[(LEGACY_VAULT_SERVICE, "Bob")] = "WRONG-VAULT-KEY"
        (self.source_covers / "42.png").write_bytes(b"SOURCE-COVER-BYTES")
        before = {path: path.read_bytes() for path in self.source_db.parent.iterdir()}

        first = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual(first.accounts, 2)
        self.assertEqual(first.needs_key, 0)
        self.assertEqual(first.games, 2)
        self.assertEqual(first.installed_roms, 3)
        self.assertEqual(first.folders, 2)
        self.assertEqual(first.lists, 2)
        self.assertEqual(first.memberships, 2)
        self.assertEqual(first.completions, 1)
        self.assertEqual(first.preferences, 2)
        self.assertEqual(first.emulators, 1)
        self.assertEqual(first.covers, 1)
        self.assertEqual(self.legacy_vault.calls, [("Retrocheevos", "Nora")])
        self.assertEqual(self.vault.calls, [])
        self.assertEqual((self.source_covers / "42.png").read_bytes(), b"SOURCE-COVER-BYTES")
        self.assertEqual(
            {path: path.read_bytes() for path in self.source_db.parent.iterdir()}, before)

        accounts = self.app.accounts.all()
        self.assertEqual([account.username for account in accounts], ["Bob", "Nora"])
        nora = next(account for account in accounts if account.username == "Nora")
        bob = next(account for account in accounts if account.username == "Bob")
        self.assertTrue(nora.active)
        self.assertFalse(bob.active)
        self.assertEqual(nora.last_sync, datetime(2026, 2, 1, 10, 0))
        self.assertEqual(self.app.accounts.credentials(nora.id).key, "OLD-NORA-KEY")
        self.assertEqual(self.app.accounts.credentials(bob.id).key, "BOB-FALLBACK-KEY")
        self.assertEqual(self.app.accounts.reconcile(), 2)
        self.assertEqual(self.vault.values[(VAULT_SERVICE, "Nora")], "OLD-NORA-KEY")
        self.assertEqual(self.vault.values[(VAULT_SERVICE, "Bob")], "BOB-FALLBACK-KEY")
        self.assertEqual(self.legacy_vault.values[(LEGACY_VAULT_SERVICE, "Nora")], "OLD-NORA-KEY")
        self.assertEqual(self.legacy_vault.values[(LEGACY_VAULT_SERVICE, "Bob")], "WRONG-VAULT-KEY")
        self.assertEqual(self.legacy_vault.calls, [("Retrocheevos", "Nora")])

        self.assertIsNone(self.app.catalog.game(701))
        game = self.app.catalog.game(700)
        self.assertIsNotNone(game)
        self.assertEqual((game.title, game.console_id, game.icon, game.genre, game.median_seconds,
                          game.median_samples, game.catalog_sync),
                         ("Example Quest", 5, "/old/cover.png", "Adventure", 0, 12,
                          datetime(2026, 2, 2, 9, 0)))
        self.assertEqual(self.app.catalog.hashes(700), ("abc123", "def456"))
        self.assertEqual([item.id for item in self.app.catalog.achievements(700)], [900])
        hashes_marker = self.app.catalog.metadata_fetch(700, MetadataKind.HASHES)
        median_marker = self.app.catalog.metadata_fetch(700, MetadataKind.MEDIAN)
        self.assertEqual((hashes_marker.outcome, hashes_marker.checked_at),
                         (Outcome.EMPTY, datetime(2026, 2, 9, 5, 0)))
        self.assertEqual((median_marker.outcome, median_marker.checked_at),
                         (Outcome.VALUE, datetime(2026, 2, 10, 5, 0)))

        definitions = self.app.lists.definitions(nora.id)
        self.assertEqual([(item.name, item.blocked) for item in definitions],
                         [("Blocked", True), ("Road Trip", False)])
        blocked = definitions[0]
        custom = definitions[1]
        self.assertEqual(self.app.lists.memberships(nora.id, 702), (blocked.id,))
        self.assertEqual(self.app.lists.memberships(nora.id, 700), (custom.id,))
        self.assertEqual(self.app.catalog.search(nora.id, CatalogFilter(text="Blocked")), ())
        self.assertEqual([row.game.id for row in self.app.catalog.search(
            bob.id, CatalogFilter(text="Blocked"))], [702])

        copies = {copy.path.name: copy for copy in self.app.roms.copies(nora.id)}
        self.assertEqual(set(copies), {"example.gba", "no_set.gba"})
        manual = copies["example.gba"]
        self.assertEqual((manual.game_id, manual.digest, manual.manual,
                          manual.fingerprint, manual.detected_at, manual.last_launch),
                         (700, "abc123", True, Fingerprint(128, 999),
                          datetime(2026, 2, 4, 12, 0), datetime(2026, 2, 5, 13, 0)))
        self.assertIsNone(copies["no_set.gba"].game_id)
        with self.app.database.transaction() as db:
            unowned_rom = db.execute(
                "SELECT account_id,game_id FROM rom WHERE path=?",
                (str(Path("/games/shared/unowned.gba")),),
            ).fetchone()
            unowned_folder = db.execute(
                "SELECT account_id FROM folder WHERE path=?",
                (str(Path("/games/shared")),),
            ).fetchone()
            pending = db.execute("SELECT count(*) FROM credential_deletion").fetchone()[0]
            pref = db.execute(
                "SELECT value FROM account_pref WHERE account_id=? AND key='custom.key'",
                (nora.id,)).fetchone()
        self.assertIsNotNone(unowned_rom)
        self.assertIsNotNone(unowned_folder)
        self.assertEqual((unowned_rom[0], unowned_rom[1]), (None, 700))
        self.assertIsNone(unowned_folder[0])
        self.assertEqual(pending, 0)
        self.assertIsNone(pref[0])
        self.assertEqual([folder.path.name for folder in self.app.roms.folders(nora.id)],
                         ["gba"])

        unlock = self.app.progress.unlocks(nora.id, 700)[0]
        self.assertEqual((unlock.achievement_id, unlock.earned_at, unlock.hardcore),
                         (900, datetime(2026, 2, 3, 11, 30), True))
        completion = self.app.progress.completion(nora.id, 700)
        self.assertEqual((completion.percentage, completion.award, completion.unlocked,
                          completion.total, completion.synced_at),
                         (100.0, "mastered", 1, 1, datetime(2026, 2, 8, 6, 0)))
        profile = self.app.progress.profile(nora.id)
        self.assertEqual(profile, ProfileStats(
            500, 300, 800, 2, 1, 42.5, datetime(2026, 2, 7, 7, 0),
            "/UserPic/Nora.png", 1))
        awards = self.app.progress.awards(nora.id)
        self.assertEqual([(item.name, item.icon, item.event, item.owned) for item in awards],
                         [("Event Badge", "/old/event.png", True, True)])
        notices = self.app.progress.notices(nora.id)
        self.assertEqual([(item.kind, item.game_id, item.message, item.created_at, item.read)
                          for item in notices],
                         [("badge", 700, "A badge arrived", datetime(2026, 2, 6, 8, 0), False)])
        self.assertEqual(self.app.preferences.integer("window.width", 800), 1111)
        emulator = self.app.emulators.get(5)
        self.assertEqual((emulator.executable, emulator.arguments, emulator.core,
                          emulator.flatpak_id, emulator.installation),
                         (Path("/opt/emulator"), "{rom_path} --fast",
                          Path("/opt/core.so"), None, None))
        target_cover = self.paths.local_cover(manual.id)
        self.assertEqual(target_cover.read_bytes(), b"SOURCE-COVER-BYTES")

        second = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual(second.covers, 0)
        self.assertEqual((second.accounts, second.games, second.installed_roms,
                          second.folders, second.lists, second.memberships,
                          second.completions, second.preferences, second.emulators),
                         (2, 2, 3, 2, 2, 2, 1, 2, 1))
        self.assertEqual(len(self.app.accounts.all()), 2)
        self.assertEqual(len(self.app.roms.copies(nora.id)), 2)
        self.assertEqual(len(self.app.lists.memberships(nora.id, 702)), 1)
        self.assertEqual(self.app.progress.completion(nora.id, 700).percentage, 100.0)
        self.assertEqual(target_cover.read_bytes(), b"SOURCE-COVER-BYTES")
        self.assertEqual(
            {path: path.read_bytes() for path in self.source_db.parent.iterdir()}, before)

    def test_missing_key_vault_failure_and_pending_deletion_not_executed(self) -> None:
        """LEGACY-10 through LEGACY-12, LEGACY-14, LEGACY-15."""
        connection = create_legacy_database(self.source_db, 28)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active)
            VALUES (1, 'Nora', '', 1);
            INSERT INTO pending_credential_deletions(username, created_at)
            VALUES ('Nora', '2026-01-01T00:00:00');
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'Example', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            """)
        connection.close()
        self.legacy_vault.fail = True
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.accounts, summary.needs_key, summary.games), (1, 1, 1))
        account = self.app.accounts.all()[0]
        self.assertEqual(account.username, "Nora")
        self.assertTrue(account.active)
        self.assertEqual(self.legacy_vault.calls, [(LEGACY_VAULT_SERVICE, "Nora")])
        self.assertEqual(self.vault.calls, [])
        self.assertEqual(self.app.accounts.credentials(account.id).key, "")
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM credential_deletion").fetchone()[0], 0)

    def test_version_26_preserves_manual_launch_and_null_fingerprint(self) -> None:
        """LEGACY-4, LEGACY-6, LEGACY-17, LEGACY-22."""
        connection = create_legacy_database(self.source_db, 26)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'KEY', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'Example', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            INSERT INTO installed_roms(id, game_id, file_path, hash, console_id, detected_at,
                account_id, last_played_at, file_size, file_mtime_ns, manual_match)
            VALUES (42, 700, '/games/example.gba', 'abc', 5, '2026-02-01T00:00:00',
                1, '2026-02-03T10:00:00', NULL, NULL, 1);
            """)
        connection.close()
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.accounts, summary.installed_roms), (1, 1))
        account = self.app.accounts.all()[0]
        copy = self.app.roms.copies(account.id)[0]
        self.assertTrue(copy.manual)
        self.assertEqual(copy.last_launch, datetime(2026, 2, 3, 10, 0))
        self.assertIsNone(copy.fingerprint)
        self.assertEqual(copy.game_id, 700)

    def test_version_15_lists_keep_stock_lists_as_ordinary_lists(self) -> None:
        """LEGACY-4, LEGACY-7, LEGACY-22, README legacy-import overrides."""
        connection = create_legacy_database(self.source_db, 15)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'KEY', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES
              (700, 'One', 5, NULL, NULL, 'Retail', 1, NULL, NULL, NULL, NULL),
              (701, 'Two', 5, NULL, NULL, 'Retail', 1, NULL, NULL, NULL, NULL);
            INSERT INTO user_list_definitions(id, account_id, name, slug, is_predefined, created_at)
            VALUES (1, 1, 'Blocked', 'blocked', 1, NULL),
                   (2, 1, 'Want to Play', 'want_to_play', 1, NULL),
                   (3, 1, 'Playing', 'playing', 1, NULL),
                   (4, 1, 'Road Trip', 'Road Trip', 1, NULL),
                   (5, 1, 'library', 'library', 1, NULL);
            INSERT INTO user_lists(account_id, game_id, list_type, added_at, list_id)
            VALUES (1, 700, 'blocked', NULL, 1),
                   (1, 701, 'want_to_play', NULL, 2),
                   (1, 700, 'playing', NULL, 3),
                   (1, 701, 'custom', NULL, 4),
                   (1, 701, 'library', NULL, 5);
            """)
        connection.close()
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.lists, summary.memberships), (5, 5))
        account = self.app.accounts.all()[0]
        definitions = self.app.lists.definitions(account.id)
        self.assertEqual(
            [(item.name, item.blocked) for item in definitions],
            [("Blocked", True), ("library", False), ("Playing", False),
             ("Road Trip", False), ("Want to Play", False)])
        by_name = {item.name: item for item in definitions}
        self.assertEqual(self.app.lists.memberships(account.id, 700),
                         (by_name["Blocked"].id, by_name["Playing"].id))
        self.assertEqual(self.app.lists.memberships(account.id, 701),
                         (by_name["Want to Play"].id, by_name["Road Trip"].id,
                          by_name["library"].id))
        self.assertEqual(self.app.catalog.search(account.id, CatalogFilter(text="One")), ())

    def test_version_20_assigns_owner_to_active_or_lowest_account(self) -> None:
        """LEGACY-5, LEGACY-6."""
        connection = create_legacy_database(self.source_db, 20)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES
              (1, 'Alice', 'K1', 0), (2, 'Bob', 'K2', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'One', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            INSERT INTO rom_folders(path, console_id, watch_enabled) VALUES ('/games', 5, 0);
            INSERT INTO installed_roms(id, game_id, file_path, hash, console_id, detected_at)
            VALUES (42, 700, '/games/one.gba', 'abc', 5, NULL);
            """)
        connection.close()
        self.transfer.import_legacy(self.source(), Cancellation())
        alice, bob = self.app.accounts.all()
        self.assertTrue(bob.active)
        self.assertEqual(self.app.roms.copies(bob.id)[0].path.name, "one.gba")
        self.assertEqual(self.app.roms.folders(bob.id)[0].path.name, "games")
        self.assertEqual(self.app.roms.copies(alice.id), ())

    def test_version_21_preserves_unowned_rows(self) -> None:
        """LEGACY-5, LEGACY-12."""
        connection = create_legacy_database(self.source_db, 21)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'K', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'One', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            INSERT INTO rom_folders(path, console_id, watch_enabled, account_id)
            VALUES ('/owned', 5, 0, 1), ('/unowned', 5, 0, NULL);
            INSERT INTO installed_roms(id, game_id, file_path, hash, console_id, detected_at,
                account_id) VALUES
              (42, 700, '/owned/one.gba', 'abc', 5, NULL, 1),
              (43, 700, '/unowned/two.gba', 'abc', 5, NULL, NULL);
            """)
        connection.close()
        self.transfer.import_legacy(self.source(), Cancellation())
        nora = self.app.accounts.all()[0]
        with self.app.database.transaction() as db:
            folders = {row[0]: row[1] for row in db.execute("SELECT path,account_id FROM folder")}
            roms = {row[0]: row[1] for row in db.execute("SELECT path,account_id FROM rom")}
        self.assertEqual(folders, {str(Path("/owned")): nora.id, str(Path("/unowned")): None})
        self.assertEqual(roms,
                         {str(Path("/owned/one.gba")): nora.id,
                          str(Path("/unowned/two.gba")): None})

    def test_oldest_version_defaults_missing_later_fields(self) -> None:
        """LEGACY-4, LEGACY-5, LEGACY-6, LEGACY-7."""
        connection = create_legacy_database(self.source_db, 1)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active, last_synced_at)
            VALUES (1, 'Nora', 'OLD-KEY', 0, NULL);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'One', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            INSERT INTO installed_roms(id, game_id, file_path, hash, console_id)
            VALUES (42, 700, '/games/one.gba', 'HASH', 5);
            INSERT INTO rom_folders(path, console_id, watch_enabled) VALUES ('/games', 5, 0);
            INSERT INTO user_lists(account_id, game_id, list_type) VALUES (1, 700, 'want_to_play');
            INSERT INTO profile_stats(account_id, points, hardcore_points, games_beaten,
                games_mastered, completion_percentage) VALUES (1, 7, 3, 1, 0, 20);
            INSERT INTO badges(account_id, name, owned) VALUES (1, 'Old Badge', 1);
            """)
        connection.close()
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.accounts, summary.needs_key, summary.games,
                          summary.installed_roms, summary.folders, summary.lists,
                          summary.memberships), (1, 0, 1, 1, 1, 1, 1))
        account = self.app.accounts.all()[0]
        self.assertEqual(account.last_sync, None)
        self.assertIsNone(self.app.accounts.active())
        copy = self.app.roms.copies(account.id)[0]
        self.assertEqual((copy.digest, copy.fingerprint, copy.manual, copy.last_launch),
                         ("hash", None, False, None))
        self.assertEqual(self.app.roms.folders(account.id)[0].path.name, "games")
        self.assertEqual(self.app.lists.definitions(account.id)[0].name, "Blocked")
        self.assertEqual(self.app.lists.definitions(account.id)[1].name, "Want to Play")
        profile = self.app.progress.profile(account.id)
        self.assertEqual((profile.points, profile.true_points, profile.avatar,
                          profile.revision), (7, 0, None, 0))
        self.assertEqual(self.app.progress.awards(account.id)[0].event, False)
        self.assertEqual(self.app.emulators.all(), ())
        self.assertEqual(self.app.preferences.integer("window.width", 1200), 1200)

    def test_pre_v15_derived_lists_and_following_removal(self) -> None:
        """LEGACY-4, LEGACY-7."""
        connection = create_legacy_database(self.source_db, 14)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'K', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES
              (700, 'One', 5, NULL, NULL, 'Retail', 1, NULL, NULL, NULL, NULL),
              (701, 'Two', 5, NULL, NULL, 'Retail', 1, NULL, NULL, NULL, NULL);
            INSERT INTO user_lists(account_id, game_id, list_type, added_at) VALUES
              (1, 700, 'playing', '2026-01-01T00:00:00'),
              (1, 700, 'Road Trip', NULL),
              (1, 701, 'following', NULL),
              (1, 701, 'blocked', NULL);
            """)
        connection.close()
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.lists, summary.memberships), (3, 3))
        account = self.app.accounts.all()[0]
        definitions = self.app.lists.definitions(account.id)
        self.assertEqual([(item.name, item.blocked) for item in definitions],
                         [("Blocked", True), ("Playing", False), ("Road Trip", False)])
        by_name = {item.name: item for item in definitions}
        self.assertEqual(self.app.lists.memberships(account.id, 700),
                         tuple(sorted((by_name["Playing"].id, by_name["Road Trip"].id))))
        self.assertEqual(self.app.lists.memberships(account.id, 701),
                         (by_name["Blocked"].id,))

    def test_invalid_sources_reject_without_changing_target(self) -> None:
        """LEGACY-2, LEGACY-3, LEGACY-8, LEGACY-24."""
        account = self.add_account()
        # Empty version-0 database is a successful no-op.
        self.source_db.write_bytes(b"")
        self.assertEqual(self.transfer.import_legacy(self.source(), Cancellation()).accounts, 0)
        self.assertEqual(len(self.app.accounts.all()), 1)

        # Version 0 with tables is unrecognized.
        self.source_db.unlink()
        connection = sqlite3.connect(self.source_db)
        connection.execute("CREATE TABLE accounts(id INTEGER)")
        connection.commit()
        connection.close()
        with self.assertRaises(TrackerError):
            self.transfer.import_legacy(self.source(), Cancellation())

        # Newer version is rejected.
        self.source_db.unlink()
        connection = sqlite3.connect(self.source_db)
        connection.execute("CREATE TABLE accounts(id INTEGER)")
        connection.execute("PRAGMA user_version=29")
        connection.commit()
        connection.close()
        with self.assertRaises(TrackerError):
            self.transfer.import_legacy(self.source(), Cancellation())

        # Missing required table is rejected.
        self.source_db.unlink()
        connection = create_legacy_database(self.source_db, 28)
        connection.execute("DROP TABLE game_metadata_fetches")
        connection.close()
        with self.assertRaises(TrackerError):
            self.transfer.import_legacy(self.source(), Cancellation())

        # Duplicate usernames in version 1 are ambiguous.
        self.source_db.unlink()
        connection = create_legacy_database(self.source_db, 1)
        connection.executescript(
            "INSERT INTO accounts(id, username, api_key, is_active) VALUES (1,'Same','A',0),"
            "(2,'Same','B',0);")
        connection.close()
        with self.assertRaises(ValidationError):
            self.transfer.import_legacy(self.source(), Cancellation())

        # Corrupt source.
        self.source_db.unlink()
        self.source_db.write_bytes(b"not a database at all")
        with self.assertRaises(StorageError):
            self.transfer.import_legacy(self.source(), Cancellation())

        # Locked rollback-journal source.
        self.source_db.unlink()
        connection = create_legacy_database(self.source_db, 28)
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("CREATE TABLE uncommitted (id INTEGER)")
        try:
            with self.assertRaises(StorageError):
                self.transfer.import_legacy(self.source(), Cancellation())
        finally:
            connection.close()

        self.assertEqual([item.id for item in self.app.accounts.all()], [account])

    def test_wal_snapshot_imports_uncheckpointed_data_without_touching_files(self) -> None:
        """LEGACY-1, LEGACY-13."""
        connection = sqlite3.connect(self.source_db, isolation_level=None)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("PRAGMA foreign_keys=ON")
        create_legacy_schema(connection, 28)
        connection.execute(
            "INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'KEY', 1)")
        connection.execute("INSERT INTO consoles VALUES (5, 'GBA', NULL)")
        wal = self.source_db.with_name(self.source_db.name + "-wal")
        shm = self.source_db.with_name(self.source_db.name + "-shm")
        self.assertTrue(wal.exists())
        self.assertGreater(wal.stat().st_size, 0)
        files = [path for path in (self.source_db, wal, shm) if path.exists()]
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
        try:
            summary = self.transfer.import_legacy(self.source(), Cancellation())
            self.assertEqual((summary.accounts, summary.games), (1, 0))
            self.assertEqual([item.username for item in self.app.accounts.all()], ["Nora"])
            self.assertEqual(
                {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files},
                before)
        finally:
            connection.close()

    def test_cancellation_and_failure_rollback_are_atomic(self) -> None:
        """LEGACY-14, LEGACY-15."""
        connection = seed_version28(self.source_db)
        connection.close()
        (self.source_covers / "42.png").write_bytes(b"COVER")
        token = Cancellation()
        token.cancel()
        with self.assertRaises(Cancelled):
            self.transfer.import_legacy(self.source(), token)
        self.assertEqual(self.app.accounts.all(), ())
        self.assertTrue((self.source_covers / "42.png").exists())

        with patch.object(self.app.lists, "add", side_effect=StorageError("injected")):
            with self.assertRaises(StorageError):
                self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual(self.app.accounts.all(), ())
        self.assertIsNone(self.app.catalog.game(700))
        self.assertEqual(self.app.roms.entries(None), ())
        self.assertFalse(any(self.paths.cache("local_covers").glob("*.png")))
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.accounts, summary.games, summary.covers), (2, 2, 1))

    def test_cover_preservation_and_publication_failure_retry(self) -> None:
        """LEGACY-20, LEGACY-23."""
        connection = create_legacy_database(self.source_db, 28)
        connection.executescript(
            """
            INSERT INTO accounts(id, username, api_key, is_active) VALUES (1, 'Nora', 'KEY', 1);
            INSERT INTO consoles VALUES (5, 'GBA', NULL);
            INSERT INTO games VALUES (700, 'One', 5, NULL, NULL, 'Retail', 1,
                NULL, NULL, NULL, NULL);
            INSERT INTO installed_roms(id, game_id, file_path, hash, console_id, detected_at,
                account_id, last_played_at, file_size, file_mtime_ns, manual_match)
            VALUES (42, 700, '/games/one.gba', 'abc', 5, NULL, 1, NULL, NULL, NULL, 0);
            """)
        connection.close()
        (self.source_covers / "42.png").write_bytes(b"SOURCE")
        import os
        real_open = os.open
        covers_root = str(self.paths.cache("local_covers"))

        def fail_cover_open(path, flags, mode=0o777, **kwargs):
            if str(path).startswith(covers_root):
                raise OSError("no space")
            return real_open(path, flags, mode, **kwargs)

        with patch("trophytracker.transfer.legacy.os.open", side_effect=fail_cover_open):
            summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual((summary.installed_roms, summary.covers), (1, 0))
        account = self.app.accounts.all()[0]
        rom = self.app.roms.copies(account.id)[0]
        cover = self.paths.local_cover(rom.id)
        self.assertFalse(cover.exists())
        # A live repeated import fills the missing cover.
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual(summary.covers, 1)
        self.assertEqual(cover.read_bytes(), b"SOURCE")
        # An existing target cover is never overwritten.
        cover.write_bytes(b"TARGET")
        summary = self.transfer.import_legacy(self.source(), Cancellation())
        self.assertEqual(summary.covers, 0)
        self.assertEqual(cover.read_bytes(), b"TARGET")
        self.assertEqual((self.source_covers / "42.png").read_bytes(), b"SOURCE")
