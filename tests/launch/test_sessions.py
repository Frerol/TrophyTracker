from datetime import timedelta
from pathlib import Path
from threading import Condition, enumerate as active_threads
import unittest
from unittest import mock

from trophytracker.domain import Console, EmulatorConfig, Fingerprint, Game, RomCopy
from trophytracker.errors import LaunchError, StorageError
from trophytracker.launch import MissingEmulatorError, MissingRomError, Launch

from .support import FakeProcess
from ..support import FoundationTest, NOW


class LaunchSessionTests(FoundationTest):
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
        spawn_patcher = mock.patch(
            "trophytracker.launch.service._spawn", side_effect=self._fake_spawn,
        )
        self.spawn_patch = spawn_patcher.start()
        self.addCleanup(spawn_patcher.stop)
        self.wall = NOW
        self.mono = 100.0
        self.launch = Launch(
            self.app, clock=lambda: self.wall, monotonic=lambda: self.mono,
        )
        self.finish_calls: list[tuple[int, int | None]] = []
        self.finish_results: list[object] = []
        self.finish_error: BaseException | None = None
        self._finish_condition = Condition()
        real_finish = self.app.sessions.finish

        def tracked_finish(session, duration: int | None):
            if self.finish_error is not None:
                raise self.finish_error
            result = real_finish(session, duration)
            with self._finish_condition:
                self.finish_calls.append((session.id, duration))
                self.finish_results.append(result)
                self._finish_condition.notify_all()
            return result

        finish_patcher = mock.patch.object(
            self.app.sessions, "finish", side_effect=tracked_finish,
        )
        finish_patcher.start()
        self.addCleanup(finish_patcher.stop)
        self._initial_threads = set(active_threads())
        self.addCleanup(self._settle_threads)

    def _fake_spawn(self, argv: tuple[str, ...]) -> FakeProcess:
        process = FakeProcess(pid=6000 + len(self.spawned))
        self.spawned.append((argv, process))
        return process

    def _settle_threads(self) -> None:
        for _, process in self.spawned:
            if process.returncode is None:
                process.abandon()
        for thread in active_threads():
            if (thread not in self._initial_threads
                    and thread.name.startswith("trophytracker-launch-")):
                thread.join(5)

    def _watchers(self) -> list:
        return [
            thread for thread in active_threads()
            if thread not in self._initial_threads
            and thread.name.startswith("trophytracker-launch-")
        ]

    def _wait_finishes(self, count: int) -> None:
        with self._finish_condition:
            self.assertTrue(
                self._finish_condition.wait_for(lambda: len(self.finish_calls) >= count, 5),
                f"Expected {count} finished sessions, got {len(self.finish_calls)}",
            )

    def add_copy(self, name: str, *, game_id: int | None = None,
                 account_id: int | None = None) -> RomCopy:
        path = self.romdir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"rom data")
        stat = path.stat()
        return self.app.roms.save_scan(
            self.alice if account_id is None else account_id, path, 5,
            "abc123", Fingerprint(stat.st_size, stat.st_mtime_ns), NOW, game_id,
        )

    def configure(self, executable: str = "/opt/emu", **options) -> None:
        self.app.emulators.save(EmulatorConfig(5, Path(executable), **options))

    def test_forty_minute_session_records_unknown_then_observed_duration(self) -> None:
        """PLAN-SESSION-1: start row has unknown duration, native exit records 40 minutes."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure()
        result = self.launch.play_copy(self.alice, copy.id)
        argv, process = self.spawned[0]
        self.assertEqual(argv, (str(Path("/opt/emu")), str(copy.path)))
        self.assertTrue(process.waiting.wait(5))
        self.assertEqual(process.waits, 1)
        self.assertEqual(process.polls, 0)
        stored = self.app.sessions.for_account(self.alice)
        self.assertEqual(len(stored), 1)
        row = stored[0]
        self.assertEqual(
            (row.account_id, row.game_id, row.rom_id, row.title, row.console_id, row.emulator),
            (self.alice, 42, copy.id, "Summit", 5, "emu"),
        )
        self.assertEqual(row.started_at, NOW)
        self.assertIsNone(row.duration_seconds)
        self.assertEqual(self.launch.session(self.alice), result.session)
        self.assertTrue(result.recency_saved)

        self.wall += timedelta(minutes=40)
        self.mono += 2400.0
        process.returncode = 0
        self._wait_finishes(1)
        finished = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual(finished.id, row.id)
        self.assertEqual(finished.duration_seconds, 2400)
        self.assertIsNone(self.launch.session(self.alice))
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)

    def test_launcher_exiting_early_leaves_unknown_duration(self) -> None:
        """PLAN-SESSION-1: an early-exiting launcher never produces an estimated duration."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure("/opt/EmuDeck/tools/launchers/retroarch.sh")
        self.launch.play_copy(self.alice, copy.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        self.mono += 5.0
        process.returncode = 0
        self._watchers()[0].join(5)
        self.assertEqual(self.finish_calls, [])
        rows = self.app.sessions.for_account(self.alice)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].duration_seconds)

        flatpak = self.add_copy("Selection.gba", game_id=43)
        self.configure("/usr/bin/flatpak", flatpak_id="org.libretro.RetroArch",
                       installation="user")
        self.launch.play_copy(self.alice, flatpak.id)
        _, process = self.spawned[1]
        self.assertTrue(process.waiting.wait(5))
        self.mono += 59.0
        process.returncode = 0
        self._watchers()[-1].join(5)
        self.assertEqual(len(self.finish_calls), 0)
        rows = self.app.sessions.for_account(self.alice)
        self.assertEqual([row.duration_seconds for row in rows], [None, None])
        self.assertIn("RetroArch", {row.emulator for row in rows})

    def test_wrapper_that_stays_for_the_game_records_its_duration(self) -> None:
        """PLAN-SESSION-1: a script or Flatpak that waits for the emulator observes the end."""
        copy = self.add_copy("Summit.gba", game_id=42)
        for count, options in enumerate((
            {"executable": "/opt/EmuDeck/tools/launchers/retroarch.sh"},
            {"executable": "/usr/bin/flatpak", "flatpak_id": "org.libretro.RetroArch",
             "installation": "user"},
        ), 1):
            self.wall += timedelta(hours=1)
            self.configure(**options)
            self.launch.play_copy(self.alice, copy.id)
            _, process = self.spawned[-1]
            self.assertTrue(process.waiting.wait(5))
            self.mono += 2400.0
            process.returncode = 0
            self._wait_finishes(count)
            self.assertEqual(self.app.sessions.for_account(self.alice)[0].duration_seconds, 2400)

    def test_closing_application_first_keeps_unknown_session_and_leaves_emulator(self) -> None:
        """PLAN-SESSION-1: closing first leaves unknown duration without waiting or closing."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure()
        self.launch.play_copy(self.alice, copy.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        watcher, = self._watchers()
        self.assertTrue(watcher.daemon)
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)
        process.abandon()
        watcher.join(5)
        rows = self.app.sessions.for_account(self.alice)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].duration_seconds)
        self.assertEqual(self.finish_calls, [])
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)

    def test_account_removed_during_session_removes_row_and_count(self) -> None:
        """PLAN-SESSION-1: removal counts and deletes sessions while the game is running."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure()
        self.launch.play_copy(self.alice, copy.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        self.assertEqual(self.app.accounts.removal_counts(self.alice)["sessions"], 1)
        self.app.accounts.remove(self.alice)
        self.assertEqual(self.app.sessions.for_account(self.alice), ())
        self.mono += 60.0
        process.returncode = 0
        self._wait_finishes(1)
        self.assertEqual(self.finish_results, [None])
        self.assertEqual(self.app.sessions.for_account(self.alice), ())

    def test_account_switched_during_session_keeps_original_owner(self) -> None:
        """PLAN-SESSION-1: switching the displayed account does not reassign a session."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure()
        self.launch.play_copy(self.alice, copy.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        self.app.accounts.activate(self.bob)
        self.mono += 600.0
        process.returncode = 0
        self._wait_finishes(1)
        alice_rows = self.app.sessions.for_account(self.alice)
        self.assertEqual(len(alice_rows), 1)
        self.assertEqual(alice_rows[0].account_id, self.alice)
        self.assertEqual(alice_rows[0].duration_seconds, 600)
        self.assertEqual(self.app.sessions.for_account(self.bob), ())

    def test_two_games_running_at_once_create_two_sessions(self) -> None:
        """PLAN-SESSION-1: concurrent launches are independent sessions."""
        first = self.add_copy("first.gba", game_id=42)
        second = self.add_copy("second.gba", game_id=43)
        self.configure()
        self.launch.play_copy(self.alice, first.id)
        self.mono = 200.0
        self.launch.play_copy(self.alice, second.id)
        _, process_a = self.spawned[0]
        _, process_b = self.spawned[1]
        self.assertTrue(process_a.waiting.wait(5))
        self.assertTrue(process_b.waiting.wait(5))
        self.assertEqual(len(self.app.sessions.for_account(self.alice)), 2)
        self.mono = 300.0
        process_a.returncode = 0
        self._wait_finishes(1)
        rows = {row.game_id: row for row in self.app.sessions.for_account(self.alice)}
        self.assertEqual(rows[42].duration_seconds, 200)
        self.assertIsNone(rows[43].duration_seconds)
        self.mono = 700.0
        process_b.returncode = 0
        self._wait_finishes(2)
        rows = {row.game_id: row for row in self.app.sessions.for_account(self.alice)}
        self.assertEqual((rows[42].duration_seconds, rows[43].duration_seconds), (200, 500))

    def test_storage_failures_never_fail_a_successful_launch(self) -> None:
        """PLAN-SESSION-1: start/finish storage failures keep the launch and unknown row."""
        copy = self.add_copy("Summit.gba", game_id=42)
        self.configure()
        with mock.patch.object(self.app.sessions, "start", side_effect=StorageError("full")), \
                self.assertLogs("trophytracker.launch.service", level="WARNING"):
            result = self.launch.play_copy(self.alice, copy.id)
        self.assertEqual(len(self.spawned), 1)
        self.assertTrue(result.recency_saved)
        self.assertEqual(self.app.sessions.for_account(self.alice), ())
        self.assertEqual(self.launch.session(self.alice), result.session)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        process.returncode = 0
        self._watchers()[0].join(5)

        second = self.add_copy("Selection.gba", game_id=43)
        self.launch.play_copy(self.alice, second.id)
        _, process = self.spawned[1]
        self.assertTrue(process.waiting.wait(5))
        watcher = self._watchers()[-1]
        self.finish_error = StorageError("full")
        with self.assertLogs("trophytracker.launch.service", level="WARNING"):
            self.mono += 120.0
            process.returncode = 0
            watcher.join(5)
        rows = self.app.sessions.for_account(self.alice)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].duration_seconds)

    def test_failed_launches_store_nothing(self) -> None:
        """PLAN-SESSION-1: launch failures do not create session rows."""
        copy = self.add_copy("Missing.gba", game_id=42)
        copy.path.unlink()
        self.configure()
        with self.assertRaises(MissingRomError):
            self.launch.play_copy(self.alice, copy.id)
        present = self.add_copy("Present.gba", game_id=43)
        self.app.emulators.remove(5)
        with self.assertRaises(MissingEmulatorError):
            self.launch.play_copy(self.alice, present.id)
        self.configure()
        self.spawn_patch.side_effect = OSError("permission denied")
        with self.assertRaises(LaunchError):
            self.launch.play_copy(self.alice, present.id)
        self.assertEqual(self.app.sessions.for_account(self.alice), ())
        self.assertEqual(self.spawned, [])

    def test_unmatched_rom_session_keeps_rom_and_title_after_index_removal(self) -> None:
        """PLAN-SESSION-1: unmatched sessions identify the ROM by id and title."""
        copy = self.add_copy("Dawn (JP).gba", game_id=None)
        self.configure()
        self.launch.play_copy(self.alice, copy.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        row = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual((row.game_id, row.rom_id, row.title, row.console_id),
                         (None, copy.id, "Dawn", 5))
        self.mono += 90.0
        process.returncode = 0
        self._wait_finishes(1)
        self.assertTrue(self.app.roms.forget_copy(self.alice, copy.id))
        kept = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual((kept.game_id, kept.rom_id, kept.title, kept.duration_seconds),
                         (None, None, "Dawn", 90))

    def test_system_clock_changes_do_not_falsify_duration(self) -> None:
        """PLAN-SESSION-1: duration uses monotonic time while start remains UTC."""
        first = self.add_copy("Summit.gba", game_id=42)
        second = self.add_copy("Selection.gba", game_id=43)
        self.configure()
        self.launch.play_copy(self.alice, first.id)
        _, process = self.spawned[0]
        self.assertTrue(process.waiting.wait(5))
        self.wall = NOW - timedelta(hours=3)
        self.mono += 2400.0
        process.returncode = 0
        self._wait_finishes(1)
        row = self.app.sessions.for_account(self.alice)[0]
        self.assertEqual((row.started_at, row.duration_seconds), (NOW, 2400))

        self.wall = NOW + timedelta(hours=7)
        self.mono = 10000.0
        self.launch.play_copy(self.alice, second.id)
        _, process = self.spawned[1]
        self.assertTrue(process.waiting.wait(5))
        self.wall = NOW - timedelta(days=2)
        self.mono += 600.0
        process.returncode = 0
        self._wait_finishes(2)
        rows = {row.game_id: row for row in self.app.sessions.for_account(self.alice)}
        self.assertEqual(rows[43].duration_seconds, 600)
        self.assertEqual(rows[43].started_at, NOW + timedelta(hours=7))
        self.assertEqual(rows[42].started_at, NOW)


if __name__ == "__main__":
    unittest.main()
