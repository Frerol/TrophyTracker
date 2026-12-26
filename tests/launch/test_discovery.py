from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from trophytracker.errors import Cancelled
from trophytracker.jobs import Cancellation
from trophytracker.launch import DiscoveryResult, EmulatorCandidate
from trophytracker.launch import discovery as discovery_module
from trophytracker.launch.discovery import _common_roots, _parse_flatpak_inventory

from .support import FakeInventoryProcess, executable, plain, symlink_or_skip


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def discover(self, console_id: int, *, root: Path | None = None,
                 environment: dict[str, str] | None = None,
                 platform: str = "linux", publish=None) -> DiscoveryResult:
        return discovery_module.discover(
            console_id, Cancellation(), root=root, publish=publish,
            environment={} if environment is None else environment,
            home=self.home, platform=platform,
        )

    def test_matching_aliases_filters_and_ignores_installers(self) -> None:
        """LIB-40, LIB-42: known aliases and portable suffixes match; installers and junk do not."""
        folder = self.root / "portable"
        executable(folder / "PPSSPPWindows64.exe")
        executable(folder / "PPSSPP-setup.exe")
        executable(folder / "PPSSPP-updater.exe")
        executable(folder / "PPSSPP.tar.gz")
        result = self.discover(41, root=folder)
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("PPSSPP", folder / "PPSSPPWindows64.exe", False),),
        )
        self.assertFalse(result.limited)
        self.assertEqual(result.warnings, ())

        mixed = self.root / "mixed"
        executable(mixed / "retroarch")
        executable(mixed / "RetroArch-Win64-x64.exe")
        executable(mixed / "retroarch-updater")
        executable(mixed / "mgba-0.10.3-x64")
        executable(mixed / "mgba-qt")
        executable(mixed / "DuckStation-qt")
        self.assertEqual(
            [c.executable.name for c in self.discover(1, root=mixed).candidates],
            ["retroarch", "RetroArch-Win64-x64.exe"],
        )
        gba = self.discover(5, root=mixed)
        mgba = [c for c in gba.candidates if c.name == "mGBA"]
        self.assertEqual(
            {c.executable.name for c in mgba},
            {"mgba-0.10.3-x64", "mgba-qt"},
        )
        self.assertTrue(all(not c.needs_core for c in mgba))
        duckstation = [
            c for c in self.discover(12, root=mixed).candidates
            if c.name == "DuckStation"
        ]
        self.assertEqual([c.executable.name for c in duckstation], ["DuckStation-qt"])
        self.assertEqual(self.discover(999, root=mixed).candidates, ())

    def test_console_mapping_specific_emulators(self) -> None:
        """LIB-42: filtering uses the emulator console table."""
        folder = self.root / "consoles"
        for name in ("duckstation", "pcsx2", "dolphin-emu", "mame"):
            executable(folder / name)
        self.assertEqual([c.name for c in self.discover(12, root=folder).candidates], ["DuckStation"])
        self.assertEqual([c.name for c in self.discover(21, root=folder).candidates], ["PCSX2"])
        self.assertEqual([c.name for c in self.discover(19, root=folder).candidates], ["Dolphin"])
        self.assertEqual([c.name for c in self.discover(27, root=folder).candidates], ["MAME"])
        executable(folder / "mednafen")
        self.assertEqual([c.name for c in self.discover(76, root=folder).candidates], ["Mednafen"])
        retroarch = executable(folder / "retroarch")
        self.assertEqual(
            self.discover(81, root=folder).candidates,
            (
                EmulatorCandidate("Mednafen", folder / "mednafen", False),
                EmulatorCandidate("RetroArch", retroarch, True),
            ),
        )

    def test_linux_excludes_bare_dolphin_and_hidden_and_skipped_directories(self) -> None:
        """LIB-40: Linux excludes bare dolphin, hidden directories, skipped names and directory symlinks."""
        folder = self.root / "tree"
        executable(folder / "dolphin")
        executable(folder / "dolphin-emu")
        executable(folder / ".hidden" / "retroarch")
        executable(folder / "node_modules" / "retroarch")
        executable(folder / "cache" / "retroarch")
        executable(folder / "__pycache__" / "retroarch")
        executable(folder / "$RECYCLE.BIN" / "retroarch")
        executable(folder / "System Volume Information" / "retroarch")
        executable(folder / "real" / "mgba")
        symlink_or_skip(self, folder / "linked", folder / "real", directory=True)
        result = self.discover(19, root=folder)
        self.assertEqual(
            [c.executable.name for c in result.candidates],
            ["dolphin-emu"],
        )
        self.assertEqual(
            [c.executable.name for c in self.discover(1, root=folder).candidates],
            [],
        )
        self.assertEqual(
            [c.executable.name for c in self.discover(5, root=folder).candidates],
            ["mgba"],
        )

    def test_linux_requires_executable_bit_but_accepts_exe_builds(self) -> None:
        """LIB-40: native Linux files must be executable while .exe builds are recognized."""
        folder = self.root / "bits"
        plain(folder / "retroarch")
        plain(folder / "PPSSPPWindows64.exe")
        # Windows cannot represent a missing POSIX execute bit.
        access = (mock.patch.object(discovery_module.os, "access", return_value=False)
                  if sys.platform == "win32" else nullcontext())
        with access:
            self.assertEqual(self.discover(1, root=folder).candidates, ())
            self.assertEqual(
                [c.executable.name for c in self.discover(41, root=folder).candidates],
                ["PPSSPPWindows64.exe"],
            )

    def test_symlink_aliases_deduplicate_preserving_usable_path(self) -> None:
        """LIB-40: aliases resolving to the same executable appear once."""
        folder = self.root / "links"
        target = executable(folder / "retroarch")
        symlink_or_skip(self, folder / "retroarch-qt", target)
        result = self.discover(1, root=folder)
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("RetroArch", target, True),),
        )

    def test_windows_alias_with_bare_dolphin_and_extra_locations(self) -> None:
        """LIB-39, LIB-40: Windows uses .exe builds, extra locations and allows bare dolphin."""
        folder = self.root / "win"
        executable(folder / "Dolphin.exe")
        result = self.discover(19, root=folder, platform="win32")
        self.assertEqual(
            [c.executable.name for c in result.candidates],
            ["Dolphin.exe"],
        )
        self.assertTrue(discovery_module._match_executable("dolphin", linux=False))
        self.assertIsNone(discovery_module._match_executable("dolphin", linux=True))

    def test_common_roots_include_platform_locations(self) -> None:
        """LIB-39: common locations include PATH, home folders and platform directories."""
        (self.home / "Applications").mkdir()
        (self.home / "Transferências").mkdir()
        path_bin = self.root / "bin"
        path_bin.mkdir()
        roots = _common_roots({"PATH": str(path_bin)}, self.home, "linux")
        self.assertIn(path_bin, roots)
        self.assertIn(self.home / "Applications", roots)
        self.assertIn(self.home / "Transferências", roots)
        self.assertIn(Path("/opt"), roots)
        self.assertIn(self.home / ".local" / "bin", roots)
        self.assertIn(self.home / ".local" / "opt", roots)
        self.assertIn(self.home / "AppImages", roots)

        (self.home / "Desktop").mkdir()
        windows_roots = _common_roots({
            "PATH": "C:\\tools;D:\\emu",
            "ProgramFiles": "C:\\Program Files",
            "ProgramFiles(x86)": "C:\\PF86",
            "LOCALAPPDATA": "C:\\Local",
        }, self.home, "win32")
        for expected in (
            Path("C:\\tools"), Path("D:\\emu"), Path("C:\\Program Files"),
            Path("C:\\PF86"), Path("C:\\Local"), self.home / "Desktop",
        ):
            self.assertIn(expected, windows_roots)

    @unittest.skipUnless(sys.platform == "win32", "Windows paths")
    def test_windows_system_folders_do_not_use_up_the_search(self) -> None:
        """LIB-39, LIB-41: W-03, PATH entries inside the Windows folder are not walked."""
        roots = _common_roots({
            "Path": "C:\\WINDOWS\\system32;C:\\Windows;C:\\Windows\\System32\\Wbem;C:\\WindowsTools;D:\\emu",
            "SystemRoot": "C:\\WINDOWS", "ProgramFiles": "C:\\Program Files",
        }, self.home, "win32")
        self.assertEqual(roots, [Path("C:\\WindowsTools"), Path("D:\\emu"), Path("C:\\Program Files")])

    def test_common_location_discovery_respects_environment_and_does_not_execute(self) -> None:
        """LIB-39: common-location discovery uses PATH and home folders without running files."""
        path_dir = self.root / "pathbin"
        executable(path_dir / "retroarch")
        executable(self.home / "Downloads" / "retroarch-qt")
        executable(self.home / "Applications" / "mgba")
        marker = self.root / "executed"
        executable(
            self.home / "Games" / "retroarch-x64",
            f"#!/bin/sh\ntouch '{marker}'\n".encode(),
        )
        roots = [
            Path(part) for part in
            _common_roots({"PATH": str(path_dir)}, self.home, "linux")
            if str(part).startswith(str(self.root))
        ]
        with mock.patch.object(discovery_module, "_common_roots", return_value=roots):
            result = discovery_module.discover(
                1, Cancellation(), environment={"PATH": str(path_dir)},
                home=self.home, platform="linux",
            )
        names = {c.executable for c in result.candidates}
        self.assertIn(path_dir / "retroarch", names)
        self.assertIn(self.home / "Downloads" / "retroarch-qt", names)
        self.assertIn(self.home / "Games" / "retroarch-x64", names)
        self.assertFalse(marker.exists())
        self.assertFalse(any(c.name == "mGBA" for c in result.candidates))

    def test_chosen_folder_is_limited_to_tree(self) -> None:
        """LIB-39: chosen-folder mode only searches the chosen tree and skips Flatpak."""
        outside = executable(self.root / "outside" / "retroarch")
        chosen = self.root / "chosen"
        inside = executable(chosen / "nested" / "retroarch")
        fake_flatpak = self.root / "fakebin" / "flatpak"
        executable(fake_flatpak)
        with mock.patch.object(discovery_module, "_query_flatpak") as query:
            result = self.discover(
                1, root=chosen,
                environment={"PATH": str(fake_flatpak.parent)},
            )
        query.assert_not_called()
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("RetroArch", inside, True),),
        )
        self.assertNotIn(outside, [c.executable for c in result.candidates])

    def test_publish_is_incremental_and_cancellation_stops(self) -> None:
        """LIB-41: candidates are published as found and cancellation stops the search."""
        folder = self.root / "publish"
        executable(folder / "mgba")
        executable(folder / "mgba-qt")
        token = Cancellation()
        published: list[EmulatorCandidate] = []

        def publish(candidate: EmulatorCandidate) -> None:
            published.append(candidate)
            token.cancel()

        with self.assertRaises(Cancelled):
            discovery_module.discover(
                5, token, root=folder, publish=publish,
                environment={}, home=self.home, platform="linux",
            )
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0].executable.name, "mgba")

        pre_cancelled = Cancellation()
        pre_cancelled.cancel()
        with self.assertRaises(Cancelled):
            discovery_module.discover(
                5, pre_cancelled, root=folder, environment={}, home=self.home,
                platform="linux",
            )

    def test_depth_limit_seven_and_limited_warning(self) -> None:
        """LIB-41: depth beyond seven directories is not searched and reports limited."""
        shallow = self.root / "shallow"
        nested = shallow
        for index in range(7):
            nested = nested / f"d{index}"
        executable(nested / "retroarch")
        found = self.discover(1, root=shallow)
        self.assertEqual(len(found.candidates), 1)
        self.assertFalse(found.limited)

        deep = self.root / "deep"
        nested = deep
        for index in range(8):
            nested = nested / f"d{index}"
        executable(nested / "retroarch")
        result = self.discover(1, root=deep)
        self.assertEqual(result.candidates, ())
        self.assertTrue(result.limited)
        self.assertTrue(result.warnings)

    def test_directory_limit_marks_limited(self) -> None:
        """LIB-41: the directory budget bounds the search and reports it."""
        folder = self.root / "many"
        for index in range(4):
            executable(folder / f"d{index}" / "retroarch")
        with mock.patch.object(discovery_module, "MAX_DIRECTORIES", 2):
            result = self.discover(1, root=folder)
        self.assertTrue(result.limited)
        self.assertTrue(result.warnings)
        self.assertLessEqual(len(result.candidates), 1)

    def test_time_limit_marks_limited(self) -> None:
        """LIB-41: the time budget bounds the search and reports it."""
        folder = self.root / "slow"
        executable(folder / "retroarch")
        calls = 0

        def clock() -> float:
            nonlocal calls
            calls += 1
            return 0.0 if calls == 1 else 100.0

        with mock.patch.object(discovery_module, "monotonic", side_effect=clock):
            result = self.discover(1, root=folder)
        self.assertTrue(result.limited)
        self.assertEqual(result.candidates, ())
        self.assertTrue(result.warnings)

    def test_missing_chosen_root_reports_warning(self) -> None:
        """LIB-41: an unreadable or missing chosen folder is reported."""
        missing = self.root / "absent"
        result = self.discover(1, root=missing)
        self.assertEqual(result.candidates, ())
        self.assertFalse(result.limited)
        self.assertTrue(any(str(missing) in warning for warning in result.warnings))

    def test_flatpak_inventory_rows_filter_and_preserve_installations(self) -> None:
        """LIB-43: Flatpak inventory is queried before local search and keeps distinct installations."""
        bin_dir = self.root / "flatpak-bin"
        flatpak = executable(bin_dir / "flatpak")
        output = "\n".join([
            "org.libretro.RetroArch\tuser",
            "org.libretro.RetroArch\tsystem",
            "org.libretro.RetroArch\tuser",
            "malformed-row",
            "org.libretro.RetroArch\tuser\textra",
            "org.example.Unknown\tuser",
            "net.pcsx2.PCSX2\tuser",
        ])
        process = FakeInventoryProcess(output=output)
        local_root = self.root / "local"
        executable(local_root / "retroarch")
        with mock.patch.object(discovery_module.shutil, "which", return_value=str(flatpak)), \
                mock.patch("trophytracker.child_process.spawn_child", return_value=process) as popen, \
                mock.patch.object(discovery_module, "_common_roots", return_value=[local_root]):
            result = discovery_module.discover(
                1, Cancellation(), environment={"PATH": str(bin_dir)},
                home=self.home, platform="linux",
            )
        self.assertEqual(
            popen.call_args.args[0],
            [str(flatpak), "list", "--app", "--columns=application,installation"],
        )
        flatpaks = [c for c in result.candidates if c.flatpak_id is not None]
        self.assertEqual(
            [(c.flatpak_id, c.installation) for c in flatpaks],
            [("org.libretro.RetroArch", "user"), ("org.libretro.RetroArch", "system")],
        )
        self.assertTrue(all(c.name == "RetroArch" and c.needs_core for c in flatpaks))
        self.assertTrue(all(c.executable == flatpak for c in flatpaks))
        self.assertEqual(
            result.candidates[-1],
            EmulatorCandidate("RetroArch", local_root / "retroarch", True),
        )
        self.assertEqual(
            _parse_flatpak_inventory("org.a.b\tuser\nbad\norg.a.b\tuser\n"),
            [("org.a.b", "user")],
        )

    def test_flatpak_inventory_failure_continues_local_discovery(self) -> None:
        """LIB-43: a query failure warns and local discovery continues."""
        bin_dir = self.root / "flatpak-bin"
        flatpak = executable(bin_dir / "flatpak")
        process = FakeInventoryProcess(output="", returncode=1)
        local_root = self.root / "local"
        executable(local_root / "retroarch")
        with mock.patch.object(discovery_module.shutil, "which", return_value=str(flatpak)), \
                mock.patch("trophytracker.child_process.spawn_child", return_value=process), \
                mock.patch.object(discovery_module, "_common_roots", return_value=[local_root]):
            result = discovery_module.discover(
                1, Cancellation(), environment={"PATH": str(bin_dir)},
                home=self.home, platform="linux",
            )
        self.assertTrue(any("Flatpak" in warning for warning in result.warnings))
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("RetroArch", local_root / "retroarch", True),),
        )

    def test_flatpak_inventory_timeout_stops_process_and_continues(self) -> None:
        """LIB-43: a timed-out inventory process is stopped and local discovery continues."""
        bin_dir = self.root / "flatpak-bin"
        flatpak = executable(bin_dir / "flatpak")
        process = FakeInventoryProcess()
        local_root = self.root / "local"
        executable(local_root / "retroarch")
        with mock.patch.object(discovery_module.shutil, "which", return_value=str(flatpak)), \
                mock.patch("trophytracker.child_process.spawn_child", return_value=process), \
                mock.patch.object(discovery_module, "INVENTORY_TIMEOUT_SECONDS", 0.0), \
                mock.patch.object(discovery_module, "_common_roots", return_value=[local_root]):
            result = discovery_module.discover(
                1, Cancellation(), environment={"PATH": str(bin_dir)},
                home=self.home, platform="linux",
            )
        self.assertTrue(process.terminated)
        self.assertTrue(any("timed out" in warning for warning in result.warnings))
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate("RetroArch", local_root / "retroarch", True),),
        )

    def test_flatpak_inventory_cancellation_stops_process(self) -> None:
        """LIB-43: cancellation stops the inventory process and reports cancellation."""
        bin_dir = self.root / "flatpak-bin"
        flatpak = executable(bin_dir / "flatpak")
        token = Cancellation()

        def on_communicate(process, timeout):
            token.cancel()
            raise subprocess.TimeoutExpired(cmd="flatpak", timeout=timeout or 0)

        process = FakeInventoryProcess(on_communicate=on_communicate)
        with mock.patch.object(discovery_module.shutil, "which", return_value=str(flatpak)), \
                mock.patch("trophytracker.child_process.spawn_child", return_value=process), \
                mock.patch.object(discovery_module, "_common_roots", return_value=[]):
            with self.assertRaises(Cancelled):
                discovery_module.discover(
                    1, token, environment={"PATH": str(bin_dir)},
                    home=self.home, platform="linux",
                )
        self.assertTrue(process.terminated)


if __name__ == "__main__":
    unittest.main()
