"""Shared emulator configuration editor embedded in Settings."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)

from ..domain import Console, EmulatorConfig
from ..jobs import Cancellation
from .components import Button, Panel, label
from .discovery import DiscoveryDialog
from .ports import Services, ShellPort


class EmulatorSettings(Panel):
    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._flatpak: tuple[str, str | None] | None = None
        self._requested: int | None = None
        self._generation = 0
        layout = QVBoxLayout(self)
        layout.addWidget(label("Emulators", "heading"))
        form = QFormLayout()
        self.console = QComboBox()
        self.console.setAccessibleName("Console")
        self.console.addItem("Select a console", None)
        self.console.currentIndexChanged.connect(self._load)
        form.addRow("&Console", self.console)
        self.executable = self._field("Path to the emulator executable", "Executable")
        self.executable.textEdited.connect(self._clear_flatpak)
        browse = Button("Browse", compact=True)
        browse.clicked.connect(self._browse_executable)
        find = Button("Find", compact=True)
        find.clicked.connect(self._find)
        executable_label = QLabel("&Executable")
        executable_label.setBuddy(self.executable)
        form.addRow(executable_label, self._row(self.executable, browse, find))
        self.flatpak_info = label("")
        self.flatpak_info.setWordWrap(True)
        self.flatpak_info.hide()
        form.addRow(self.flatpak_info)
        self.core = self._field("Optional libretro core (DLL on Windows, SO on Linux)", "Core")
        core_browse = Button("Browse", compact=True)
        core_browse.setAccessibleName("Browse for a libretro core")
        core_browse.clicked.connect(self._browse_core)
        core_label = QLabel("C&ore")
        core_label.setBuddy(self.core)
        form.addRow(core_label, self._row(self.core, core_browse))
        self.arguments = self._field("Optional, e.g. --fullscreen {rom_path}", "Arguments")
        for field in (self.executable, self.core, self.arguments):
            field.textEdited.connect(self._edit_started)
        form.addRow("Ar&guments", self.arguments)
        layout.addLayout(form)
        self.save = Button("Save Emulator", variant="primary")
        self.save.clicked.connect(self._save)
        layout.addWidget(self.save)
        self.configured = QListWidget()
        self.configured.setAccessibleName("Configured emulators")
        self.configured.setMinimumHeight(110)
        self.configured.setMaximumHeight(180)
        layout.addWidget(self.configured)
        remove = Button("Remove Selected", variant="danger")
        remove.clicked.connect(self._remove_selected)
        layout.addWidget(remove)

    @staticmethod
    def _field(placeholder: str, name: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setAccessibleName(name)
        edit.setMinimumWidth(120)
        return edit

    @staticmethod
    def _row(edit: QLineEdit, *buttons: Button) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        for button in buttons:
            row.addWidget(button)
        return row

    def _warning(self, error: Exception) -> None:
        QMessageBox.warning(self, "Emulators", str(error))

    def refresh(self) -> None:
        launch = self._services.launch
        emulators = self._services.foundation.emulators

        def read(token: Cancellation) -> tuple[tuple[Console, ...], tuple[EmulatorConfig, ...]]:
            token.check()
            return launch.configurable_consoles(), emulators.all()

        self._shell.submit(read, lambda data: self._show_configurations(*data), self._warning)

    def focus_console(self, console_id: int) -> None:
        self._requested = console_id
        self._apply_requested()

    def _apply_requested(self) -> None:
        index = self.console.findData(self._requested)
        if self._requested is not None and index >= 0:
            self._requested = None
            self.console.setCurrentIndex(index)
            self.console.setFocus()

    def _show_configurations(self, consoles: tuple[Console, ...],
                             configs: tuple[EmulatorConfig, ...]) -> None:
        selected = self.console.currentData()
        names = {console.id: console.name for console in consoles}
        with QSignalBlocker(self.console):
            self.console.clear()
            self.console.addItem("Select a console", None)
            for console in consoles:
                self.console.addItem(console.name, console.id)
            self.console.setCurrentIndex(max(0, self.console.findData(selected)))
        current = self.configured.currentItem()
        previous = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.configured.clear()
        for config in configs:
            name = names.get(config.console_id, f"Console {config.console_id}")
            location = (f"{config.flatpak_id} ({config.installation or 'automatic'})"
                        if config.flatpak_id else str(config.executable))
            core = f" · Core {config.core}" if config.core else ""
            summary = f"{name} · {location}{core}"
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, config.console_id)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, summary)
            row = Panel()
            row_layout = QHBoxLayout(row)
            title = label(summary)
            title.setWordWrap(True)
            title.setToolTip(summary)
            button = Button("−", compact=True, variant="danger")
            button.setAccessibleName(f"Remove emulator for {name}")
            button.clicked.connect(lambda checked=False, cid=config.console_id: self._remove(cid))
            row_layout.addWidget(title, 1)
            row_layout.addWidget(button)
            item.setSizeHint(row.sizeHint())
            self.configured.addItem(item)
            self.configured.setItemWidget(item, row)
            if config.console_id == previous:
                self.configured.setCurrentItem(item)
        self._apply_requested()

    def _load(self) -> None:
        self._generation += 1
        generation = self._generation
        console_id = self.console.currentData()
        self._show_config(None)
        if console_id is None:
            return
        get = self._services.foundation.emulators.get

        def complete(config: EmulatorConfig | None) -> None:
            if generation == self._generation:
                self._show_config(config)

        self._shell.submit(lambda token: get(console_id), complete, self._warning)

    def _show_config(self, config: EmulatorConfig | None) -> None:
        self.executable.setText(str(config.executable) if config else "")
        self.core.setText(str(config.core) if config and config.core else "")
        self.arguments.setText(config.arguments or "" if config else "")
        self._set_flatpak(config.flatpak_id if config else None, config.installation if config else None)

    def _set_flatpak(self, app_id: str | None, installation: str | None) -> None:
        self._flatpak = (app_id, installation) if app_id else None
        self.flatpak_info.setVisible(bool(app_id))
        self.flatpak_info.setText(
            f"Flatpak {app_id} ({installation or 'automatic installation'}). "
            "ROM files must be accessible to the Flatpak. RetroArch needs a core installed "
            "for this Flatpak version." if app_id else "")

    def _edit_started(self) -> None:
        self._generation += 1

    def _clear_flatpak(self) -> None:
        self._set_flatpak(None, None)

    def _browse_executable(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose emulator executable")
        if path:
            self._edit_started()
            self.executable.setText(path)
            self._clear_flatpak()

    def _browse_core(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose libretro core", "",
                                             "Libretro cores (*.dll *.so *.dylib)")
        if path:
            self._edit_started()
            self.core.setText(path)

    def _find(self) -> None:
        console_id = self.console.currentData()
        if console_id is None:
            QMessageBox.warning(self, "Find Emulator", "Select a console first.")
            return
        dialog = DiscoveryDialog(self, self._shell, self._services.launch,
                                 console_id, self.console.currentText())

        def chosen() -> None:
            candidate = dialog.candidate
            if candidate is None:
                return
            self._edit_started()
            previous_id = self._flatpak[0] if self._flatpak else None
            if not candidate.needs_core or candidate.flatpak_id != previous_id:
                self.core.clear()
            self.executable.setText(str(candidate.executable))
            self._set_flatpak(candidate.flatpak_id, candidate.installation)

        dialog.accepted.connect(chosen)
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def _save(self) -> None:
        console_id = self.console.currentData()
        executable = self.executable.text().strip()
        if console_id is None or not executable:
            QMessageBox.warning(self, "Save Emulator", "A console and emulator executable are required.")
            return
        core = self.core.text().strip()
        app_id, installation = self._flatpak or (None, None)
        config = EmulatorConfig(console_id, Path(executable), self.arguments.text().strip() or None,
                                Path(core) if core else None, app_id, installation)
        save = self._services.foundation.emulators.save
        generation = self._generation
        self.save.setEnabled(False)

        def complete(_: None) -> None:
            self.save.setEnabled(True)
            if generation == self._generation:
                self._show_config(None)
            self._changed()

        def failed(error: Exception) -> None:
            self.save.setEnabled(True)
            self._warning(error)

        self._shell.submit(lambda token: save(config), complete, failed)

    def _remove_selected(self) -> None:
        item = self.configured.currentItem()
        if item is None:
            QMessageBox.information(self, "Emulators", "Select a configured emulator first.")
            return
        self._remove(item.data(Qt.ItemDataRole.UserRole))

    def _remove(self, console_id: int) -> None:
        reply = QMessageBox.question(
            self, "Remove emulator configuration",
            "Remove this emulator configuration? ROM files on disk will remain in place.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        remove = self._services.foundation.emulators.remove

        def complete(_: None) -> None:
            if self.console.currentData() == console_id:
                self._generation += 1
                self._show_config(None)
            self._changed()

        self._shell.submit(lambda token: remove(console_id), complete, self._warning)

    def _changed(self) -> None:
        self._shell.notify_changes(frozenset({"emulators"}))
