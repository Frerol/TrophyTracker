"""Emulator fields shared by Add system and Edit."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QVBoxLayout, QWidget,
)

from ..domain import EmulatorConfig
from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation
from ..launch import CoreDiscoveryResult
from .components import Button, label, text_field
from .discovery import DiscoveryDialog
from .path_text import display_path, entered_path
from .ports import Display, Services, ShellPort


class EmulatorFields(QWidget):
    source_changed = Signal()

    def __init__(self, services: Services, shell: ShellPort,
                 display: Display, console: QComboBox) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._display = display
        self.console = console
        self.home: Path | None = None
        self._flatpak: tuple[str, str | None] | None = None
        self._cores_generation = 0
        self._cores_token: Cancellation | None = None
        self._cores_directory: Path | None = None
        self._discovery: DiscoveryDialog | None = None
        self._closed = False
        self._updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(label("Emulator", "heading"))
        layout.addWidget(label("Shared by all accounts."))
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.executable = self._field("Path to the emulator executable", "Executable")
        self.executable.textChanged.connect(self._executable_changed)
        browse = Button("Browse", compact=True)
        browse.setAccessibleName("Browse for an emulator executable")
        browse.clicked.connect(self._browse_executable)
        find = Button("Find", compact=True)
        find.setAccessibleName("Find an emulator")
        find.clicked.connect(self._find)
        executable_label = QLabel("&Executable")
        executable_label.setBuddy(self.executable)
        form.addRow(executable_label, self._row(self.executable, browse, find))
        self.flatpak_info = label("")
        self.flatpak_info.setWordWrap(True)
        self.flatpak_info.hide()
        form.addRow(self.flatpak_info)
        self.core = self._field("Optional libretro core (DLL on Windows, SO on Linux)", "Core")
        self.core.textChanged.connect(lambda: self._describe_path(self.core))
        core_browse = Button("Browse", compact=True)
        core_browse.setAccessibleName("Browse for a libretro core")
        core_browse.clicked.connect(self._browse_core)
        core_label = QLabel("C&ore")
        core_label.setBuddy(self.core)
        form.addRow(core_label, self._row(self.core, core_browse))
        self.core_choices = QComboBox()
        self.core_choices.setAccessibleName("Installed cores")
        self.core_choices.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.core_choices.setMinimumContentsLength(16)
        self.core_choices.setToolTip("Installed RetroArch cores for this console")
        self.core_choices.addItem("Choose a core…", None)
        self.core_choices.activated.connect(self._choose_core)
        self.core_choices.hide()
        form.addRow(self.core_choices)
        self.core_status = label("")
        self.core_status.setWordWrap(True)
        self.core_status.hide()
        form.addRow(self.core_status)
        self.arguments = self._field("Optional, e.g. --fullscreen {rom_path}", "Arguments")
        form.addRow("Ar&guments", self.arguments)
        layout.addLayout(form)

    @staticmethod
    def _field(placeholder: str, name: str) -> QLineEdit:
        edit = text_field(name, placeholder)
        edit.setMinimumWidth(120)
        return edit

    @staticmethod
    def _row(edit: QLineEdit, *buttons: Button) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        for button in buttons:
            row.addWidget(button)
        return row

    def close_requests(self) -> None:
        self._closed = True
        if self._cores_token is not None:
            self._cores_token.cancel()
        if self._discovery is not None:
            self._discovery.abandon()

    def config(self) -> EmulatorConfig | None:
        executable = self.executable.text().strip()
        if not executable:
            return None
        core = self.core.text().strip()
        app_id, installation = self._flatpak or (None, None)
        return EmulatorConfig(self.console.currentData(), entered_path(executable, self.home),
                              self.arguments.text().strip() or None,
                              entered_path(core, self.home) if core else None, app_id, installation)

    def show_config(self, config: EmulatorConfig | None) -> None:
        self._updating = True
        try:
            self.executable.setText(display_path(config.executable, self.home) if config else "")
            self.core.setText(display_path(config.core, self.home) if config and config.core else "")
            self.arguments.setText(config.arguments or "" if config else "")
        finally:
            self._updating = False
        self._set_flatpak(
            config.flatpak_id if config else None,
            config.installation if config else None,
            refresh_cores=False,
        )
        self._refresh_cores()

    def _set_flatpak(self, app_id: str | None, installation: str | None, *,
                     refresh_cores: bool = True) -> None:
        previous = self._flatpak
        self._flatpak = (app_id, installation) if app_id else None
        self.flatpak_info.setVisible(bool(app_id))
        self.flatpak_info.setText(
            f"Flatpak {app_id} ({installation or 'automatic installation'}). "
            "ROM files must be accessible to the Flatpak. RetroArch needs a core installed "
            "for this Flatpak version." if app_id else "")
        if refresh_cores and self._flatpak != previous:
            self._refresh_cores()
            self.source_changed.emit()

    def _clear_flatpak(self) -> None:
        self._set_flatpak(None, None, refresh_cores=False)

    def _describe_path(self, field: QLineEdit) -> None:
        value = field.text().strip()
        path = str(entered_path(value, self.home)) if value else ""
        field.setToolTip(path)
        field.setAccessibleDescription(path)

    def _executable_changed(self, _text: str) -> None:
        self._describe_path(self.executable)
        if self._updating:
            return
        self._clear_flatpak()
        self._refresh_cores()
        self.source_changed.emit()

    def _clear_core_suggestions(self) -> None:
        self._cores_directory = None
        with QSignalBlocker(self.core_choices):
            self.core_choices.clear()
        self.core_choices.hide()
        self.core_status.clear()
        self.core_status.hide()

    def _refresh_cores(self) -> None:
        self._cores_generation += 1
        generation = self._cores_generation
        if self._cores_token is not None:
            self._cores_token.cancel()
            self._cores_token = None
        console_id = self.console.currentData()
        executable_text = self.executable.text().strip()
        discover = getattr(self._services.launch, "discover_cores", None)
        if console_id is None or not executable_text or discover is None:
            self._clear_core_suggestions()
            return
        self._clear_core_suggestions()
        executable = entered_path(executable_text, self.home)
        flatpak_id = self._flatpak[0] if self._flatpak else None

        def read(token: Cancellation) -> CoreDiscoveryResult:
            token.check()
            return discover(console_id, executable, token, flatpak_id=flatpak_id)

        def current() -> bool:
            return (not self._closed and generation == self._cores_generation
                    and self._display.matches(self._shell.display()))

        def complete(result: CoreDiscoveryResult) -> None:
            if not current():
                return
            self._cores_token = None
            self._apply_core_result(result)

        def failed(error: Exception) -> None:
            if not current():
                return
            self._cores_token = None
            if not isinstance(error, Cancelled):
                self._clear_core_suggestions()

        try:
            token = self._shell.submit(read, complete, failed, display=self._display)
        except TrackerError:
            return
        if generation == self._cores_generation and token is not None:
            self._cores_token = token

    def _apply_core_result(self, result: CoreDiscoveryResult) -> None:
        if not result.is_retroarch:
            self._clear_core_suggestions()
            return
        cores = tuple(result.cores)
        self._cores_directory = result.cores_directory
        with QSignalBlocker(self.core_choices):
            self.core_choices.clear()
            self.core_choices.addItem("Choose a core…", None)
            for core in cores:
                self.core_choices.addItem(core.name, str(core.path))
                index = self.core_choices.count() - 1
                self.core_choices.setItemData(
                    index, f"{core.name} — {core.path}", Qt.ItemDataRole.ToolTipRole)
        if cores:
            self.core_choices.show()
        else:
            self.core_choices.hide()
        default = result.default if cores else None
        if default is None and len(cores) == 1:
            default = cores[0].path
        current_core = self.core.text().strip()
        if current_core:
            current_core = str(entered_path(current_core, self.home))
        if not current_core and default is not None:
            self.core.setText(display_path(default, self.home))
            current_core = str(default)
        selected = 0
        if current_core:
            selected = max(0, self.core_choices.findData(current_core))
        with QSignalBlocker(self.core_choices):
            self.core_choices.setCurrentIndex(selected)
        if not cores:
            message = (
                "No installed RetroArch core matches this console. Use RetroArch's own "
                "core downloader to install one; TrophyTracker does not download cores. "
                "Browse can still select a core file."
            )
        elif len(cores) > 1 and default is None and not current_core:
            message = (
                "Several installed cores match this console. Choose one from Installed "
                "cores or browse for a core. Cores without a readable .info file are "
                "not suggested; Browse can still select one."
            )
        else:
            message = (
                "Installed RetroArch cores for this console are listed. Cores without a "
                "readable .info file are not suggested; Browse can still select one."
            )
        self.core_status.setText(message)
        self.core_status.show()

    def _choose_core(self, index: int) -> None:
        if index <= 0:
            return
        value = self.core_choices.itemData(index)
        if not value:
            return
        self.core.setText(display_path(Path(value), self.home))
        self.core.setFocus()

    def _browse_executable(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose emulator executable")
        if path:
            self._updating = True
            try:
                self.executable.setText(display_path(Path(path), self.home))
            finally:
                self._updating = False
            self._clear_flatpak()
            self._refresh_cores()
            self.source_changed.emit()

    def _browse_core(self) -> None:
        directory = str(self._cores_directory) if self._cores_directory is not None else ""
        path, _ = QFileDialog.getOpenFileName(self, "Choose libretro core", directory,
                                             "Libretro cores (*.dll *.so *.dylib)")
        if path:
            self.core.setText(display_path(Path(path), self.home))

    @staticmethod
    def _looks_like_retroarch(executable: str, flatpak_id: str | None) -> bool:
        if flatpak_id == "org.libretro.RetroArch":
            return True
        name = Path(executable).name.casefold()
        for suffix in (".exe", ".appimage", ".sh"):
            if name.endswith(suffix):
                name = name[:-len(suffix)]
                break
        return name == "retroarch" or name.startswith("retroarch-") or name.startswith("retroarch_")

    def _find(self) -> None:
        console_id = self.console.currentData()
        if console_id is None:
            QMessageBox.warning(self, "Find Emulator", "Select a console first.")
            return
        dialog = DiscoveryDialog(self, self._shell, self._services.launch,
                                 console_id, self.console.currentText(), home=self.home)
        self._discovery = dialog

        def chosen() -> None:
            candidate = dialog.candidate
            if (candidate is None or self._closed or self.console.currentData() != console_id
                    or not self._display.matches(self._shell.display())):
                return
            previous_id = self._flatpak[0] if self._flatpak else None
            previous_retroarch = self._looks_like_retroarch(
                self.executable.text(), previous_id)
            preserve_core = (
                candidate.name == "RetroArch"
                and previous_retroarch
                and bool(self.core.text().strip())
            )
            if not preserve_core and (
                not candidate.needs_core or candidate.flatpak_id != previous_id
            ):
                self.core.clear()
            self._updating = True
            try:
                self.executable.setText(display_path(candidate.executable, self.home))
            finally:
                self._updating = False
            self._set_flatpak(candidate.flatpak_id, candidate.installation,
                              refresh_cores=False)
            self._refresh_cores()
            self.source_changed.emit()

        def finished(_result: int) -> None:
            self._discovery = None
            dialog.deleteLater()

        dialog.accepted.connect(chosen)
        dialog.finished.connect(finished)
        dialog.open()
