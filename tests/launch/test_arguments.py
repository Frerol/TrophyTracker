from pathlib import Path
import unittest

from trophytracker.domain import EmulatorConfig
from trophytracker.errors import LaunchError
from trophytracker.launch import launch_arguments


class ArgumentTests(unittest.TestCase):
    def test_default_arguments_supply_rom_as_single_argument(self) -> None:
        """LIB-45: no template passes the ROM path as one positional argument."""
        config = EmulatorConfig(5, Path("/opt/emu"))
        rom = Path("/games/My ROMs/Summit.gba")
        self.assertEqual(
            launch_arguments(config, rom),
            (str(Path("/opt/emu")), str(Path("/games/My ROMs/Summit.gba"))),
        )

    def test_template_acceptance_example(self) -> None:
        """LIB-45: quoted template groups text and preserves spaces in the ROM path."""
        config = EmulatorConfig(
            5, Path("/opt/emu"),
            arguments='--open "{rom_path}" --profile "Portable Mode"',
        )
        rom = Path(r"D:\My ROMs\Summit.gba")
        self.assertEqual(
            launch_arguments(config, rom),
            (
                str(Path("/opt/emu")), "--open", str(rom),
                "--profile", "Portable Mode",
            ),
        )

    def test_template_rules(self) -> None:
        """LIB-45: single quotes, literal backslashes and hashes, empty arguments and appending."""
        config = EmulatorConfig(
            1, Path("/opt/emu"),
            arguments="--one 'two words' --path=C:\\emu\\#1 {rom_path} {rom_path} ''",
        )
        argv = launch_arguments(config, Path("/roms/a.gba"))
        self.assertEqual(
            argv,
            (
                str(Path("/opt/emu")), "--one", "two words", "--path=C:\\emu\\#1",
                str(Path("/roms/a.gba")), str(Path("/roms/a.gba")), "",
            ),
        )
        without_placeholder = EmulatorConfig(1, Path("/opt/emu"), arguments="--fullscreen")
        self.assertEqual(
            launch_arguments(without_placeholder, Path("/roms/a.gba")),
            (str(Path("/opt/emu")), "--fullscreen", str(Path("/roms/a.gba"))),
        )

    def test_malformed_quoting_and_missing_executable_fail(self) -> None:
        """LIB-45: malformed quoting and an absent executable are launch failures."""
        with self.assertRaises(LaunchError):
            launch_arguments(EmulatorConfig(1, Path("/opt/emu"), arguments='--open "x'), Path("/a"))
        with self.assertRaises(LaunchError):
            launch_arguments(EmulatorConfig(1, Path("")), Path("/a"))
        with self.assertRaises(LaunchError):
            launch_arguments(EmulatorConfig(1, Path(".")), Path("/a"))

    def test_core_precedes_custom_template(self) -> None:
        """LIB-46: a configured core uses -L, core and ROM and ignores the template."""
        config = EmulatorConfig(
            5, Path("/opt/retroarch"), arguments='--old "{rom_path}"',
            core=Path("/cores/mgba_libretro.so"),
        )
        self.assertEqual(
            launch_arguments(config, Path("/roms/game.gba")),
            (
                str(Path("/opt/retroarch")), "-L", str(Path("/cores/mgba_libretro.so")),
                str(Path("/roms/game.gba")),
            ),
        )

    def test_flatpak_acceptance_example(self) -> None:
        """LIB-46: Flatpak receives run, installation selector, application ID and core arguments."""
        config = EmulatorConfig(
            5, Path("/usr/bin/flatpak"), arguments='--old "{rom_path}"',
            core=Path("/home/user/cores/mgba_libretro.so"),
            flatpak_id="org.libretro.RetroArch", installation="user",
        )
        self.assertEqual(
            launch_arguments(config, Path("/roms/game.gba")),
            (
                str(Path("/usr/bin/flatpak")), "run", "--user", "org.libretro.RetroArch",
                "-L", str(Path("/home/user/cores/mgba_libretro.so")), str(Path("/roms/game.gba")),
            ),
        )

    def test_flatpak_installation_selectors(self) -> None:
        """LIB-46: system, custom and absent installation selectors are formed correctly."""
        base = dict(
            console_id=5, executable=Path("flatpak"), flatpak_id="org.libretro.RetroArch",
        )
        system = EmulatorConfig(**base, installation="system")
        self.assertEqual(
            launch_arguments(system, Path("/g.gba"))[1:4],
            ("run", "--system", "org.libretro.RetroArch"),
        )
        custom = EmulatorConfig(**base, installation="archive")
        self.assertEqual(
            launch_arguments(custom, Path("/g.gba"))[1:4],
            ("run", "--installation=archive", "org.libretro.RetroArch"),
        )
        automatic = EmulatorConfig(**base)
        self.assertEqual(
            launch_arguments(automatic, Path("/g.gba")),
            ("flatpak", "run", "org.libretro.RetroArch", str(Path("/g.gba"))),
        )
        template = EmulatorConfig(
            **base, installation="user", arguments='--fullscreen "{rom_path}"',
        )
        self.assertEqual(
            launch_arguments(template, Path("/roms/g.gba")),
            (
                "flatpak", "run", "--user", "org.libretro.RetroArch",
                "--fullscreen", str(Path("/roms/g.gba")),
            ),
        )

    def test_invalid_flatpak_application_ids_fail(self) -> None:
        """LIB-46: Flatpak IDs need three nonempty ASCII alphanumeric, underscore or hyphen components."""
        for app_id in (
            "org.retroarch", "org..RetroArch", "org.retro.Arch.", ".org.retro.Arch",
            "org.retro.Arch Name", "org.retro.Arch$",
        ):
            config = EmulatorConfig(5, Path("flatpak"), flatpak_id=app_id)
            with self.subTest(app_id=app_id):
                with self.assertRaises(LaunchError):
                    launch_arguments(config, Path("/g.gba"))

    def test_valid_flatpak_application_id_characters(self) -> None:
        """LIB-46: underscores, hyphens and multiple components are accepted."""
        config = EmulatorConfig(
            5, Path("flatpak"), flatpak_id="io.mgba.mGBA-qt_2",
        )
        self.assertEqual(
            launch_arguments(config, Path("/g.gba")),
            ("flatpak", "run", "io.mgba.mGBA-qt_2", str(Path("/g.gba"))),
        )


if __name__ == "__main__":
    unittest.main()
