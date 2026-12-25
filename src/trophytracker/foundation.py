"""Composition of the persistent foundation and application job coordinator."""
from dataclasses import dataclass
from pathlib import Path

from .accounts import Accounts, KeyringVault, Vault
from .catalog import Catalog
from .database import Database
from .emulators import Emulators
from .import_store import ImportStore
from .jobs import Jobs
from .lists import Lists
from .maintenance import DatabaseMaintenance
from .paths import AppPaths
from .preferences import Preferences
from .progress import Progress
from .roms import Roms
from .sessions import Sessions


@dataclass(frozen=True, slots=True)
class Foundation:
    paths: AppPaths
    database: Database
    accounts: Accounts
    preferences: Preferences
    lists: Lists
    catalog: Catalog
    progress: Progress
    roms: Roms
    emulators: Emulators
    maintenance: DatabaseMaintenance
    jobs: Jobs
    import_store: ImportStore
    sessions: Sessions


def open_foundation(paths: AppPaths, *, vault: Vault | None = None,
                    preserve_backup: Path | None = None) -> Foundation:
    database = Database(paths.database)
    database.initialize(preserve_backup=preserve_backup)
    accounts = Accounts(database, KeyringVault() if vault is None else vault, paths)
    accounts.reconcile()
    return Foundation(paths, database, accounts, Preferences(database), Lists(database),
                      Catalog(database), Progress(database), Roms(database, paths),
                      Emulators(database), DatabaseMaintenance(database), Jobs(), ImportStore(database),
                      Sessions(database))
