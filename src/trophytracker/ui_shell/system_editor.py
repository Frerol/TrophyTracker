"""Add or edit a console's local setup in one dialog."""
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QMessageBox, QScrollArea,
    QVBoxLayout, QWidget,
)

from ..console_names import console_name
from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation
from ..roms import normalize_path
from ..systems import read_systems, save_system, SystemsSnapshot
from .components import Button, EditorDialog, ElidedLabel, field_label, label, wrapped
from .emulator_settings import EmulatorFields
from .folder_editor import FolderEditor
from .path_text import display_path, path_label
from .ports import Services, ShellPort

SavedSystem = Callable[[int, str, tuple[int, ...]], None]


class SystemEditor(EditorDialog):
    def __init__(self, services: Services, shell: ShellPort, parent: QWidget,
                 on_saved: SavedSystem, *, console_id: int | None = None,
                 choose_folder: bool = False) -> None:
        super().__init__(parent)
        self._services = services
        self._shell = shell
        self._display = shell.display()
        self._on_saved = on_saved
        self._snapshot: SystemsSnapshot | None = None
        self._home: Path | None = None
        self._paths: list[Path] = []
        self._suggested: Path | None = None
        self._suggestion_revision = 0
        self._suggestion_token: Cancellation | None = None
        self._load_token: Cancellation | None = None
        self._save_token: Cancellation | None = None
        self._saving = False
        self._closed = False
        self._fitted = False
        self._folder_editor: FolderEditor | None = None

        title = "Edit system" if console_id is not None else "Add system"
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        self._maximum_height = min(690, parent.window().height() - 46,
                                   parent.screen().availableGeometry().height() - 48)
        self.resize(560, self._maximum_height)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 24)
        layout.setSpacing(8)
        layout.addWidget(label(title, "dialogTitle"))
        layout.addWidget(wrapped("Choose a console and configure its emulator, ROM folders, or both."))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setAccessibleName("System configuration")
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(scroll, 1)
        self._scroll = scroll
        scroll.viewport().setProperty("role", "editorPage")
        self.fields = QWidget()
        self.fields.setProperty("role", "editorPage")
        scroll.setWidget(self.fields)
        form = QVBoxLayout(self.fields)
        form.setContentsMargins(0, 0, 4, 0)
        form.setSpacing(7)
        self.console = QComboBox()
        self.console.setAccessibleName("Console")
        self.console.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.console.setMinimumContentsLength(16)
        self.console.setMaxVisibleItems(12)
        form.addWidget(field_label("Console", self.console, "C"))
        form.addWidget(self.console)

        self.emulator = EmulatorFields(services, shell, self._display, self.console)
        self.emulator.source_changed.connect(self._suggest_folder)
        form.addWidget(self.emulator)

        self.folder_panel = QWidget()
        folders = QVBoxLayout(self.folder_panel)
        folders.setContentsMargins(0, 0, 0, 0)
        folder_heading = QHBoxLayout()
        folder_heading.addWidget(label("ROM folders", "heading"), 1)
        self.add_folder = Button("Add folder", variant="pill")
        self.add_folder.setAccessibleName("Choose a ROM folder")
        self.add_folder.clicked.connect(lambda: self._browse_folder())
        folder_heading.addWidget(self.add_folder)
        folders.addLayout(folder_heading)
        account = self._display.account
        account_note = (f"Folders for {account.username}." if account else
                        "Choose a displayed account to configure ROM folders.")
        note = ElidedLabel(account_note, "secondary") if account else wrapped(account_note)
        folders.addWidget(note)
        self.folder_rows = QVBoxLayout()
        folders.addLayout(self.folder_rows)
        self.suggestion = QWidget()
        suggested = QHBoxLayout(self.suggestion)
        suggested.setContentsMargins(0, 0, 0, 0)
        self.suggestion_text = label("")
        self.suggestion_text.setWordWrap(True)
        suggested.addWidget(self.suggestion_text, 1)
        self.use_suggestion = Button("Use suggested folder", compact=True)
        self.use_suggestion.clicked.connect(self._use_suggestion)
        suggested.addWidget(self.use_suggestion)
        folders.addWidget(self.suggestion)
        self.suggestion.hide()
        self.add_folder.setVisible(account is not None)
        form.addWidget(self.folder_panel)
        form.addStretch()

        self.status = label("Loading system configuration…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel = Button("Cancel")
        self.cancel.clicked.connect(self.reject)
        self.save = Button("Save", variant="primary")
        self.save.setAutoDefault(False)
        self.save.clicked.connect(self._save)
        for button in (self.cancel, self.save):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.console.currentIndexChanged.connect(self._console_changed)
        self.fields.setEnabled(False)
        self.save.setEnabled(False)
        self.finished.connect(self._close_requests)
        self._load(console_id, choose_folder)

    def _current(self) -> bool:
        return not self._closed and self._display.matches(self._shell.display())

    def _close_requests(self, _result: int) -> None:
        self._closed = True
        if self._folder_editor is not None:
            self._folder_editor.reject()
        for token in (self._load_token, self._save_token, self._suggestion_token):
            if token is not None:
                token.cancel()
        self.emulator.close_requests()

    def _load(self, requested: int | None, choose_folder: bool) -> None:
        foundation = self._services.foundation
        account_id = self._display.account.id if self._display.account else None
        read_home = getattr(self._services.launch, "home_directory", None)

        def work(token: Cancellation) -> tuple[SystemsSnapshot, Path | None]:
            return read_systems(foundation, account_id, token), read_home() if read_home else None

        def loaded(result: tuple[SystemsSnapshot, Path | None]) -> None:
            if not self._current():
                return
            self._snapshot, self._home = result
            self.emulator.home = self._home
            with QSignalBlocker(self.console):
                self.console.addItem("Select a console", None)
                for item in self._snapshot.consoles:
                    self.console.addItem(item.name, item.id)
                    self.console.setItemData(self.console.count() - 1, item.name,
                                             Qt.ItemDataRole.ToolTipRole)
                index = self.console.findData(requested)
                if index == -1 and requested is not None:
                    self.console.addItem(console_name(requested), requested)
                    index = self.console.count() - 1
                self.console.setCurrentIndex(max(0, index))
            self.fields.setEnabled(True)
            self.console.setEnabled(requested is None)
            self._console_changed()
            if requested is None:
                self.console.setFocus()
            elif choose_folder and self.add_folder.isEnabled():
                self.add_folder.setFocus()
            else:
                self.emulator.executable.setFocus()

        self._load_token = self._shell.submit(work, loaded, self._failed, display=self._display)

    def _fit_height(self) -> None:
        """Open at the height of the content, then only grow when a console needs more."""
        if self._closed:
            return
        self.layout().activate()
        self.fields.layout().activate()
        chrome = self.height() - self._scroll.height()
        form = self.fields.layout()
        needed = max(form.sizeHint().height(), form.totalHeightForWidth(self._scroll.viewport().width()))
        wanted = chrome + needed + 8
        least = self.height() if self._fitted else self.minimumSizeHint().height()
        self._fitted = True
        self.resize(self.width(), min(self._maximum_height, max(least, wanted)))

    def _show_status(self, message: str) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _console_changed(self, _index: int = 0) -> None:
        if self._snapshot is None:
            return
        selected = self.console.currentData()
        system = self._snapshot.systems.get(selected)
        self._paths = [folder.path for folder in system.folders] if system else []
        self.emulator.setEnabled(selected is not None)
        self.emulator.show_config(system.emulator if system else None)
        self.add_folder.setEnabled(selected is not None and self._display.account is not None)
        self.save.setEnabled(selected is not None)
        self._show_status("")
        self._show_folders()
        self._suggest_folder()
        QTimer.singleShot(0, self, self._fit_height)

    def _show_folders(self) -> None:
        while self.folder_rows.count():
            widget = self.folder_rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        if not self._paths and self._display.account:
            self.folder_rows.addWidget(label("No ROM folder yet"))
        previous = self.add_folder
        for path in self._paths:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(path_label(path, self._home), 1)
            change = Button("Change", compact=True)
            change.setAccessibleName(f"Change ROM folder {path}")
            change.setToolTip(str(path))
            change.clicked.connect(lambda _, old=path: self._browse_folder(old))
            layout.addWidget(change)
            remove = Button("Remove", compact=True)
            remove.setAccessibleName(f"Remove ROM folder {path}")
            remove.setToolTip(str(path))
            remove.clicked.connect(lambda _, old=path: self._remove_folder(old))
            layout.addWidget(remove)
            self.folder_rows.addWidget(row)
            QWidget.setTabOrder(previous, change)
            QWidget.setTabOrder(change, remove)
            previous = remove
        QWidget.setTabOrder(previous, self.use_suggestion)
        QWidget.setTabOrder(self.use_suggestion, self.cancel)
        QWidget.setTabOrder(self.cancel, self.save)
        self.suggestion.setVisible(self._suggested is not None and self._suggested not in self._paths)

    def _browse_folder(self, old: Path | None = None) -> None:
        if not self._current() or self._folder_editor is not None:
            return
        editor = FolderEditor(self, self.console.currentText(), self._home, old)
        self._folder_editor = editor

        def finished(result: int) -> None:
            self._folder_editor = None
            if result == QDialog.DialogCode.Accepted and editor.selected_path is not None and self._current():
                self._stage_folder(editor.selected_path, old)
            editor.deleteLater()

        editor.finished.connect(finished)
        editor.open()

    def _stage_folder(self, path: Path, old: Path | None = None) -> None:
        path = normalize_path(path)
        if path == old:
            return
        if path in self._paths:
            self._show_status("That ROM folder is already in this system.")
            return
        if old is None:
            self._paths.append(path)
        else:
            self._paths[self._paths.index(old)] = path
        self._show_status("")
        self._show_folders()
        self.add_folder.setFocus()

    def _remove_folder(self, path: Path) -> None:
        confirmed = QMessageBox.question(
            self, "Remove ROM folder",
            "Remove this folder from the system when you save? ROM files will remain in place.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if confirmed == QMessageBox.StandardButton.Yes and self._current():
            self._paths.remove(path)
            self._show_folders()
            self.add_folder.setFocus()

    def _suggest_folder(self) -> None:
        self._suggestion_revision += 1
        revision = self._suggestion_revision
        if self._suggestion_token is not None:
            self._suggestion_token.cancel()
        self._suggested = None
        self.suggestion.hide()
        config = self.emulator.config() if self.console.currentData() is not None else None
        suggest = getattr(self._services.launch, "suggested_rom_folder", None)
        if (self._display.account is None or config is None or config.flatpak_id or suggest is None
                or config.executable.suffix.casefold() != ".sh"):
            return

        def work(token: Cancellation) -> Path | None:
            token.check()
            return suggest(config.console_id, config.executable)

        def complete(path: Path | None) -> None:
            if not self._current() or revision != self._suggestion_revision or path is None:
                return
            self._suggested = path
            self.suggestion_text.setText(f"EmuDeck found {display_path(path, self._home)}")
            self.suggestion_text.setToolTip(str(path))
            self.suggestion_text.setAccessibleName(f"EmuDeck found {path}")
            self.suggestion.setVisible(path not in self._paths)

        self._suggestion_token = self._shell.submit(
            work, complete, lambda _: None, display=self._display)

    def _use_suggestion(self) -> None:
        if self._suggested is not None:
            self._stage_folder(self._suggested)

    def _save(self) -> None:
        if self._saving or self._snapshot is None or not self._current():
            return
        console_id = self.console.currentData()
        if console_id is None:
            return
        configuration = self.emulator.config()
        paths = tuple(self._paths)
        if configuration is None and not paths:
            self._show_status("Choose an emulator or add at least one ROM folder.")
            return
        original = self._snapshot.systems.get(console_id)
        foundation = self._services.foundation
        account_id = self._display.account.id if self._display.account else None
        name = self.console.currentText()
        self._saving = True
        self.fields.setEnabled(False)
        self.save.setEnabled(False)
        self._show_status("Saving system…")

        def work(token: Cancellation) -> tuple[int, ...]:
            return tuple(folder.id for folder in save_system(
                foundation, account_id, console_id, configuration, original, paths, token))

        def complete(folder_ids: tuple[int, ...]) -> None:
            if self._current():
                self.accept()
                self._on_saved(console_id, name, folder_ids)

        self._save_token = self._shell.submit(work, complete, self._failed, display=self._display)

    def _failed(self, error: TrackerError) -> None:
        if not self._current() or isinstance(error, Cancelled):
            return
        self._saving = False
        if self._snapshot is not None:
            self.fields.setEnabled(True)
            self.save.setEnabled(True)
        self._show_status(str(error))
