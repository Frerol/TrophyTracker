from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from trophytracker.errors import Cancelled
from trophytracker.jobs import Cancellation
from trophytracker.launch import CoreDiscoveryResult, InstalledCore, Launch
from trophytracker.launch import cores as cores_module
from trophytracker.launch.cores import discover_cores

from .support import symlink_or_skip


class CoreDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        (self.home / ".config" / "retroarch").mkdir(parents=True)

    def native_folders(self) -> tuple[Path, Path]:
        base = self.home / ".config" / "retroarch"
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
        return cores, info

    def flatpak_folders(self) -> tuple[Path, Path]:
        base = self.home / ".var" / "app" / "org.libretro.RetroArch" / "config" / "retroarch"
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
        return cores, info

    def add_core(self, cores: Path, info: Path, stem: str, corename: str,
                 database: str, suffix: str = ".so") -> tuple[Path, Path]:
        core_path = cores / f"{stem}{suffix}"
        core_path.write_bytes(b"core")
        info_path = info / f"{stem}.info"
        info_path.write_text(
            f'display_name = "Test ({corename})"\n'
            f'corename = "{corename}"\n'
            f'systemid = "test"\n'
            f'database = "{database}"\n',
            encoding="utf-8",
        )
        return core_path, info_path

    def discover(self, console_id: int, executable: Path, **kwargs):
        defaults = {
            "home": self.home,
            "platform": "linux",
            "environment": {},
        }
        defaults.update(kwargs)
        return discover_cores(
            console_id, executable, Cancellation(), **defaults,
        )

    def test_native_layout_single_match_is_preselected(self) -> None:
        """LIB-44, GUI-SET-4: native RetroArch cores come from ~/.config/retroarch."""
        cores, info = self.native_folders()
        core_path, info_path = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System|"
            "Nintendo - Sufami Turbo|Nintendo - Satellaview",
        )
        result = self.discover(3, self.root / "retroarch")
        self.assertTrue(result.is_retroarch)
        self.assertEqual(
            result.cores,
            (InstalledCore("Snes9x", core_path, info_path),),
        )
        self.assertEqual(result.default, core_path)
        self.assertEqual(result.cores_directory, cores)
        self.assertEqual(result.info_directory, info)

    def test_flatpak_layout_uses_flatpak_folders(self) -> None:
        """LIB-44, GUI-SET-4: Flatpak RetroArch uses its usual app config folders."""
        cores, info = self.flatpak_folders()
        core_path, _ = self.add_core(
            cores, info, "mgba_libretro", "mGBA",
            "Nintendo - Game Boy Advance",
        )
        result = self.discover(
            5, self.root / "flatpak", flatpak_id="org.libretro.RetroArch",
        )
        self.assertTrue(result.is_retroarch)
        self.assertEqual([core.path for core in result.cores], [core_path])
        self.assertEqual(result.default, core_path)
        self.assertEqual(result.cores_directory, cores)

    def test_custom_config_directories_expand_home(self) -> None:
        """LIB-44: libretro_directory and libretro_info_path in retroarch.cfg are used."""
        custom_cores = self.home / "custom cores"
        custom_info = self.home / "custom info"
        custom_cores.mkdir()
        custom_info.mkdir()
        core_path, _ = self.add_core(
            custom_cores, custom_info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        cfg = self.home / ".config" / "retroarch" / "retroarch.cfg"
        cfg.write_text(
            'libretro_directory = "~/custom cores"\n'
            'libretro_info_path = "~/custom info"\n',
            encoding="utf-8",
        )
        result = self.discover(3, self.root / "retroarch")
        self.assertEqual([core.path for core in result.cores], [core_path])
        self.assertEqual(result.cores_directory, custom_cores)
        self.assertEqual(result.info_directory, custom_info)

    def test_windows_layout_uses_folders_beside_executable(self) -> None:
        """LIB-44: Windows RetroArch uses cores and info beside retroarch.exe."""
        windows = self.root / "RetroArch"
        cores = windows / "cores"
        info = windows / "info"
        cores.mkdir(parents=True)
        info.mkdir()
        executable = windows / "retroarch.exe"
        executable.write_bytes(b"exe")
        core_path, _ = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
            suffix=".dll",
        )
        result = self.discover(3, executable, platform="win32")
        self.assertTrue(result.is_retroarch)
        self.assertEqual([core.path for core in result.cores], [core_path])
        self.assertEqual(result.default, core_path)
        self.assertEqual(result.cores_directory, cores)

    def test_several_matches_use_documented_default_and_ask_otherwise(self) -> None:
        """LIB-44: several SNES matches default to Snes9x; unknown choices ask the user."""
        cores, info = self.native_folders()
        snes, _ = self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        self.add_core(
            cores, info, "bsnes_libretro", "bsnes",
            "Nintendo - Super Nintendo Entertainment System",
        )
        snes_result = self.discover(3, self.root / "retroarch")
        self.assertEqual([core.name for core in snes_result.cores], ["bsnes", "Snes9x"])
        self.assertEqual(snes_result.default, snes)

        psx_cores, psx_info = self.home / "psx" / "cores", self.home / "psx" / "info"
        psx_cores.mkdir(parents=True)
        psx_info.mkdir()
        self.add_core(
            psx_cores, psx_info, "beetle_psx_libretro", "Beetle PSX",
            "Sony - PlayStation",
        )
        self.add_core(
            psx_cores, psx_info, "duckstation_libretro", "DuckStation",
            "Sony - PlayStation",
        )
        cfg = self.home / ".config" / "retroarch" / "retroarch.cfg"
        cfg.write_text(
            f'libretro_directory = "{psx_cores}"\n'
            f'libretro_info_path = "{psx_info}"\n',
            encoding="utf-8",
        )
        psx_result = self.discover(12, self.root / "retroarch")
        self.assertEqual(
            [core.name for core in psx_result.cores],
            ["Beetle PSX", "DuckStation"],
        )
        self.assertIsNone(psx_result.default)

    def test_single_match_without_default_is_preselected(self) -> None:
        """LIB-44: the only match is preselected even without a well-known default."""
        cores, info = self.native_folders()
        core_path, _ = self.add_core(
            cores, info, "duckstation_libretro", "DuckStation",
            "Sony - PlayStation",
        )
        result = self.discover(12, self.root / "retroarch")
        self.assertEqual(result.default, core_path)

    def test_no_matches_missing_info_and_broken_links_are_tolerated(self) -> None:
        """LIB-44: missing, broken and unreadable .info files are not suggested."""
        cores, info = self.native_folders()
        self.add_core(
            cores, info, "nes_libretro", "FCEUmm",
            "Nintendo - Nintendo Entertainment System",
        )
        (cores / "missing_info_libretro.so").write_bytes(b"core")
        broken_core = cores / "broken_libretro.so"
        symlink_or_skip(self, broken_core, cores / "does-not-exist.so")
        broken_info_core = cores / "broken_info_libretro.so"
        broken_info_core.write_bytes(b"core")
        symlink_or_skip(self, info / "broken_info_libretro.info", info / "gone.info")
        malformed_core = cores / "malformed_libretro.so"
        malformed_core.write_bytes(b"core")
        (info / "malformed_libretro.info").write_bytes(b"\xff\xfenot an info file")
        result = self.discover(3, self.root / "retroarch")
        self.assertTrue(result.is_retroarch)
        self.assertEqual(result.cores, ())
        self.assertIsNone(result.default)
        self.assertEqual(result.cores_directory, cores)

    def test_bad_encoding_is_tolerated_when_fields_are_readable(self) -> None:
        """LIB-44: malformed UTF-8 in another field does not hide a valid .info file."""
        cores, info = self.native_folders()
        core_path = cores / "snes9x_libretro.so"
        core_path.write_bytes(b"core")
        info_path = info / "snes9x_libretro.info"
        info_path.write_bytes(
            b'display_name = "\xff\xfe broken"\n'
            b'corename = "Snes9x"\n'
            b'database = "Nintendo - Super Nintendo Entertainment System"\n'
        )
        result = self.discover(3, self.root / "retroarch")
        self.assertEqual(
            result.cores,
            (InstalledCore("Snes9x", core_path, info_path),),
        )

    def test_file_count_and_size_limits_are_enforced(self) -> None:
        """LIB-44: discovery reads at most 1000 files and 256 KiB per file."""
        cores, info = self.native_folders()
        for name in ("a", "b", "c", "d"):
            self.add_core(
                cores, info, f"{name}_libretro", name.upper(),
                "Nintendo - Super Nintendo Entertainment System",
            )
        with mock.patch.object(cores_module, "MAX_FILES", 2):
            limited = self.discover(3, self.root / "retroarch")
        self.assertEqual([core.name for core in limited.cores], ["A", "B"])

        oversized_info = info / "d_libretro.info"
        oversized_info.write_bytes(b"x" * 100)
        with mock.patch.object(cores_module, "MAX_FILE_BYTES", 50):
            sized = self.discover(3, self.root / "retroarch")
        self.assertNotIn("D", [core.name for core in sized.cores])

    def test_unmapped_console_and_non_retroarch_are_empty(self) -> None:
        """LIB-44: unmapped consoles are not guessed and other emulators are ignored."""
        cores, info = self.native_folders()
        self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        unmapped = self.discover(79, self.root / "retroarch")
        self.assertTrue(unmapped.is_retroarch)
        self.assertEqual(unmapped.cores, ())
        other = self.discover(3, self.root / "mgba")
        self.assertFalse(other.is_retroarch)
        self.assertEqual(other.cores, ())
        self.assertIsNone(other.cores_directory)

    def test_cancelled_lookup_stops(self) -> None:
        """LIB-41, LIB-44: core discovery checks cancellation."""
        cores, info = self.native_folders()
        self.add_core(
            cores, info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        token = Cancellation()
        token.cancel()
        with self.assertRaises(Cancelled):
            discover_cores(
                3, self.root / "retroarch", token,
                home=self.home, platform="linux", environment={},
            )


class LaunchCoreFacadeTests(unittest.TestCase):
    def test_launch_service_exposes_core_discovery(self) -> None:
        """LIB-44: Launch.discover_cores reads the host RetroArch layout."""
        with TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            base = home / ".config" / "retroarch"
            (base / "cores").mkdir(parents=True)
            (base / "info").mkdir()
            core = base / "cores" / "snes9x_libretro.so"
            core.write_bytes(b"core")
            (base / "info" / "snes9x_libretro.info").write_text(
                'corename = "Snes9x"\n'
                'database = "Nintendo - Super Nintendo Entertainment System"\n',
                encoding="utf-8",
            )
            launch = Launch(None)  # type: ignore[arg-type]
            with mock.patch.object(Path, "home", return_value=home), \
                    mock.patch("trophytracker.launch.service.sys.platform", "linux"):
                result = launch.discover_cores(3, Path("/fake/retroarch"), Cancellation())
            self.assertIsInstance(result, CoreDiscoveryResult)
            self.assertEqual(result.default, core)


if __name__ == "__main__":
    unittest.main()
