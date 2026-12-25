from datetime import timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import enumerate as active_threads
import unittest
from unittest import mock

from trophytracker.domain import Console, EmulatorConfig, Fingerprint, Game, RomCopy
from trophytracker.errors import LaunchError, StorageError
from trophytracker.jobs import Cancellation
from trophytracker.launch import (
    EmulatorCandidate,
    Launch,
    MissingEmulatorError,
    MissingRomError,
)

from .support import FakeProcess, executable
from ..support import FoundationTest, NOW


class LaunchServiceTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.alice = self.add_account("Alice")
        self.bob = self.add_account("Bob")
        self.app.catalog.save_consoles([
            Console(5, "Game Boy Advance"), Console(41, "PSP"),
        ])
        self.app.catalog.save_games([
            Game(42, 5, "Summit"), Game(43, 5, "Selection"),
        ])
        self.romdir = self.paths.root / "roms"
        self.spawned: list[tuple[tuple[str, ...], FakeProcess]] = []
        patcher = mock.patch(
            "trophytracker.launch.service._spawn", side_effect=self._fake_spawn,
        )
        self.spawn_patch = patcher.start()
        self.addCleanup(patcher.stop)
        self.launch = Launch(self.app)

    def _join_watchers(self, initial: set, pid: int | None = None) -> None:
        for thread in active_threads():
            if (thread not in initial and thread.name.startswith("trophytracker-launch-")
                    and (pid is None or thread.name.endswith(f"-{pid}"))):
                thread.join(5)

    def _fake_spawn(self, argv: tuple[str, ...]) -> FakeProcess:
        process = FakeProcess(pid=5000 + len(self.spawned))
        self.spawned.append((argv, process))
        return process

    def add_copy(
        self, name: str, *, console_id: int = 5, game_id: int | None = None,
        account_id: int | None = None,
    ) -> RomCopy:
        path = self.romdir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"rom data")
        stat = path.stat()
        return self.app.roms.save_scan(
            self.alice if account_id is None else account_id, path, console_id,
            "abc123", Fingerprint(stat.st_size, stat.st_mtime_ns), NOW, game_id,
        )

    def test_play_copy_launches_tracks_session_and_recency(self) -> None:
        """LIB-47, LIB-48: play_copy spawns, records recency and reports a live session."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.app.emulators.save(EmulatorConfig(
            5, Path("/opt/emu"), arguments='--fullscreen "{rom_path}"',
        ))
        initial = set(active_threads())
        result = self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(len(self.spawned), 1)
        argv, process = self.spawned[0]
        self.assertEqual(argv, (str(Path("/opt/emu")), "--fullscreen", str(copy.path)))
        session = result.session
        self.assertEqual(session.account_id, self.alice)
        self.assertEqual(session.rom_id, copy.id)
        self.assertEqual(session.game_id, 42)
        self.assertEqual(session.title, "Summit")
        self.assertEqual(session.pid, process.pid)
        self.assertIsNotNone(session.started_at.utcoffset())
        self.assertTrue(result.recency_saved)
        stored = self.app.roms.copy(self.alice, copy.id)
        self.assertIsNotNone(stored.last_launch)
        self.assertEqual(self.launch.session(self.alice), session)
        self.assertIsNone(self.launch.session(self.bob))
        process.returncode = 0
        self._join_watchers(initial, process.pid)
        self.assertIsNone(self.launch.session(self.alice))

    def test_play_game_prefers_recent_existing_copy(self) -> None:
        """LIB-47: play_game launches the most recently played existing copy."""
        self.app.catalog.save_games([Game(44, 5, "Recent")])
        older = self.add_copy("older.gba", game_id=44)
        newer = self.add_copy("newer.gba", game_id=44)
        missing = self.add_copy("missing.gba", game_id=44)
        self.app.roms.record_launch(self.alice, older.id, NOW - timedelta(hours=2))
        self.app.roms.record_launch(self.alice, newer.id, NOW - timedelta(hours=1))
        self.app.roms.record_launch(self.alice, missing.id, NOW)
        missing.path.unlink()
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        self.launch.play_game(self.alice, 44)
        self.assertEqual(self.spawned[-1][0][-1], str(newer.path))

        newer.path.unlink()
        self.launch.play_game(self.alice, 44)
        self.assertEqual(self.spawned[-1][0][-1], str(older.path))

    def test_play_game_falls_back_to_path_name_order(self) -> None:
        """LIB-47: unplayed copies launch the first existing path in name order."""
        self.app.catalog.save_games([Game(45, 5, "Alphabetical")])
        self.add_copy("zeta.gba", game_id=45)
        alpha = self.add_copy("alpha.gba", game_id=45)
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        self.launch.play_game(self.alice, 45)
        self.assertEqual(self.spawned[-1][0][-1], str(alpha.path))

    def test_play_game_missing_copies_report_path(self) -> None:
        """LIB-47: a missing file reports its path when no copy exists on disk."""
        self.app.catalog.save_games([Game(46, 5, "Gone")])
        copy = self.add_copy("gone.gba", game_id=46)
        copy.path.unlink()
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        with self.assertRaises(MissingRomError) as caught:
            self.launch.play_game(self.alice, 46)
        self.assertEqual(caught.exception.path, copy.path)
        self.assertIn(str(copy.path), str(caught.exception))
        self.assertEqual(self.spawned, [])

    def test_unmatched_copy_launches_with_recorded_console_and_derived_title(self) -> None:
        """LIB-47: an unmatched copy is playable with its recorded console and derived title."""
        copy = self.add_copy("Dawn (JP).gba")
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        result = self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(result.session.game_id, None)
        self.assertEqual(result.session.title, "Dawn")
        self.assertEqual(self.spawned[0][0][-1], str(copy.path))

    def test_missing_file_and_unconfigured_console_are_specific(self) -> None:
        """LIB-47: missing files and unconfigured consoles have specific guarded failures."""
        copy = self.add_copy("game.gba", console_id=41)
        with self.assertRaises(MissingEmulatorError) as caught:
            self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(caught.exception.console_id, 41)
        self.assertIn("41", str(caught.exception))
        self.assertIn("PSP", str(caught.exception))
        self.assertEqual(self.spawned, [])

        self.app.emulators.save(EmulatorConfig(41, Path("/opt/psp")))
        copy.path.unlink()
        with self.assertRaises(MissingRomError) as missing:
            self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(missing.exception.path, copy.path)
        self.assertEqual(self.spawned, [])

    def test_no_indexed_copy_is_explained(self) -> None:
        """LIB-47: play without an indexed copy explains the problem."""
        with self.assertRaises(LaunchError) as copy_error:
            self.launch.play_copy(self.alice, 999_999)
        self.assertIn("indexed", str(copy_error.exception).lower())
        with self.assertRaises(LaunchError) as game_error:
            self.launch.play_game(self.alice, 999_999)
        self.assertIn("indexed", str(game_error.exception).lower())
        self.assertEqual(self.spawned, [])

    def test_invalid_arguments_and_process_failure_do_not_spawn(self) -> None:
        """LIB-45, LIB-46, LIB-47: invalid template, Flatpak ID and spawn errors are launch failures."""
        copy = self.add_copy("bad.gba")
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu"), arguments='--open "oops'))
        with self.assertRaises(LaunchError):
            self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(self.spawned, [])

        self.app.emulators.save(EmulatorConfig(
            5, Path("flatpak"), flatpak_id="bad.id", installation="user",
        ))
        with self.assertRaises(LaunchError):
            self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(self.spawned, [])

        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        self.spawn_patch.side_effect = OSError("permission denied")
        with self.assertRaises(LaunchError) as caught:
            self.launch.play_copy(self.alice, copy.id)
        self.assertIn("permission denied", str(caught.exception))
        self.assertIsNone(self.launch.session(self.alice))
        self.assertIsNone(self.app.roms.copy(self.alice, copy.id).last_launch)

    def test_recency_failure_keeps_launch_successful_without_duplicate_spawn(self) -> None:
        """LIB-48: a recency write failure after spawn keeps success and spawns once."""
        copy = self.add_copy("saved.gba")
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        with mock.patch.object(
            self.app.roms, "record_launch", side_effect=StorageError("disk full"),
        ), self.assertLogs("trophytracker.launch.service", level="WARNING"):
            result = self.launch.play_copy(self.alice, copy.id)
        self.assertFalse(result.recency_saved)
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.launch.session(self.alice), result.session)
        self.assertIsNone(self.app.roms.copy(self.alice, copy.id).last_launch)

    def test_session_is_scoped_to_account(self) -> None:
        """LIB-47: session returns a live launch only for the requested account."""
        alice_copy = self.add_copy("same.gba", account_id=self.alice)
        bob_copy = self.add_copy("same.gba", account_id=self.bob)
        self.app.emulators.save(EmulatorConfig(5, Path("/opt/emu")))
        initial = set(active_threads())
        alice_result = self.launch.play_copy(self.alice, alice_copy.id)
        bob_result = self.launch.play_copy(self.bob, bob_copy.id)
        self.assertEqual(self.launch.session(self.alice), alice_result.session)
        self.assertEqual(self.launch.session(self.bob), bob_result.session)
        self.spawned[0][1].returncode = 0
        self._join_watchers(initial, self.spawned[0][1].pid)
        self.assertIsNone(self.launch.session(self.alice))
        self.assertEqual(self.launch.session(self.bob), bob_result.session)

    def test_configurable_consoles_are_available_offline(self) -> None:
        """LIB-44, GUI-SET-4: consoles are listed offline with specification IDs and names."""
        consoles = self.launch.configurable_consoles()
        by_id = {console.id: console.name for console in consoles}
        self.assertEqual(by_id[5], "Game Boy Advance")
        self.assertEqual(by_id[19], "Wii")
        self.assertEqual(by_id[41], "PSP")
        self.assertEqual(by_id[82], "PlayStation 3")
        self.assertEqual(by_id[75], "Elektor TV Games Computer")
        self.assertEqual(by_id[79], "TI-83")
        self.assertEqual(by_id[80], "Uzebox")
        self.assertEqual(len(by_id), len(consoles))
        self.assertEqual(
            list(consoles),
            sorted(consoles, key=lambda item: (item.name.casefold(), item.id)),
        )

    def test_discover_facade_root_mode_publishes_candidates(self) -> None:
        """LIB-39, LIB-41, LIB-42: the public service discovers and publishes folder candidates."""
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            emulator = executable(root / ("retroarch.exe" if sys.platform == "win32"
                                          else "retroarch"))
            published: list[EmulatorCandidate] = []
            with mock.patch.object(Path, "home", return_value=root / "home"):
                result = self.launch.discover(
                    1, Cancellation(), root=root, publish=published.append,
                )
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("RetroArch", emulator, True),),
        )
        self.assertEqual(published, list(result.candidates))


if __name__ == "__main__":
    unittest.main()
