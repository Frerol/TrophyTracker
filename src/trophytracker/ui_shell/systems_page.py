"""Settings overview for configured emulators and ROM folders."""
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QMenu, QMessageBox, QVBoxLayout, QWidget

from ..domain import EmulatorConfig, RomFolder
from ..errors import BusyError, Cancelled, TrackerError
from ..jobs import Cancellation, JobHandle, JobSnapshot, JobState
from ..sync import SyncSummary
from ..launch.cores import core_display_name
from ..launch.discovery import emulator_display_name
from ..systems import read_systems, SystemConfiguration, SystemsSnapshot
from .components import Button, Panel, label
from .path_text import display_path, path_label
from .ports import Display, Services, ShellPort
from .system_editor import SystemEditor
from .theme import CARD_GAP


class SystemsPage(QWidget):
    saved = Signal()

    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._display = shell.display()
        self._revision = 0
        self._read_token: Cancellation | None = None
        self._editor: SystemEditor | None = None
        self._highlighted: int | None = None
        self._scan_folders: tuple[int, ...] = ()
        self._fetch: JobHandle[SyncSummary] | None = None
        self._fetch_display: Display | None = None
        self._pending_lists: dict[int, None] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(CARD_GAP)
        heading = QHBoxLayout()
        heading.addWidget(label("Systems", "heading"), 1)
        self.add = Button("+ Add system", variant="primary")
        self.add.setAccessibleName("Add system")
        self.add.clicked.connect(lambda: self.open_editor())
        heading.addWidget(self.add)
        layout.addLayout(heading)
        self._feedback = QWidget()
        feedback = QHBoxLayout(self._feedback)
        feedback.setContentsMargins(0, 0, 0, 0)
        self.status = label("")
        self.status.setWordWrap(True)
        feedback.addWidget(self.status, 1)
        self.scan = Button("Scan new folders", compact=True)
        self.scan.clicked.connect(self._start_scan)
        feedback.addWidget(self.scan)
        self._feedback.hide()
        layout.addWidget(self._feedback)
        catalog_feedback = QHBoxLayout()
        self.catalog_status = label("")
        self.catalog_status.setWordWrap(True)
        catalog_feedback.addWidget(self.catalog_status, 1)
        self.cancel_fetch = Button("Cancel fetch", compact=True)
        self.cancel_fetch.clicked.connect(self._cancel_catalog)
        self.cancel_fetch.hide()
        catalog_feedback.addWidget(self.cancel_fetch)
        layout.addLayout(catalog_feedback)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(12)
        layout.addLayout(self._rows)
        layout.addStretch()

    def set_display(self, display: Display) -> None:
        if display.matches(self._display):
            return
        self._display = display
        self._highlighted = None
        self._scan_folders = ()
        self._pending_lists.clear()
        self._feedback.hide()
        self.catalog_status.clear()
        self.cancel_fetch.hide()
        self._clear_rows()
        if self._editor is not None:
            self._editor.reject()

    def refresh(self) -> None:
        self._revision += 1
        revision = self._revision
        if self._read_token is not None:
            self._read_token.cancel()
        display = self._display
        account_id = display.account.id if display.account else None
        services = self._services
        read_home = getattr(services.launch, "home_directory", None)
        discover_cores = getattr(services.launch, "discover_cores", None)

        def work(token: Cancellation) -> tuple[SystemsSnapshot, Path | None, dict[int, str]]:
            snapshot = read_systems(services.foundation, account_id, token, count_roms=True)
            home = read_home() if read_home else None
            cores = {}
            for console_id, system in snapshot.systems.items():
                token.check()
                config = system.emulator
                if config is None or config.core is None:
                    continue
                name = core_display_name(config.core)
                if discover_cores is not None:
                    result = discover_cores(console_id, config.executable, token,
                                            flatpak_id=config.flatpak_id)
                    name = next((core.name for core in result.cores if core.path == config.core), name)
                cores[console_id] = name
            return snapshot, home, cores

        def complete(result: tuple[SystemsSnapshot, Path | None, dict[int, str]]) -> None:
            if revision == self._revision and display.matches(self._shell.display()):
                self._render(*result)

        def failure(error: TrackerError) -> None:
            if (revision == self._revision and display.matches(self._shell.display())
                    and not isinstance(error, Cancelled)):
                self._show_status(f"Could not load systems. {error}")

        self._read_token = self._shell.submit(work, complete, failure, display=display)

    def _clear_rows(self) -> None:
        while self._rows.count():
            widget = self._rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

    def _render(self, snapshot: SystemsSnapshot, home: Path | None, cores: dict[int, str]) -> None:
        self._clear_rows()
        if not snapshot.systems:
            empty = Panel()
            layout = QVBoxLayout(empty)
            layout.setContentsMargins(16, 14, 16, 14)
            layout.addWidget(label("No systems configured", "heading"))
            hint = label("Choose Add system to set up an emulator or a ROM folder.")
            hint.setWordWrap(True)
            layout.addWidget(hint)
            self._rows.addWidget(empty)

        for console_id in sorted(snapshot.systems, key=lambda item: item != self._highlighted):
            system = snapshot.systems[console_id]
            self._rows.addWidget(self._card(system, home, cores.get(console_id), snapshot.counts))

        if snapshot.unassigned:
            panel = Panel()
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(16, 12, 16, 12)
            heading = QHBoxLayout()
            heading.addWidget(label("Folders for any console", "heading"), 1)
            manage = Button("Manage folders", compact=True)
            manage.clicked.connect(self._shell.manage_rom_folders)
            heading.addWidget(manage)
            layout.addLayout(heading)
            for folder in snapshot.unassigned:
                layout.addWidget(self._folder_line(folder, home, snapshot.counts))
            self._rows.addWidget(panel)

    def _card(self, system: SystemConfiguration, home: Path | None, core: str | None,
              counts: dict[Path, int]) -> Panel:
        console = system.console
        card = Panel()
        card.setAccessibleName(console.name)
        if self._highlighted == console.id:
            card.setProperty("highlighted", True)
            card.setAccessibleDescription("Last saved system")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(4)
        heading = QHBoxLayout()
        name = label(console.name, "heading")
        name.setWordWrap(True)
        heading.addWidget(name, 1)
        edit = Button("Edit", compact=True)
        edit.setAccessibleName(f"Edit {console.name}")
        edit.clicked.connect(lambda: self.open_editor(console.id))
        heading.addWidget(edit)
        more = Button("…", compact=True)
        more.setAccessibleName(f"More actions for {console.name}")
        more.setToolTip("More actions")
        more.setProperty("overflow", True)
        heading.addWidget(more)
        menu = QMenu(more)
        menu.setAccessibleName(f"Removal actions for {console.name}")
        if system.has_game_list and self._display.account is not None:
            menu.addAction("Refresh Game List", lambda: self._fetch_catalog(console.id, if_stale=False))
        if system.emulator:
            menu.addAction("Remove emulator", lambda: self._remove(system))
        for folder in system.folders:
            action = menu.addAction(f"Remove {display_path(folder.path, home)}")
            action.setToolTip(str(folder.path))
            action.triggered.connect(lambda _, item=folder: self._remove(system, item))
        menu.setToolTipsVisible(True)
        more.setMenu(menu)
        layout.addLayout(heading)

        if system.emulator:
            layout.addWidget(self._emulator_line(system.emulator, core))
        else:
            layout.addLayout(self._missing("No emulator yet", "Choose emulator", system))

        if system.folders:
            for folder in system.folders:
                layout.addWidget(self._folder_line(folder, home, counts))
        elif self._display.account:
            layout.addLayout(self._missing("No ROM folder yet", "Choose folder", system,
                                           choose_folder=True))
        else:
            layout.addWidget(label("Choose a displayed account to configure ROM folders."))
        if not system.has_game_list:
            row = QHBoxLayout()
            row.addWidget(label("Game list not fetched"), 1)
            fetch = Button("Fetch Game List", compact=True)
            fetch.setEnabled(self._display.account is not None)
            fetch.clicked.connect(lambda: self._fetch_catalog(console.id, if_stale=False))
            row.addWidget(fetch)
            layout.addLayout(row)
        return card

    @staticmethod
    def _emulator_line(config: EmulatorConfig, core: str | None) -> QWidget:
        description = emulator_display_name(config.executable, config.flatpak_id)
        if core:
            description += f" · {core}"
        if config.flatpak_id:
            description += " · Flatpak"
        paths = [str(config.executable)]
        if config.core:
            paths.append(str(config.core))
        if config.flatpak_id:
            paths.append(f"{config.flatpak_id} ({config.installation or 'automatic installation'})")
        line = label(description)
        line.setWordWrap(True)
        line.setToolTip("\n".join(paths))
        line.setAccessibleDescription("\n".join(paths))
        return line

    @staticmethod
    def _folder_line(folder: RomFolder, home: Path | None, counts: dict[Path, int]) -> QWidget:
        count = counts.get(folder.path)
        suffix = f" · {count} ROM{'s' if count != 1 else ''}" if count is not None else ""
        return path_label(folder.path, home, suffix)

    def _missing(self, message: str, action: str, system: SystemConfiguration, *,
                 choose_folder: bool = False) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(label(message), 1)
        button = Button(action, compact=True)
        button.setAccessibleName(f"{action} for {system.console.name}")
        button.clicked.connect(lambda: self.open_editor(system.console.id, choose_folder=choose_folder))
        row.addWidget(button)
        return row

    def open_editor(self, console_id: int | None = None, *, choose_folder: bool = False) -> None:
        if self._editor is not None:
            self._editor.raise_()
            return
        editor = SystemEditor(self._services, self._shell, self, self._saved,
                              console_id=console_id, choose_folder=choose_folder)
        self._editor = editor

        def finished(_result: int) -> None:
            self._editor = None
            editor.deleteLater()

        editor.finished.connect(finished)
        editor.open()

    def _show_status(self, text: str) -> None:
        self.status.setText(text)
        self.scan.setVisible(bool(self._scan_folders))
        self._feedback.show()

    def _saved(self, console_id: int, name: str, folder_ids: tuple[int, ...]) -> None:
        self._highlighted = console_id
        self._scan_folders = folder_ids
        count = len(folder_ids)
        outcome = f"Saved {name}."
        if count:
            outcome += f" {count} new ROM folder{'s' if count != 1 else ''} ready to scan."
        self._show_status(outcome)
        self.saved.emit()
        self._shell.notify_changes(frozenset({"roms", "emulators"}))
        if self._display.account is not None:
            self._fetch_catalog(console_id, if_stale=True)

    def _fetch_catalog(self, console_id: int, *, if_stale: bool) -> None:
        self._start_catalog_fetch((console_id,), if_stale=if_stale)

    def _start_catalog_fetch(self, console_ids: tuple[int, ...], *, if_stale: bool) -> None:
        display = self._display
        if display.account is None:
            return
        sync = self._services.sync

        def complete(result: SyncSummary) -> None:
            self.catalog_status.setText("Game list and ROM hashes fetched." if result.consoles else "")
            if result.consoles:
                self._shell.notify_changes(frozenset({"catalog", "roms"}))

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                self.catalog_status.setText(str(error))
                self._shell.notify_changes(frozenset({"catalog", "roms"}))

        try:
            self._fetch = self._shell.coordinate(
                "Fetch System Game Lists", lambda ctx: sync.fetch_catalog(ctx, console_ids, if_stale=if_stale),
                complete, failed, display=display)
        except BusyError as error:
            if if_stale:
                self._pending_lists.update(dict.fromkeys(console_ids))
                self.catalog_status.setText(f"The game list will be checked after {error.running} finishes.")
            else:
                self.catalog_status.setText(str(error))
        except TrackerError as error:
            if not isinstance(error, Cancelled):
                self.catalog_status.setText(str(error))
        else:
            self._fetch_display = display
            self.catalog_status.setText("Checking the system game list…")
            self.cancel_fetch.show()

    def _cancel_catalog(self) -> None:
        if self._fetch is not None:
            self._fetch.cancel()

    def _fetch_pending(self) -> None:
        if self._pending_lists and self._services.foundation.jobs.active() is None:
            console_ids = tuple(self._pending_lists)
            self._pending_lists.clear()
            self._start_catalog_fetch(console_ids, if_stale=True)

    def job_changed(self, snapshot: JobSnapshot) -> None:
        if snapshot.state is not JobState.RUNNING and self._pending_lists:
            QTimer.singleShot(0, self, self._fetch_pending)
        if self._fetch is None or self._fetch.id != snapshot.id:
            return
        visible = self._fetch_display is not None and self._fetch_display.matches(self._display)
        if snapshot.state is JobState.RUNNING:
            if visible and snapshot.progress:
                self.catalog_status.setText(snapshot.progress.detail or snapshot.progress.phase)
            return
        self._fetch = None
        self._fetch_display = None
        self.cancel_fetch.hide()
        if visible and snapshot.state is JobState.CANCELLED:
            self.catalog_status.setText("Game list fetch cancelled. Saved results are available.")
            self._shell.notify_changes(frozenset({"catalog", "roms"}))

    def _start_scan(self) -> None:
        if self._scan_folders:
            self._shell.scan_rom_folders(self._scan_folders, self._display)

    def _remove(self, system: SystemConfiguration, folder: RomFolder | None = None) -> None:
        display = self._display
        target = "ROM folder" if folder else "emulator configuration"
        confirmed = QMessageBox.question(
            self, f"Remove {target}",
            f"Remove this {target} for {system.console.name}? ROM files will remain in place.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if confirmed != QMessageBox.StandardButton.Yes or not display.matches(self._shell.display()):
            return
        foundation = self._services.foundation

        def work(token: Cancellation) -> None:
            token.check()
            if folder is None:
                foundation.emulators.remove(system.console.id)
            elif display.account is not None:
                foundation.roms.remove_folder(display.account.id, folder.id,
                                              console_id=system.console.id)

        def complete(_: None) -> None:
            if not display.matches(self._shell.display()):
                return
            if folder is not None:
                self._scan_folders = tuple(item for item in self._scan_folders if item != folder.id)
            self._show_status(f"Removed {target} for {system.console.name}.")
            self._shell.notify_changes(frozenset({"roms" if folder else "emulators"}))

        def failed(error: TrackerError) -> None:
            if display.matches(self._shell.display()) and not isinstance(error, Cancelled):
                self._show_status(str(error))

        self._shell.submit(work, complete, failed, display=display)
