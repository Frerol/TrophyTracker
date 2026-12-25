"""Read and save shared emulator and account-specific folder configuration."""
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .domain import Console, EmulatorConfig, RomFolder
from .errors import NotFoundError, ValidationError
from .foundation import Foundation
from .jobs import Cancellation


@dataclass(frozen=True, slots=True)
class SystemConfiguration:
    console: Console
    emulator: EmulatorConfig | None
    folders: tuple[RomFolder, ...]
    has_game_list: bool = False


@dataclass(frozen=True, slots=True)
class SystemsSnapshot:
    consoles: tuple[Console, ...]
    systems: dict[int, SystemConfiguration]
    unassigned: tuple[RomFolder, ...]
    counts: dict[Path, int]


def read_systems(foundation: Foundation, account_id: int | None, token: Cancellation, *,
                 count_roms: bool = False) -> SystemsSnapshot:
    token.check()
    with foundation.database.transaction():
        consoles = foundation.catalog.configurable_consoles()
        emulators = {item.console_id: item for item in foundation.emulators.all()}
        folders = foundation.roms.folders(account_id) if account_id is not None else ()
        coverage = foundation.catalog.list_coverage()
        copies = (foundation.roms.copies(account_id)
                  if count_roms and folders and account_id is not None else ())

    roots = {folder.path for folder in folders}
    counts = Counter({root: 0 for root in roots}) if count_roms else Counter()
    grouped: dict[int | None, list[RomFolder]] = {}
    for folder in folders:
        grouped.setdefault(folder.console_id, []).append(folder)
    for copy in copies:
        token.check()
        counts.update(parent for parent in copy.path.parents if parent in roots)

    systems = {item.id: SystemConfiguration(item, emulators.get(item.id),
                                            tuple(grouped.get(item.id, ())), item.id in coverage)
               for item in consoles if item.id in emulators or item.id in grouped}
    return SystemsSnapshot(consoles, systems, tuple(grouped.get(None, ())), dict(counts))


def save_system(foundation: Foundation, account_id: int | None, console_id: int,
                emulator: EmulatorConfig | None, original: SystemConfiguration | None,
                paths: tuple[Path, ...], token: Cancellation) -> tuple[RomFolder, ...]:
    """Apply emulator and folder edits together and return the newly assigned folders."""
    if console_id < 1 or (emulator is not None and emulator.console_id != console_id):
        raise ValidationError("Choose a console.")
    if emulator is None and not paths:
        raise ValidationError("Choose an emulator or add at least one ROM folder.")
    if paths and account_id is None:
        raise ValidationError("Choose a displayed account before adding ROM folders.")

    added = []
    with foundation.database.transaction(write=True) as db:
        token.check()
        if account_id is not None and not db.execute(
                "SELECT 1 FROM account WHERE id=?", (account_id,)).fetchone():
            raise NotFoundError("The displayed account no longer exists.")

        previous = original.emulator if original else None
        previous_folders = original.folders if original else ()
        current_folders = (tuple(folder for folder in foundation.roms.folders(account_id)
                                 if folder.console_id == console_id)
                           if account_id is not None else ())
        if foundation.emulators.get(console_id) != previous or current_folders != previous_folders:
            raise ValidationError("This system changed while the editor was open. Reopen it to edit again.")

        if emulator != previous:
            if emulator is None:
                foundation.emulators.remove(console_id)
            else:
                foundation.emulators.save(emulator)

        if account_id is not None:
            before = {folder.path: folder for folder in previous_folders}
            after = set(paths)
            for folder in before.values():
                if folder.path not in after:
                    foundation.roms.remove_folder(account_id, folder.id, console_id=console_id)
            for path in dict.fromkeys(paths):
                if path not in before:
                    added.append(foundation.roms.save_folder(
                        account_id, path, console_id, allow_reassignment=False))
        token.check()
    return tuple(added)
