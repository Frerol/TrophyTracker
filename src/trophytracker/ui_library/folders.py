"""Shared ROM folder editor dialog and account-captured scan entry points."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QListWidget, QListWidgetItem,
    QMessageBox, QVBoxLayout, QWidget,
)

from ..console_names import console_name
from ..domain import RomFolder
from ..errors import BusyError, Cancelled, TrackerError
from ..jobs import Cancellation
from ..ui_shell.components import Button, EditorDialog, FlowLayout, label, wrapped
from ..ui_shell.folder_editor import FolderEditor
from ..ui_shell.path_text import display_path
from ..ui_shell.ports import Display, Services, ShellPort

if TYPE_CHECKING:
    from ..library import ScanResult

ScanDelegate = Callable[[int | None, Path | None, int | None, Display], None]


class FoldersDialog(EditorDialog):
    """Manage one captured account's scan roots and start scans through the shell."""

    scan_folder_requested = Signal(int)
    scan_file_requested = Signal(int, object)

    def __init__(self, services: Services, shell: ShellPort,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._services = services
        self._shell = shell
        self._display = shell.display()
        self._account = self._display.account
        self._folders: dict[int, RomFolder] = {}
        self._home: Path | None = None
        self._console_names: dict[int, str] = {}
        self._delegate: ScanDelegate | None = None
        self._loaded = False
        self._closed = False
        self._folder_editor: FolderEditor | None = None
        self.finished.connect(self._mark_closed)
        self.setWindowTitle("ROM folders")
        self.resize(590, 440)
        self.setAccessibleName("ROM folders")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 22)
        layout.setSpacing(10)
        layout.addWidget(label("ROM folders", "dialogTitle"))
        layout.addWidget(wrapped("Manage the folders used to build your local Library."))
        console_row = QHBoxLayout()
        console_row.addWidget(label("Console"))
        self.console = QComboBox()
        self.console.setAccessibleName("Console")
        self.console.setMaxVisibleItems(10)
        self.console.addItem("Select a console", None)
        console_row.addWidget(self.console, 1)
        self.add_button = Button("Add folder", variant="primary")
        self.add_button.clicked.connect(self._add_folder)
        console_row.addWidget(self.add_button)
        layout.addLayout(console_row)

        self.folder_list = QListWidget()
        self.folder_list.setAccessibleName("ROM folders")
        self.folder_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.folder_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.folder_list.currentItemChanged.connect(lambda *_: self._update_actions())
        layout.addWidget(self.folder_list, 1)

        self.hint = label(
            "No folders configured yet. Select a console, then choose Add folder for its ROMs."
        )
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        actions = FlowLayout()
        self.remove_button = Button("Remove folder", variant="danger")
        self.remove_button.setEnabled(False)
        self.remove_button.clicked.connect(self._remove_selected)
        self.scan_folder_button = Button("Scan this folder")
        self.scan_folder_button.setEnabled(False)
        self.scan_folder_button.clicked.connect(self._scan_selected)
        self.scan_file_button = Button("Scan a ROM file")
        self.scan_file_button.clicked.connect(self._scan_file)
        actions.addWidget(self.remove_button)
        actions.addWidget(self.scan_folder_button)
        actions.addWidget(self.scan_file_button)
        layout.addLayout(actions)

        footer = QHBoxLayout()
        note = label(
            "Scanning indexes existing files in place and does not move or download ROMs. "
            "ROM files are never deleted.",
            "caption",
        )
        note.setWordWrap(True)
        footer.addWidget(note, 1)
        self.close_button = Button("Close")
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)

        self._update_actions()
        self._reload_data()

    def set_scan_delegate(self, delegate: ScanDelegate | None) -> None:
        self._delegate = delegate

    def _mark_closed(self, *_: object) -> None:
        self._closed = True
        if self._folder_editor is not None:
            self._folder_editor.reject()

    def _current(self) -> bool:
        return not self._closed and self._display.matches(self._shell.display())

    def _reload_data(self) -> None:
        account_id = self._account.id if self._account is not None else None
        services = self._services

        def work(token: Cancellation):
            token.check()
            names = {console.id: console.name
                     for console in services.foundation.catalog.configurable_consoles()}
            folders = (services.foundation.roms.folders(account_id)
                       if account_id is not None else ())
            token.check()
            read_home = getattr(services.launch, "home_directory", None)
            return names, folders, read_home() if read_home else None

        def complete(data: tuple[dict[int, str], tuple[RomFolder, ...], Path | None]) -> None:
            if not self._current():
                return
            names, folders, self._home = data
            self._console_names = names
            self._folders = {folder.id: folder for folder in folders}
            self._loaded = True
            self._fill_consoles()
            self._fill_folders()

        def failed(error: TrackerError) -> None:
            if self._current() and not isinstance(error, Cancelled):
                QMessageBox.warning(self, "ROM folders", str(error))

        self._shell.submit(work, complete, failed, display=self._display)

    def _fill_consoles(self) -> None:
        selected = self.console.currentData()
        items = sorted(((name, console_id) for console_id, name in self._console_names.items()),
                       key=lambda item: (item[0].casefold(), item[1]))
        blocker = QSignalBlocker(self.console)
        try:
            self.console.clear()
            self.console.addItem("Select a console", None)
            for name, console_id in items:
                self.console.addItem(name, console_id)
            index = self.console.findData(selected)
            self.console.setCurrentIndex(index if index >= 0 else 0)
            self.console.setMaxVisibleItems(10)
        finally:
            del blocker

    def _fill_folders(self) -> None:
        selected = self.folder_list.currentItem()
        selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.folder_list.clear()
        for folder in sorted(self._folders.values(), key=lambda item: (str(item.path).casefold(), item.id)):
            if folder.console_id is None:
                name = "Any console"
            else:
                name = console_name(folder.console_id, self._console_names.get(folder.console_id))
            item = QListWidgetItem(f"{name}: {display_path(folder.path, self._home)}")
            item.setData(Qt.ItemDataRole.UserRole, folder.id)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{name}: {folder.path}")
            item.setToolTip(str(folder.path))
            self.folder_list.addItem(item)
            if folder.id == selected_id:
                self.folder_list.setCurrentItem(item)
        self.hint.setVisible(not self._folders)
        self._update_actions()

    def _update_actions(self) -> None:
        selected = self.folder_list.currentItem() is not None
        self.remove_button.setEnabled(selected)
        self.scan_folder_button.setEnabled(selected)

    def _warning(self, message: str, title: str = "ROM folders") -> None:
        QMessageBox.warning(self, title, message)

    def _add_folder(self) -> None:
        if not self._current():
            return
        if self._account is None:
            self._warning("Choose an account before adding ROM folders.")
            return
        console_id = self.console.currentData()
        if console_id is None:
            self._warning("Select a console before adding a folder.")
            return
        if self._folder_editor is not None:
            return
        editor = FolderEditor(self, self.console.currentText(), self._home)
        self._folder_editor = editor

        def finished(result: int) -> None:
            self._folder_editor = None
            if result == QDialog.DialogCode.Accepted and editor.selected_path is not None and self._current():
                self._save_folder(console_id, editor.selected_path)
            editor.deleteLater()

        editor.finished.connect(finished)
        editor.open()

    def _save_folder(self, console_id: int, path: Path) -> None:
        if self._account is None:
            return
        account_id = self._account.id
        roms = self._services.foundation.roms
        foundation = self._services.foundation
        self.add_button.setEnabled(False)

        def work(token: Cancellation) -> tuple[RomFolder, bool]:
            with foundation.database.transaction(write=True):
                token.check()
                folder = roms.save_folder(account_id, path, console_id, allow_reassignment=False)
                missing_emulator = foundation.emulators.get(console_id) is None
                token.check()
                return folder, missing_emulator

        def complete(result: tuple[RomFolder, bool]) -> None:
            if not self._current():
                return
            self.add_button.setEnabled(True)
            folder, missing_emulator = result
            self._folders[folder.id] = folder
            self._fill_folders()
            self._shell.notify_changes(frozenset({"roms"}))
            if not missing_emulator or self.console.currentData() != console_id:
                return
            name = console_name(console_id, self._console_names.get(console_id))
            choice = QMessageBox.question(
                self, "Configure emulator",
                f"Folder added for {name}. Configure an emulator for this system now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if choice == QMessageBox.StandardButton.Yes and self._current():
                self.accept()
                self._shell.configure_emulator(console_id)

        def failed(error: TrackerError) -> None:
            if self._current():
                self.add_button.setEnabled(True)
                if not isinstance(error, Cancelled):
                    self._warning(str(error))

        self._shell.submit(work, complete, failed, display=self._display)

    def _refresh_folders(self) -> None:
        if self._account is None:
            return
        account_id = self._account.id
        roms = self._services.foundation.roms

        def work(token: Cancellation):
            token.check()
            return roms.folders(account_id)

        def complete(folders: tuple[RomFolder, ...]) -> None:
            if not self._current():
                return
            self._folders = {folder.id: folder for folder in folders}
            self._fill_folders()

        def failed(error: TrackerError) -> None:
            if self._current() and not isinstance(error, Cancelled):
                self._warning(str(error))

        self._shell.submit(work, complete, failed, display=self._display)

    def _remove_selected(self) -> None:
        item = self.folder_list.currentItem()
        if item is None or not self._current():
            return
        if self._account is None:
            self._warning("Choose an account before removing ROM folders.")
            return
        folder_id = int(item.data(Qt.ItemDataRole.UserRole))
        account_id = self._account.id
        roms = self._services.foundation.roms

        def work(token: Cancellation) -> None:
            token.check()
            roms.remove_folder(account_id, folder_id)

        def complete(_: None) -> None:
            if not self._current():
                return
            self._shell.notify_changes(frozenset({"roms"}))
            self._refresh_folders()

        def failed(error: TrackerError) -> None:
            if self._current() and not isinstance(error, Cancelled):
                self._warning(str(error))

        self._shell.submit(work, complete, failed, display=self._display)

    def _close_for_scan(self) -> None:
        self.accept()

    def _scan_selected(self) -> None:
        item = self.folder_list.currentItem()
        if item is None or not self._current():
            return
        folder_id = int(item.data(Qt.ItemDataRole.UserRole))
        self._close_for_scan()
        if self._delegate is not None:
            self._delegate(folder_id, None, None, self._display)
        else:
            self._fallback_scan(folder_id=folder_id)

    def _scan_file(self) -> None:
        if not self._current():
            return
        if self._account is None:
            self._warning("Choose an account before scanning a ROM file.")
            return
        console_id = self.console.currentData()
        if console_id is None:
            self._warning("Select a console before choosing a ROM file.")
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose ROM file", "", "All files (*)")
        if not filename or not self._current():
            return
        path = Path(filename)
        self._close_for_scan()
        if self._delegate is not None:
            self._delegate(None, path, int(console_id), self._display)
        else:
            self._fallback_scan(path=path, console_id=int(console_id))

    def _fallback_scan(self, *, folder_id: int | None = None, path: Path | None = None,
                       console_id: int | None = None) -> None:
        library = self._services.library
        if path is not None and console_id is not None:
            name = "Scan ROM file"
            work = lambda ctx: library.scan_file(ctx, path, console_id)
        elif folder_id is not None:
            name = "Scan ROM folder"
            work = lambda ctx: library.scan(ctx, folder_id=folder_id)
        else:
            return

        def complete(_: "ScanResult") -> None:
            self._shell.notify_changes(frozenset({"roms", "artwork"}))

        def failed(error: TrackerError) -> None:
            if self._current() and not isinstance(error, Cancelled):
                QMessageBox.warning(self, name, str(error))

        try:
            self._shell.coordinate(name, work, complete, failed, display=self._display)
        except BusyError as error:
            QMessageBox.warning(self, name, str(error))
        except Cancelled:
            pass
        except TrackerError as error:
            QMessageBox.warning(self, name, str(error))


def create_folders_dialog(services: Services, shell: ShellPort, parent: QWidget) -> QDialog:
    """Create the shared ROM folder editor for the currently displayed account."""
    return FoldersDialog(services, shell, parent)
