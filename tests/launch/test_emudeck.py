from __future__ import annotations

from contextlib import nullcontext
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from trophytracker.domain import EmulatorConfig
from trophytracker.jobs import Cancellation
from trophytracker.launch import EmulatorCandidate, launch_arguments
from trophytracker.launch import cores as cores_module
from trophytracker.launch import discovery as discovery_module
from trophytracker.launch.cores import discover_cores

from .support import executable, plain


class EmuDeckDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.empty_bin = self.root / "empty-bin"
        self.empty_bin.mkdir()

    def settings(self, relative: str, text: str) -> Path:
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def launchers(self, base: Path | None = None) -> Path:
        folder = (base or (self.home / "Emulation")) / "tools" / "launchers"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def discover(
        self,
        console_id: int = 3,
        *,
        root: Path | None = None,
        extra_roots: list[Path] | None = None,
        platform: str = "linux",
    ):
        roots = list(extra_roots or [])
        with mock.patch.object(
            discovery_module, "_common_roots", return_value=roots,
        ), mock.patch.object(
            discovery_module.shutil, "which", return_value=None,
        ):
            return discovery_module.discover(
                console_id, Cancellation(), root=root,
                environment={"PATH": str(self.empty_bin)},
                home=self.home, platform=platform,
            )

    def test_settings_parse_quoted_home_tilde_and_absolute_paths(self) -> None:
        """LIB-41, LIB-44: EmuDeck settings paths may be quoted and use $HOME or ~."""
        quoted_home = self.home / "quoted home"
        launcher = executable(
            self.launchers(quoted_home) / "retroarch.sh",
            b"#!/bin/sh\nexit 0\n",
        )
        self.settings(
            ".config/EmuDeck/settings.sh",
            'cloud_sync_status=false\n'
            'emulationPath = "$HOME/quoted home" # trailing comment\n',
        )
        result = self.discover(3)
        self.assertEqual(
            result.candidates,
            (EmulatorCandidate(
                "RetroArch", launcher, True,
                emudeck_launcher=True, recommended=False,
            ),),
        )

        tilde_base = self.home / "tilde emulation"
        tilde_launcher = executable(self.launchers(tilde_base) / "retroarch.sh")
        self.settings(
            ".config/EmuDeck/settings.sh",
            "emulationPath='~/tilde emulation'\n",
        )
        result = self.discover(3)
        self.assertEqual(
            [candidate.executable for candidate in result.candidates],
            [tilde_launcher],
        )

        absolute_base = self.root / "absolute emulation"
        absolute_launcher = executable(
            self.launchers(absolute_base) / "retroarch.sh",
        )
        self.settings(
            ".config/EmuDeck/settings.sh",
            f'emulationPath="{absolute_base.as_posix()}"\n',
        )
        self.settings("emudeck/settings.sh", "")
        result = self.discover(3)
        self.assertEqual(
            [candidate.executable for candidate in result.candidates],
            [absolute_launcher],
        )

    def test_missing_or_malformed_settings_use_default_emulation_folder(self) -> None:
        """LIB-41: a missing or malformed settings file falls back to ~/Emulation."""
        default_launcher = executable(
            self.launchers() / "retroarch.sh",
        )
        result = self.discover(3)
        self.assertEqual(
            [candidate.executable for candidate in result.candidates],
            [default_launcher],
        )

        self.settings(
            ".config/EmuDeck/settings.sh",
            'emulationPath="$HOME/unterminated\n'
            "this line is not an assignment\n"
            "cloud_sync_status=maybe\n",
        )
        result = self.discover(3)
        self.assertEqual(
            [candidate.executable for candidate in result.candidates],
            [default_launcher],
        )
        self.assertFalse(result.candidates[0].recommended)

        custom = self.root / "custom"
        custom_launcher = executable(
            self.launchers(custom) / "retroarch.sh",
        )
        self.settings(
            ".config/EmuDeck/settings.sh",
            f"emulationPath={custom.as_posix()}\n"
            'cloud_sync_status="true"\n',
        )
        result = self.discover(3)
        self.assertEqual(
            [candidate.executable for candidate in result.candidates],
            [custom_launcher],
        )
        self.assertTrue(result.candidates[0].recommended)

    def test_cloud_sync_orders_and_marks_launcher(self) -> None:
        """LIB-41, GUI-SET-5: cloud sync lists the launcher first and recommends it."""
        direct_dir = self.root / "applications"
        direct = executable(direct_dir / "retroarch")
        launcher = executable(self.launchers() / "retroarch.sh")

        self.settings(
            ".config/EmuDeck/settings.sh",
            'emulationPath="$HOME/Emulation"\n'
            "cloud_sync_status=true\n"
            "api_key=not-logged\n",
        )
        enabled = self.discover(3, extra_roots=[direct_dir])
        self.assertEqual(
            enabled.candidates,
            (
                EmulatorCandidate(
                    "RetroArch", launcher, True,
                    emudeck_launcher=True, recommended=True,
                ),
                EmulatorCandidate("RetroArch", direct, True),
            ),
        )

        self.settings(
            ".config/EmuDeck/settings.sh",
            'emulationPath="$HOME/Emulation"\n'
            "cloud_sync_status=false\n",
        )
        disabled = self.discover(3, extra_roots=[direct_dir])
        self.assertEqual(
            disabled.candidates,
            (
                EmulatorCandidate("RetroArch", direct, True),
                EmulatorCandidate("RetroArch", launcher, True,
                                  emudeck_launcher=True),
            ),
        )

    def test_scripts_outside_launchers_and_non_executable_scripts_are_ignored(self) -> None:
        """LIB-41: .sh discovery is limited to executable scripts in EmuDeck's folder."""
        outside = self.root / "elsewhere"
        executable(outside / "retroarch.sh")
        self.assertEqual(self.discover(3, root=outside).candidates, ())
        self.assertEqual(
            self.discover(3, extra_roots=[outside]).candidates,
            (),
        )

        wrong_folder = self.home / "Emulation" / "tools"
        executable(wrong_folder / "retroarch.sh")
        self.assertEqual(self.discover(3).candidates, ())

        launchers = self.launchers()
        retroarch = plain(launchers / "retroarch.sh")
        # Windows cannot represent a missing POSIX execute bit.
        access = (mock.patch.object(
                      discovery_module.os, "access", wraps=discovery_module.os.access,
                      side_effect=lambda path, mode: (
                          False if path == retroarch and mode == discovery_module.os.X_OK
                          else mock.DEFAULT
                      ),
                  )
                  if sys.platform == "win32" else nullcontext())
        with access:
            self.assertEqual(self.discover(3).candidates, ())
            executable(launchers / "duckstation.sh")
            result = self.discover(12)
        self.assertEqual(
            [candidate.name for candidate in result.candidates],
            ["DuckStation"],
        )

    def test_known_launcher_names_and_console_filter(self) -> None:
        """LIB-41: launcher stems match known emulator names and selected consoles."""
        folder = self.launchers()
        retroarch = executable(folder / "retroarch.sh")
        dolphin = executable(folder / "dolphin-emu.sh")
        duckstation = executable(folder / "duckstation.sh")
        pcsx2 = executable(folder / "pcsx2-qt.sh")
        executable(folder / "unknown-emulator.sh")
        self.assertEqual(
            [c.executable for c in self.discover(3).candidates],
            [retroarch],
        )
        self.assertEqual(
            [
                c.executable for c in self.discover(19).candidates
                if c.name == "Dolphin"
            ],
            [dolphin],
        )
        duckstation_candidates = [
            c.executable for c in self.discover(12).candidates
            if c.name == "DuckStation"
        ]
        self.assertEqual(duckstation_candidates, [duckstation])
        pcsx2_candidates = [
            c.executable for c in self.discover(21).candidates
            if c.name == "PCSX2"
        ]
        self.assertEqual(pcsx2_candidates, [pcsx2])

    def test_credentials_in_settings_are_never_logged_or_reported(self) -> None:
        """LIB-41: settings.sh is parsed as text and its contents are never logged."""
        secret = "fake-emudeck-secret-token"
        executable(self.launchers() / "retroarch.sh")
        self.settings(
            ".config/EmuDeck/settings.sh",
            'emulationPath="$HOME/Emulation"\n'
            "cloud_sync_status=true\n"
            f'RA_API_KEY="{secret}"\n'
            f"otherCredential='{secret}-two'\n",
        )
        records: list[str] = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        root_logger = logging.getLogger()
        old_level = root_logger.level
        root_logger.addHandler(handler)
        root_logger.setLevel(logging.DEBUG)
        try:
            result = self.discover(3)
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(old_level)
        self.assertTrue(result.candidates)
        output = "\n".join((*records, *result.warnings, repr(result)))
        self.assertNotIn(secret, output)

    def test_launcher_arguments_for_retroarch_dolphin_and_duckstation(self) -> None:
        """LIB-41, LIB-44, LIB-45, LIB-46: EmuDeck launchers forward emulator arguments."""
        rom = self.root / "My Games" / "Game.bin"
        retroarch_launcher = self.root / "launchers" / "retroarch.sh"
        core = self.root / "cores" / "snes9x_libretro.so"
        retroarch = EmulatorConfig(
            3, retroarch_launcher, arguments='--ignored "{rom_path}"', core=core,
        )
        self.assertEqual(
            launch_arguments(retroarch, rom),
            (
                str(retroarch_launcher), "-L", str(core), str(rom),
            ),
        )
        self.assertIsNone(retroarch.flatpak_id)

        dolphin_launcher = self.root / "launchers" / "dolphin-emu.sh"
        dolphin = EmulatorConfig(19, dolphin_launcher)
        self.assertEqual(
            launch_arguments(dolphin, rom),
            (str(dolphin_launcher), str(rom)),
        )

        duckstation_launcher = self.root / "launchers" / "duckstation.sh"
        duckstation = EmulatorConfig(
            12, duckstation_launcher,
            arguments='--fullscreen "{rom_path}"',
        )
        self.assertEqual(
            launch_arguments(duckstation, rom),
            (
                str(duckstation_launcher), "--fullscreen", str(rom),
            ),
        )


class EmuDeckCoreDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def folders(self, base: Path) -> tuple[Path, Path]:
        cores = base / "cores"
        info = base / "info"
        cores.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
        return cores, info

    def add_core(
        self, cores: Path, info: Path, stem: str, corename: str, database: str,
    ) -> Path:
        core = cores / f"{stem}.so"
        core.write_bytes(b"core")
        (info / f"{stem}.info").write_text(
            f'corename = "{corename}"\ndatabase = "{database}"\n',
            encoding="utf-8",
        )
        return core

    def test_launcher_uses_flatpak_folders_and_configuration(self) -> None:
        """LIB-44 errata: EmuDeck's retroarch.sh uses Flatpak core folders and config."""
        flatpak_base = (
            self.home / ".var" / "app" / "org.libretro.RetroArch"
            / "config" / "retroarch"
        )
        native_base = self.home / ".config" / "retroarch"
        native_cores, native_info = self.folders(native_base)
        flatpak_cores, flatpak_info = self.folders(flatpak_base)
        self.add_core(
            native_cores, native_info, "wrong_libretro", "Wrong",
            "Nintendo - Super Nintendo Entertainment System",
        )
        expected = self.add_core(
            flatpak_cores, flatpak_info, "snes9x_libretro", "Snes9x",
            "Nintendo - Super Nintendo Entertainment System",
        )
        launcher = self.root / "Emulation" / "tools" / "launchers" / "retroarch.sh"
        result = discover_cores(
            3, launcher, Cancellation(),
            home=self.home, platform="linux", environment={},
        )
        self.assertTrue(result.is_retroarch)
        self.assertEqual([core.path for core in result.cores], [expected])
        self.assertEqual(result.default, expected)
        self.assertEqual(result.cores_directory, flatpak_cores)
        self.assertEqual(result.info_directory, flatpak_info)

        custom_cores = self.home / "custom cores"
        custom_info = self.home / "custom info"
        custom_cores.mkdir()
        custom_info.mkdir()
        custom = self.add_core(
            custom_cores, custom_info, "custom_libretro", "Custom",
            "Nintendo - Super Nintendo Entertainment System",
        )
        (flatpak_base / "retroarch.cfg").write_text(
            f'libretro_directory = "{custom_cores}"\n'
            f'libretro_info_path = "{custom_info}"\n',
            encoding="utf-8",
        )
        configured = discover_cores(
            3, launcher, Cancellation(),
            home=self.home, platform="linux", environment={},
        )
        self.assertEqual([core.path for core in configured.cores], [custom])

    def test_launcher_is_recognized_as_retroarch(self) -> None:
        """LIB-44 errata: cores.py recognizes the launcher filename as RetroArch."""
        self.assertTrue(cores_module.is_retroarch_executable(
            self.root / "retroarch.sh", platform="linux",
        ))
        self.assertFalse(cores_module.is_retroarch_executable(
            self.root / "duckstation.sh", platform="linux",
        ))


if __name__ == "__main__":
    unittest.main()
