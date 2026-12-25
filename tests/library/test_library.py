import hashlib
import os
from pathlib import Path
import struct
from unittest.mock import patch
from zipfile import ZipFile

from tests.support import FoundationTest, NOW
from trophytracker.domain import CatalogFilter, Console, Game
from trophytracker.errors import Cancelled, NotFoundError, ValidationError
from trophytracker.jobs import Cancellation, JobContext
from trophytracker.library import Library, RomHasher, suggest_title


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class LibraryTests(FoundationTest):
    def setUp(self):
        super().setUp()
        self.account = self.add_account()
        self.token = Cancellation()
        self.progress = []
        self.ctx = JobContext(self.account, self.token, self.progress.append)
        self.enterContext(patch("trophytracker.paths.checkout_root",
                                return_value=self.paths.root / "checkout"))
        self.app.catalog.save_consoles([Console(4, "Game Boy"), Console(5, "Game Boy Advance")])
        self.hasher = RomHasher(self.paths, lambda: {"PATH": ""})
        self.library = Library(self.app, self.hasher)

    def file(self, name, data=b"ROM"):
        path = self.paths.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def catalog(self, game, data):
        self.app.catalog.save_games([game])
        self.app.catalog.replace_hashes(game.id, [md5(data).upper()], NOW)

    def test_artwork_title_suggestion_uses_eligible_catalog_games(self):
        """LIB-30: artwork looks up same-console eligible games at cutoff 0.45."""
        self.app.catalog.save_consoles((Console(101, "Events"),))
        candidate = Game(40, 5, "Orbit Mirror")
        self.app.catalog.save_games((
            candidate, Game(41, 4, "Orbit Finale"), Game(42, 101, "Orbit Finale"),
            Game(43, 5, "Orbit Finale [Subset - Bonus]"),
            Game(44, 5, "Orbit Finale", has_achievements=False),
        ))
        rows = self.app.catalog.search(None, CatalogFilter(console_id=5))
        candidates = tuple(row.game for row in rows)
        self.assertEqual(candidates, (candidate,))
        self.assertEqual(suggest_title("Orbit Finale", candidates, cutoff=0.45), candidate)
        self.assertIsNone(suggest_title("XYZ", candidates, cutoff=0.45))

    def test_root_exclusions_and_account_scope(self):
        """LIB-01 LIB-02 LIB-03 LIB-04 LIB-05 LIB-06 LIB-07."""
        root = self.paths.root / "nova"
        first = self.file("nova/stage/Orchard.GBA")
        second = self.file("nova/.imports/Harbor.gba")
        for name in ("Saves/Backup.gba", ".hidden.gba", "readme.txt", "loose.7z"):
            self.file("nova/" + name)
        directory = self.file("outside/Symlinked.gba").parent
        try:
            (root / "Alias").symlink_to(directory, target_is_directory=True)
        except OSError:
            pass
        folder = self.app.roms.save_folder(self.account, root, 21)
        self.assertEqual(folder.id, self.app.roms.save_folder(self.account, root).id)
        other = self.add_account("Bob")
        with self.assertRaises(NotFoundError):
            self.library.scan(JobContext(other, self.token, self.progress.append), folder_id=folder.id)
        result = self.library.scan(self.ctx, folder_id=folder.id)
        self.assertEqual((result.checked, result.added, result.unmatched, result.issues), (2, 2, 2, ()))
        self.assertEqual({c.path for c in self.app.roms.copies(self.account)}, {first, second})
        self.assertEqual(self.app.roms.copies(other), ())
        self.assertEqual(self.app.roms.entries(None), ())
        renamed = root.with_name("disconnected")
        root.rename(renamed)
        self.assertEqual(self.library.purge_stale(self.account, self.token), 0)
        self.assertEqual(self.library.scan(self.ctx).issues[0].category, "root_failed")
        renamed.rename(root)
        first.unlink()
        self.assertEqual(self.library.purge_stale(self.account, self.token), 1)
        self.app.roms.remove_folder(self.account, folder.id)
        self.assertTrue(second.exists())

    def test_scan_selected_new_folders_skips_unselected_roots(self):
        """PLAN-SYS-4: an accepted offer scans exactly the newly configured roots."""
        first = self.file("first/First.gba")
        second = self.file("second/Second.gba")
        older = self.file("older/Older.gba")
        first_root = self.app.roms.save_folder(self.account, first.parent, 5)
        second_root = self.app.roms.save_folder(self.account, second.parent, 5)
        self.app.roms.save_folder(self.account, older.parent, 5)
        other = self.add_account("Bob")
        other_root = self.app.roms.save_folder(other, older.parent, 5)

        with self.assertRaises(NotFoundError):
            self.library.scan(self.ctx, folder_ids=(first_root.id, other_root.id))
        self.assertEqual(self.app.roms.copies(self.account), ())
        result = self.library.scan(self.ctx, folder_ids=(first_root.id, second_root.id))
        self.assertEqual(result.added, 2)
        self.assertEqual({copy.path for copy in self.app.roms.copies(self.account)}, {first, second})

    def test_failed_root_does_not_stop_scan_and_progress_can_cancel(self):
        """LIB-06 keeps a committed copy when cancellation stops the next unit."""
        root = self.file("good/First.gba").parent
        self.file("good/Second.gba")
        self.app.import_store.folder(self.account, self.paths.root / "absent", None)
        self.app.import_store.folder(self.account, root, None)
        result = self.library.scan(self.ctx)
        self.assertEqual(result.added, 2)
        self.assertEqual(result.issues[0].category, "root_failed")
        for copy in self.app.roms.copies(self.account):
            self.app.roms.forget_copy(self.account, copy.id)

        def report(update):
            if update.completed == 1:
                self.token.cancel()

        with self.assertRaises(Cancelled):
            self.library.scan(JobContext(self.account, self.token, report))
        self.assertEqual(len(self.app.roms.copies(self.account)), 1)

    def test_zip_member_and_shared_formats(self):
        """LIB-08 LIB-09 LIB-10 LIB-11 LIB-12."""
        root = self.paths.root
        with ZipFile(root / "Tidal.zip", "w") as archive:
            archive.writestr("folder/", b"")
            archive.writestr("../../nested/Tidal.sfc", b"SNES")
        with ZipFile(root / "Shared.zip", "w") as archive:
            archive.writestr("Transit.iso", b"disc")
        with ZipFile(root / "Arcade.zip", "w") as archive:
            archive.writestr("a.bin", b"a")
            archive.writestr("b.bin", b"b")
        self.file("Unknown.other")
        self.app.import_store.folder(self.account, root, None)
        result = self.library.scan(self.ctx)
        self.assertEqual({(issue.path.name, issue.category) for issue in result.issues},
                         {("Shared.zip", "ambiguous"), ("Unknown.other", "unrecognized")})
        tidal = self.app.roms.by_path(self.account, root / "Tidal.zip")
        self.assertEqual((tidal.console_id, tidal.digest), (3, md5(b"SNES")))
        arcade = self.app.roms.by_path(self.account, root / "Arcade.zip")
        self.assertEqual((arcade.console_id, arcade.digest), (27, md5(arcade.path.read_bytes())))
        self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])

    def test_zip_member_failure_is_reported(self):
        """LIB-12 rejects an unreadable member without aborting the scan."""
        path = self.paths.root / "Broken.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("Broken.gba", b"unique-data")
        path.write_bytes(path.read_bytes().replace(b"unique-data", b"bad-content"))
        self.file("Other.gba")
        self.app.import_store.folder(self.account, self.paths.root, None)
        result = self.library.scan(self.ctx)
        self.assertEqual(result.added, 1)
        self.assertEqual(result.issues[0].category, "unreadable")

    def test_wii_remains_indexed_without_compatible_hash(self):
        """LIB-10 LIB-18 LIB-19 LIB-23."""
        header = bytearray(0x4c)
        header[:4] = b"RVZ\x01"
        struct.pack_into(">I", header, 0x48, 2)
        path = self.file("Wii/Game.rvz", header)
        self.app.roms.save_folder(self.account, path.parent, 16)
        self.assertEqual(self.library.scan(self.ctx).unmatched, 1)
        copy = self.app.roms.by_path(self.account, path)
        self.assertEqual((copy.console_id, copy.digest), (19, None))
        self.app.catalog.save_games([Game(1, 19, "Wii Game")])
        self.assertTrue(self.app.roms.set_match(self.account, copy.id, 1, manual=True).manual)

    def test_unchanged_missing_digest_is_retried_by_verify_when_helper_appears(self):
        """LIB-13 LIB-18 LIB-19 LIB-21 LIB-22: Verify hashes retries an unchanged disc."""
        header = bytearray(0x4c)
        header[:4] = b"RVZ\x01"
        struct.pack_into(">I", header, 0x48, 2)
        path = self.file("Wii/Retry.rvz", header)
        self.app.roms.save_folder(self.account, path.parent, 16)
        self.library.scan(self.ctx)
        saved = self.app.roms.by_path(self.account, path)
        self.assertEqual((saved.console_id, saved.digest), (19, None))
        digest = md5(b"converted")

        def run(command, env, token, timeout, **kwargs):
            if "convert" in command:
                output = Path(command[command.index("-o") + 1])
                output.write_bytes(b"converted")
                return b""
            if command[-1].endswith(".iso"):
                return digest.encode()
            return None

        with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
              patch("trophytracker.library.hashing._which",
                    side_effect=lambda name, env: name if name == "dolphin-tool" else None),
              patch("trophytracker.library.hashing._run", side_effect=run)):
            result = self.library.verify(self.ctx)
        self.assertEqual(result.changed, 1)
        updated = self.app.roms.copy(self.account, saved.id)
        self.assertEqual(updated.digest, digest)
        self.assertEqual(updated.fingerprint, saved.fingerprint)

    def test_same_fingerprint_requires_verify_and_manual_match_survives(self):
        """LIB-21 LIB-22 LIB-27 and DATA-7 / DATA-9 errata."""
        old, new = b"abc", b"def"
        self.catalog(Game(1, 5, "Original"), old)
        self.catalog(Game(2, 5, "Replacement"), new)
        a = self.file("ROMs/A.gba", old)
        b = self.file("ROMs/B.gba", old)
        self.app.import_store.folder(self.account, a.parent, None)
        self.library.scan(self.ctx)
        manual = self.app.roms.by_path(self.account, a)
        self.app.roms.set_match(self.account, manual.id, 1, manual=True)
        self.app.roms.record_launch(self.account, manual.id, NOW)
        for path in (a, b):
            info = path.stat()
            path.write_bytes(new)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(self.library.scan(self.ctx).unchanged, 2)
        result = self.library.verify(self.ctx)
        self.assertEqual((result.checked, result.changed, result.matched), (2, 2, 1))
        current = self.app.roms.copy(self.account, manual.id)
        self.assertEqual((current.digest, current.game_id, current.manual), (md5(new), 1, True))
        self.assertEqual((current.last_launch, current.detected_at), (NOW, manual.detected_at))
        self.assertEqual(self.app.roms.by_path(self.account, b).game_id, 2)
        self.assertIn(current.id, result.invalidated_rom_ids)
        self.assertIn("manual_preserved", [issue.category for issue in result.issues])
        self.file("ROMs/A.gba", b"changed-size")
        self.library.scan(self.ctx)
        self.assertEqual(self.app.roms.copy(self.account, manual.id).game_id, 1)

    def test_rematch_uses_exact_digest_and_prefers_console(self):
        """LIB-23 LIB-24 LIB-26 LIB-28 rematch boundary and acceptance example."""
        data = b"orbit"
        path = self.file("Green_Orbit (Rev 2).gba", data)
        self.library.scan_file(self.ctx, path, 5)
        game = Game(1, 5, "Green Orbit")
        self.assertEqual(self.app.roms.entries(self.account)[0].title, "Green Orbit")
        self.catalog(game, data)
        self.catalog(Game(2, 4, "Other System"), data)
        with patch.object(RomHasher, "hash", side_effect=AssertionError("Unexpected reread")):
            self.assertEqual(self.library.rematch_unmatched(self.account, self.token), 1)
        self.assertEqual(self.app.roms.by_path(self.account, path).game_id, 1)
        self.catalog(Game(3, 5, "Duplicate"), data)
        path = self.file("Green_Orbit_2.gba", data)
        self.library.scan_file(self.ctx, path, 5)
        self.assertIsNone(self.app.roms.by_path(self.account, path).game_id)
        self.assertEqual(suggest_title("~Hack~ GREEN-orbit", [game]), game)
        self.assertEqual(suggest_title("Green Orbit", [Game(4, 5, "Green Orbits"), game]), game)
        self.assertEqual(suggest_title("Orbit", [Game(5, 5, "The Long Orbit"), game]), game)
        self.assertIsNone(suggest_title("Unrelated", [game]))

    def test_restore_automatic_uses_saved_hash_on_missing_file(self):
        """LIB-25 and LIB-27 manual selection and explicit reset."""
        path = self.file("Example.unknown", b"original")
        self.catalog(Game(1, 5, "Automatic"), b"original")
        self.app.catalog.save_games([Game(2, 5, "Manual"), Game(3, 4, "Wrong Console")])
        with self.assertRaises(ValidationError):
            self.library.scan_file(self.ctx, path, 0)
        self.library.scan_file(self.ctx, path, 5)
        copy = self.app.roms.by_path(self.account, path)
        with self.assertRaises(ValidationError):
            self.app.roms.set_match(self.account, copy.id, 3, manual=True)
        self.app.roms.set_match(self.account, copy.id, 2, manual=True)
        path.unlink()
        result = self.library.automatic_match(self.ctx, (copy.id,))
        self.assertEqual(result.issues[0].category, "missing")
        self.assertEqual(result.invalidated_rom_ids, (copy.id,))
        current = self.app.roms.copy(self.account, copy.id)
        self.assertEqual((current.manual, current.game_id, current.digest), (False, 1, copy.digest))
        self.assertEqual(self.library.purge_stale(self.account, self.token), 1)

    def test_failed_reread_keeps_previous_index_and_verify_reports_missing(self):
        """LIB-21 LIB-22 preserve fingerprints and matches on failed reads."""
        self.catalog(Game(1, 5, "A"), b"old")
        path = self.file("roms/A.gba", b"old")
        self.app.import_store.folder(self.account, path.parent, None)
        self.library.scan(self.ctx)
        previous = self.app.roms.by_path(self.account, path)
        path.write_bytes(b"new content")
        with patch.object(RomHasher, "hash", side_effect=OSError):
            result = self.library.scan(self.ctx)
        self.assertEqual(result.issues[0].category, "unreadable")
        self.assertEqual(self.app.roms.by_path(self.account, path), previous)
        path.unlink()
        result = self.library.verify(self.ctx)
        self.assertEqual((result.checked, result.changed), (1, 0))
        self.assertEqual(result.issues[0].category, "missing")
        self.assertEqual(self.app.roms.by_path(self.account, path), previous)

    def test_purge_excluded_records_and_regroup_after_manual_assignment(self):
        """LIB-05 LIB-07 LIB-24 LIB-25 LIB-27."""
        self.catalog(Game(1, 5, "First"), b"ROM")
        self.app.catalog.save_games([Game(2, 5, "Second")])
        first = self.file("roms/A.gba")
        second = self.file("roms/B.gba")
        excluded = self.file("roms/Saves/Backup.gba")
        self.app.import_store.folder(self.account, first.parent, None)
        self.library.scan(self.ctx)
        self.library.scan_file(self.ctx, excluded, 5)
        self.assertEqual(self.library.purge_stale(self.account, self.token), 1)
        self.assertTrue(excluded.exists())
        (entry,) = self.app.roms.entries(self.account)
        self.assertEqual(len(entry.copies), 2)
        copy = self.app.roms.by_path(self.account, second)
        self.app.roms.set_match(self.account, copy.id, 2, manual=True)
        self.assertEqual(self.library.rematch_unmatched(self.account, self.token), 0)
        self.assertEqual(len(self.app.roms.entries(self.account)), 2)
        self.assertEqual(self.app.roms.forget_game(self.account, 1), 1)
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.library.automatic_match(self.ctx, (copy.id,))
        self.assertEqual(self.app.roms.by_path(self.account, second).game_id, 1)
