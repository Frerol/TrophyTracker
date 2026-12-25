"""System persistence and readable console names."""
from unittest.mock import patch

from trophytracker.domain import Console, EmulatorConfig, Fingerprint, RomCopy
from trophytracker.errors import Cancelled, ValidationError
from trophytracker.jobs import Cancellation
from trophytracker.launch import Launch
from trophytracker.launch.discovery import emudeck_rom_folder
from trophytracker.systems import read_systems, save_system

from .support import FoundationTest, NOW


class SystemsStorageTests(FoundationTest):
    def test_offline_names_are_seeded_and_old_placeholders_resolve(self) -> None:
        """PLAN-SYS-5: every writer shares naming rules and real names take precedence."""
        account = self.add_account()
        root = self.paths.root
        self.app.emulators.save(EmulatorConfig(3, root / "retroarch"))
        self.app.roms.save_folder(account, root / "gb", 4)
        self.app.roms.save_scan(account, root / "a.gba", 5, None, Fingerprint(1, 2), NOW, None)
        self.app.import_store.rom(RomCopy(1, account, root / "b.gbc", 6),
                                  present=frozenset())
        self.app.import_store.folder(account, root / "nes", 7)
        with self.app.database.transaction(write=True) as db:
            self.assertEqual(dict(db.execute("SELECT id,name FROM console")), {
                3: "Super Nintendo", 4: "Game Boy", 5: "Game Boy Advance",
                6: "Game Boy Color", 7: "NES / Famicom",
            })
            db.execute("UPDATE console SET name='Console 3' WHERE id=3")
        catalog = self.app.catalog
        launch = Launch(self.app)
        self.assertEqual(catalog.console_name(3), "Super Nintendo")
        self.assertEqual(catalog.console_name(16), "GameCube")
        self.assertEqual(catalog.console_name(900), "Console 900")
        self.assertEqual(next(item.name for item in catalog.consoles() if item.id == 3),
                         "Super Nintendo")
        catalog.save_consoles((Console(3, "SNES/Super Famicom"),))
        catalog.save_consoles((Console(3, "Console 3"),))
        self.assertEqual(catalog.console_name(3), "SNES/Super Famicom")
        self.assertEqual(next(item.name for item in launch.configurable_consoles()
                              if item.id == 3), "SNES/Super Famicom")

    def test_conflict_rolls_back_emulator_and_all_folder_changes(self) -> None:
        """PLAN-SYS-3: a conflicting root rolls back a replacement and earlier folder edits."""
        account = self.add_account()
        root = self.paths.root
        previous_emulator = EmulatorConfig(3, root / "old-emulator")
        self.app.emulators.save(previous_emulator)
        previous_folder = self.app.roms.save_folder(account, root / "old-folder", 3)
        conflict = self.app.roms.save_folder(account, root / "occupied", 16)
        token = Cancellation()
        original = read_systems(self.app, account, token).systems[3]
        with self.assertRaisesRegex(ValidationError, "already configured for GameCube"):
            save_system(self.app, account, 3, EmulatorConfig(3, root / "new-emulator"),
                        original, (root / "new-folder", conflict.path), token)
        self.assertEqual(self.app.emulators.get(3), previous_emulator)
        self.assertEqual(set(self.app.roms.folders(account)), {previous_folder, conflict})

    def test_cancellation_rolls_back_and_concurrent_change_is_reported(self) -> None:
        """PLAN-SYS-3: cancellation and an out-of-date editor preserve consistent data."""
        account = self.add_account()
        root = self.paths.root
        token = Cancellation()
        save_folder = self.app.roms.save_folder

        def cancel_after_insert(*args, **kwargs):
            folder = save_folder(*args, **kwargs)
            token.cancel()
            return folder

        with (patch.object(self.app.roms, "save_folder", side_effect=cancel_after_insert),
              self.assertRaises(Cancelled)):
            save_system(self.app, account, 3, EmulatorConfig(3, root / "new-emulator"),
                        None, (root / "new-folder",), token)
        self.assertIsNone(self.app.emulators.get(3))
        self.assertEqual(self.app.roms.folders(account), ())

        other = self.app.roms.save_folder(account, root / "other-editor", 3)
        with self.assertRaisesRegex(ValidationError, "changed while"):
            save_system(self.app, account, 3, EmulatorConfig(3, root / "new-emulator"),
                        None, (), Cancellation())
        self.assertEqual(self.app.roms.folders(account), (other,))

    def test_emudeck_suggests_only_existing_mapped_folders(self) -> None:
        """PLAN-SYS-3: use EmuDeck's configured root and skip unknown consoles or absent folders."""
        home = self.paths.root / "fake-home"
        config = home / ".config" / "EmuDeck"
        config.mkdir(parents=True)
        (config / "settings.sh").write_text('emulationPath="$HOME/Custom Storage"\n',
                                            encoding="utf-8")
        base = home / "Custom Storage"
        emulator = base / "tools" / "launchers" / "retroarch.sh"
        emulator.parent.mkdir(parents=True)
        emulator.touch()
        folder = base / "roms" / "snes"
        options = {"home": home, "platform": "linux"}
        self.assertIsNone(emudeck_rom_folder(3, emulator, **options))
        folder.mkdir(parents=True)
        self.assertEqual(emudeck_rom_folder(3, emulator, **options), folder)
        self.assertIsNone(emudeck_rom_folder(900, emulator, **options))
        self.assertIsNone(emudeck_rom_folder(3, base / "elsewhere" / "retroarch.sh", **options))
