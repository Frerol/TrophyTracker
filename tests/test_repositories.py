from datetime import timedelta
from pathlib import Path

from trophytracker.domain import (Achievement, Award, CatalogFilter, Completion, Console,
                                  EmulatorConfig, Fingerprint, Game, GameType, LibraryStatus,
                                  MetadataKind, Outcome, ProfileStats, Unlock)
from trophytracker.errors import ConflictError, NotFoundError, ValidationError

from .support import FoundationTest, NOW


class RepositoryTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.alice, self.bob = self.add_account(), self.add_account("Bob")
        self.app.catalog.save_consoles([Console(i, str(i)) for i in (3, 5, 101, 102)])
        self.app.catalog.save_games([
            Game(1, 5, "Álpha", median_seconds=0), Game(2, 5, "~ Hack ~ Bravo"),
            Game(3, 3, "Charlie"), Game(4, 5, "Delta [sUbSeT - Demo]"),
            Game(5, 101, "Event"), Game(6, 102, "Standalone"), Game(7, 5, "No Set", has_achievements=False),
        ])

    def index(self, name, game, digest="HASH", owner=None):
        return self.app.roms.save_scan(owner or self.alice, self.paths.root / name, 5,
                                      digest, Fingerprint(1, 2), NOW, game)

    def test_catalog_query_and_filters(self) -> None:
        """DATA-55 through DATA-59, SYNC-21, SYNC-22, GUI-EXP-4."""
        catalog = self.app.catalog
        self.assertEqual(catalog.total(), 3)
        self.assertEqual(catalog.game(2).game_type, GameType.HACK)
        self.assertEqual(catalog.game(1).url, "https://retroachievements.org/game/1")
        self.assertEqual([r.game.id for r in catalog.search(self.alice, CatalogFilter(text="ÁLP"))], [1])
        self.index("Alpha.gba", 1)
        self.app.progress.save_completions(self.alice, [Completion.from_counts(2, 4, 4)])
        self.assertEqual([r.game.id for r in catalog.search(self.alice, CatalogFilter(explorer=True))], [3, 1])
        self.assertEqual(catalog.search(None, CatalogFilter(explorer=True)), ())
        criteria = CatalogFilter(installed_only=True, max_median_seconds=0,
                                 console_ids=(5, 101), game_types=(GameType.RETAIL,))
        rows = catalog.search(self.alice, criteria)
        self.assertEqual([r.game.id for r in rows], [1])
        self.assertTrue(rows[0].installed)
        catalog.save_games([Game(1, 5, "Álpha again")])
        self.assertEqual(catalog.game(1).median_seconds, 0)

    def test_zero_achievement_catalog_metadata_is_persisted(self) -> None:
        """SYNC-21, LIB-30, GUI-LIB-20."""
        catalog = self.app.catalog
        self.assertFalse(catalog.game(7).has_achievements)
        catalog.replace_hashes(1, ["retained"], NOW)
        self.index("Alpha.gba", 1)
        catalog.save_games([Game(1, 5, "Updated", icon="/icon.png", has_achievements=False, catalog_sync=NOW)])
        saved = catalog.game(1)
        self.assertEqual((saved.title, saved.icon, saved.catalog_sync), ("Updated", "/icon.png", NOW))
        self.assertEqual(saved.median_seconds, 0)
        self.assertFalse(saved.has_achievements)
        self.assertEqual(catalog.hashes(1), ("retained",))
        self.assertEqual(catalog.hash_matches("retained"), ())
        self.assertEqual(catalog.total(), 2)
        self.assertEqual([row.game.id for row in catalog.search(self.alice, CatalogFilter(console_id=5))], [2])
        for kind in (MetadataKind.HASHES, MetadataKind.MEDIAN):
            self.assertEqual(catalog.backfill_queue(self.alice, kind, NOW, force=True), (2, 3))
        self.assertEqual(self.app.roms.entries(self.alice), ())

    def test_continue_playing_includes_unknown_progress_and_uses_newest_copy(self) -> None:
        """GUI-HOME-8."""
        roms = self.app.roms
        self.index("older-alpha.gba", 1)
        recent = self.index("newer-alpha.gba", 1)
        other = self.index("bravo.gba", 2)
        self.index("no-set.gba", 7)
        self.index("unmatched.gba", None)
        roms.record_launch(self.alice, other.id, NOW)
        roms.record_launch(self.alice, recent.id, NOW + timedelta(days=1))
        entries = roms.continue_playing(self.alice, 50)
        self.assertEqual([entry.game.id if entry.game else None for entry in entries], [1, 2, None])
        self.assertIsNone(entries[0].completion)
        self.assertEqual(len(entries[0].copies), 2)
        for index in range(50):
            self.index(f"unmatched-{index}.gba", None)
        self.assertEqual(len(roms.continue_playing(self.alice, 100)), 50)

    def test_library_in_progress_prefers_known_counts(self) -> None:
        """GUI-LIB-7, GUI-LIB-20."""
        for game_id in (1, 2, 3, 4):
            self.index(f"{game_id}.gba", game_id)
        self.app.progress.save_completions(self.alice, [
            Completion(1, 0, unlocked=1, total=5),
            Completion(2, 40),
            Completion(3, 40, award="mastered", unlocked=1, total=5),
        ])
        entries = self.app.roms.entries(self.alice, status=LibraryStatus.IN_PROGRESS)
        self.assertEqual({entry.game.id for entry in entries}, {1, 2})
        self.assertEqual({entry.game.id for entry in self.app.roms.entries(self.alice)}, {1, 2, 3, 4})

    def test_forgetting_copies_keeps_cover_files_and_roms(self) -> None:
        """DATA-23, GUI-LIB-14."""
        roms = self.app.roms
        copies = (self.index("unmatched.gba", None), self.index("a.gba", 1), self.index("b.gba", 1))
        for copy in copies:
            copy.path.write_bytes(b"rom")
            cover = self.paths.local_cover(copy.id)
            cover.parent.mkdir(parents=True, exist_ok=True)
            cover.write_bytes(b"cover")
        self.assertFalse(roms.forget_copy(self.bob, copies[0].id))
        self.assertTrue(roms.forget_copy(self.alice, copies[0].id))
        self.assertFalse(roms.forget_copy(self.alice, copies[0].id))
        self.assertEqual(roms.forget_game(self.alice, 1), 2)
        self.assertEqual(roms.copies(self.alice), ())
        self.app.accounts.remove(self.alice)
        for copy in copies:
            self.assertEqual(copy.path.read_bytes(), b"rom")
            self.assertEqual(self.paths.local_cover(copy.id).read_bytes(), b"cover")

    def test_lists_and_blocking_across_views(self) -> None:
        """DATA-50 through DATA-56, LIB-24."""
        lists = self.app.lists
        backlog = lists.create(self.alice, " Backlog ")
        blocked = lists.blocked(self.alice)
        second = lists.create(self.alice, "Cozy")
        with self.assertRaises(ConflictError):
            lists.create(self.alice, "backlog")
        with self.assertRaises(ValidationError):
            lists.rename(self.alice, second.id, "  ")
        renamed = lists.rename(self.alice, blocked.id, "Hidden")
        self.assertTrue(renamed.blocked)
        self.assertEqual(lists.definitions(self.alice)[0], renamed)
        for selected in (backlog, second, backlog):
            lists.add(self.alice, selected.id, 1)
        self.assertEqual(len(lists.memberships(self.alice, 1)), 2)
        self.assertEqual(len(self.app.catalog.search(self.alice, CatalogFilter(list_ids=(backlog.id, second.id)))), 1)
        rom = self.index("an_example.gba", 1)
        self.app.roms.record_launch(self.alice, rom.id, NOW)
        self.app.progress.save_completions(self.alice, [Completion.from_counts(1, 1, 2)])
        lists.add(self.alice, blocked.id, 1)
        self.assertFalse(lists.games(self.alice, backlog.id))
        self.assertFalse(self.app.roms.entries(self.alice))
        self.assertFalse(self.app.roms.continue_playing(self.alice, 50))
        self.assertFalse(self.app.catalog.search(self.alice, CatalogFilter(text="Álpha")))
        self.assertTrue(self.app.catalog.search(self.bob, CatalogFilter(text="Álpha")))
        self.assertEqual(lists.games(self.alice, blocked.id)[0].game.id, 1)
        with self.assertRaises(ValidationError):
            lists.delete(self.alice, blocked.id)
        with self.assertRaises(NotFoundError):
            lists.remove(self.bob, backlog.id, 1)
        lists.remove(self.alice, blocked.id, 1)
        lists.delete(self.alice, backlog.id)
        self.assertEqual(lists.memberships(self.alice, 1), (second.id,))
        self.assertEqual(len(self.app.roms.entries(self.alice)), 1)

    def test_hash_and_median_repository(self) -> None:
        """DATA-15, DATA-16, DATA-18, SYNC-25, SYNC-26."""
        catalog = self.app.catalog
        self.index("local.gba", 2)
        self.index("orphan.gba", None)
        self.assertEqual(catalog.missing_hash_consoles(self.alice), (5,))
        self.assertEqual(catalog.backfill_queue(self.alice, MetadataKind.HASHES, NOW), (2, 1, 3))
        catalog.replace_hashes(2, ["  ABC ", "abc", ""], NOW)
        self.assertEqual(catalog.hashes(2), ("abc",))
        self.assertEqual([g.id for g in catalog.hash_matches("ABC")], [2])
        self.assertEqual(catalog.missing_hash_consoles(self.alice), ())
        catalog.record_failure(2, MetadataKind.HASHES, NOW)
        self.assertEqual(catalog.hashes(2), ("abc",))
        self.assertEqual(catalog.backfill_queue(self.alice, MetadataKind.HASHES, NOW), (2, 1, 3))
        catalog.replace_hashes(2, [], NOW)
        self.assertEqual(catalog.hashes(2), ())
        self.assertEqual(catalog.metadata_fetch(2, MetadataKind.HASHES).outcome, Outcome.EMPTY)
        self.assertEqual(catalog.backfill_queue(self.alice, MetadataKind.HASHES, NOW + timedelta(days=29)), (1, 3))
        self.assertEqual(catalog.backfill_queue(self.alice, MetadataKind.HASHES, NOW + timedelta(days=30)), (2, 1, 3))
        catalog.record_median(2, 0, 12, NOW)
        catalog.record_failure(2, MetadataKind.MEDIAN, NOW)
        self.assertEqual(catalog.game(2).median_seconds, 0)
        self.assertEqual(catalog.game(2).median_samples, 12)
        catalog.record_median(2, None, None, NOW)
        self.assertIsNone(catalog.game(2).median_seconds)
        with self.app.database.transaction(write=True) as db:
            db.execute("DELETE FROM game WHERE id=2")
        self.assertIsNone(catalog.metadata_fetch(2, MetadataKind.MEDIAN))

    def test_rom_reindex_scope_and_manual_state(self) -> None:
        """DATA-6 through DATA-12, LIB-02, LIB-21, LIB-22, LIB-27."""
        roms = self.app.roms
        root = self.paths.root
        folder = roms.save_folder(self.alice, root / "a/../games", 5)
        self.assertEqual(roms.save_folder(self.alice, root / "games").id, folder.id)
        self.assertEqual(roms.save_folder(self.alice, root / "games").console_id, 5)
        self.assertNotEqual(roms.save_folder(self.bob, root / "games", 5).id, folder.id)
        with self.assertRaises(ValidationError):
            roms.save_folder(self.alice, root / "new")
        imported = self.app.import_store.folder(self.alice, root / "legacy", None)
        self.assertIsNone(next(item.console_id for item in roms.folders(self.alice) if item.id == imported))
        first = self.index("Game (Rev 2).gba", 1)
        roms.set_match(self.alice, first.id, 2, manual=True)
        roms.record_launch(self.alice, first.id, NOW)
        self.app.accounts.activate(self.bob)
        refreshed = self.index(first.path.name, 1)
        self.assertEqual((refreshed.id, refreshed.manual, refreshed.game_id, refreshed.last_launch),
                         (first.id, True, 2, NOW))
        verified = roms.save_scan(self.alice, first.path, 5, "new", Fingerprint(3, 4), NOW, 1,
                                  verification=True)
        self.assertEqual((verified.manual, verified.game_id), (True, 2))
        changed = roms.save_scan(self.alice, first.path, 1234, "different", Fingerprint(5, 6),
                                 NOW + timedelta(days=1), 1)
        self.assertEqual((changed.id, changed.manual, changed.game_id), (first.id, True, 2))
        self.assertEqual((changed.console_id, changed.detected_at, changed.last_launch), (5, NOW, NOW))
        self.assertEqual((changed.digest, changed.fingerprint), ("different", Fingerprint(5, 6)))
        automatic = roms.set_match(self.alice, first.id, 1, manual=False)
        self.assertEqual((automatic.manual, automatic.game_id), (False, 1))
        self.assertEqual(roms.copies(self.bob), ())
        self.assertEqual(roms.entries(self.alice, text="rev 2")[0].copies[0].id, first.id)
        unmatched = self.index("Tidal_Trip (Rev 2).gba", None)
        self.assertEqual(roms.entries(self.alice, status=LibraryStatus.UNMATCHED)[0].title, "Tidal Trip")
        self.assertFalse(roms.rematch_unmatched(self.alice, unmatched.id, "wrong", 1))
        self.assertTrue(roms.rematch_unmatched(self.alice, unmatched.id, "hash", 1))
        with self.assertRaises(ValidationError):
            roms.save_folder(self.alice, Path("relative"))

    def test_profiles_awards_definitions_and_unlocks(self) -> None:
        """DATA-13, DATA-14, SYNC-29, SYNC-34, SYNC-52."""
        progress, catalog = self.app.progress, self.app.catalog
        definition = Achievement(21, 1, "Test", "Sample", 5)
        catalog.save_achievements(1, [definition])
        self.assertEqual(catalog.achievements(1), (definition,))
        progress.save_unlocks(self.alice, [Unlock(21, NOW, True)])
        self.assertIsNone(progress.unlocks(self.alice, 1)[0].softcore_at)
        softcore_time = NOW - timedelta(hours=1)
        progress.save_unlocks(self.alice, [Unlock(21, softcore_time, False)])
        observed = progress.unlocks(self.alice, 1)[0]
        self.assertEqual((observed.hardcore, observed.softcore_at, observed.hardcore_at),
                         (True, softcore_time, NOW))
        self.assertFalse(progress.unlocks(self.bob, 1))
        stats = ProfileStats(points=123, synced_at=NOW)
        self.assertFalse(stats.is_stale(NOW + timedelta(hours=5, minutes=59)))
        self.assertTrue(stats.is_stale(NOW + timedelta(hours=6)))
        self.assertTrue(ProfileStats(synced_at=NOW, revision=0).is_stale(NOW))
        progress.save_profile(self.alice, stats, [Completion.from_counts(1, 5, 4, "mastered", NOW)],
                              [Award("Example"), Award("Event", event=True)])
        self.assertEqual(len(progress.awards(self.alice, event=True)), 1)
        self.assertEqual(progress.profile(self.alice), stats)
        self.assertEqual(self.app.accounts.get(self.alice).last_sync, NOW)
        progress.save_completions(self.alice, [Completion(1, 50, unlocked=2), Completion(999, 0)])
        saved = progress.completion(self.alice, 1)
        self.assertEqual((saved.award, saved.unlocked, saved.total), ("mastered", 2, 4))
        self.assertIsNone(progress.completion(self.alice, 999))
        progress.save_profile(self.alice, stats, [], [])
        self.assertEqual(progress.awards(self.alice), ())
        self.app.accounts.remove(self.alice)
        with self.assertRaises(NotFoundError):
            progress.save_completions(self.alice, [Completion(1, 100)])

    def test_events_baseline_survive_interruption_and_read_is_durable(self) -> None:
        """SYNC-35 through SYNC-38, SYNC-42, GUI-ACCT-7, GUI-HOME-17."""
        catalog, progress = self.app.catalog, self.app.progress
        self.assertEqual(progress.finish_event_discovery(self.alice, [5], NOW), 0)
        catalog.save_games([Game(90, 101, "A new event")])
        self.assertEqual(progress.notices(self.alice), ())
        self.app.accounts.activate(self.bob)
        self.assertEqual(progress.finish_event_discovery(self.alice, [5, 90], NOW), 1)
        self.assertEqual(progress.notices(self.alice, unread_only=True)[0].game_id, 90)
        self.assertEqual(progress.notices(self.bob), ())
        progress.mark_read(self.alice, kind="event")
        self.assertEqual(progress.finish_event_discovery(self.alice, [5, 90], NOW), 0)
        self.assertEqual(progress.notices(self.alice, unread_only=True), ())
        progress.save_completions(self.alice, [Completion.from_counts(5, 1, 2)])
        self.assertEqual([r.game.id for r in catalog.events(self.alice)], [5, 90])

    def test_emulators_are_shared_and_replace_flatpak_fields(self) -> None:
        """DATA-4, LIB-44."""
        path = self.paths.root / "emulator"
        config = EmulatorConfig(5, path, "{rom_path}", path, "test.emulator.App", "user")
        self.app.emulators.save(config)
        self.app.accounts.activate(self.bob)
        self.assertEqual(self.app.emulators.get(5), config)
        self.app.emulators.save(EmulatorConfig(5, path, installation="user"))
        self.assertEqual(self.app.emulators.all(), (EmulatorConfig(5, path),))
        self.app.accounts.remove(self.bob)
        self.assertIsNotNone(self.app.emulators.get(5))
        self.app.emulators.remove(5)
        self.assertIsNone(self.app.emulators.get(5))
