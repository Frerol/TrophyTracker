"""Incremental emulator discovery with cooperative dialog cancellation."""
from __future__ import annotations

from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation
from .components import Button, label
from .path_text import display_path
from .ports import ShellPort

if TYPE_CHECKING:
    from ..launch import DiscoveryResult, EmulatorCandidate, Launch

_EMUDECK_EXPLANATION = (
    "EmuDeck launchers keep EmuDeck's cloud saves working when they are enabled "
    "and can take longer to start."
)


class DiscoveryDialog(QDialog):
    def __init__(self, parent: QWidget, shell: ShellPort, launch: Launch,
                 console_id: int, console_name: str, *, home: Path | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Find Emulator — {console_name}")
        self.resize(760, 420)
        self._shell = shell
        self._home = home
        self._abandoned = False
        self._launch = launch
        self._console = console_id
        self._token: Cancellation | None = None
        self._closing: QDialog.DialogCode | None = None
        self._items: SimpleQueue[EmulatorCandidate] = SimpleQueue()
        self._seen: set[EmulatorCandidate] = set()
        self.candidate: EmulatorCandidate | None = None
        layout = QVBoxLayout(self)
        description = label("Search installed apps and common locations, including Flatpaks, "
                            "or select a folder containing a portable emulator.")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.launcher_note = label(_EMUDECK_EXPLANATION)
        self.launcher_note.setWordWrap(True)
        self.launcher_note.hide()
        layout.addWidget(self.launcher_note)
        tools = QHBoxLayout()
        self.installed = Button("Search installed apps and common locations")
        self.folder = Button("Search folder")
        tools.addWidget(self.installed)
        tools.addWidget(self.folder)
        layout.addLayout(tools)
        self.results = QListWidget()
        self.results.setAccessibleName("Discovered emulators")
        layout.addWidget(self.results)
        self.status = label("Searching…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.use = Button("Use emulator", variant="primary")
        self.use.setEnabled(False)
        self.cancel = Button("Cancel")
        actions.addWidget(self.cancel)
        actions.addWidget(self.use)
        layout.addLayout(actions)
        self.results.currentItemChanged.connect(lambda *_: self.use.setEnabled(
            self._closing is None and self.results.currentItem() is not None))
        self.results.itemDoubleClicked.connect(self.accept)
        self.installed.clicked.connect(lambda: self.search(None))
        self.folder.clicked.connect(self._search_folder)
        self.use.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        self._timer = QTimer(self, interval=30)
        self._timer.timeout.connect(self._publish)
        self._timer.start()
        QTimer.singleShot(0, self, lambda: self.search(None))

    def abandon(self) -> None:
        self._abandoned = True
        if self._token is not None:
            self._token.cancel()
        self._timer.stop()
        self.done(QDialog.DialogCode.Rejected)

    def _search_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Search emulator folder")
        if path:
            self.search(Path(path))

    def search(self, root: Path | None) -> None:
        if self._abandoned or self._token is not None or self._closing is not None:
            return
        self.results.clear()
        self._seen.clear()
        self.status.setText("Searching…")
        self.installed.setEnabled(False)
        self.folder.setEnabled(False)
        discover = partial(self._launch.discover, self._console, root=root, publish=self._items.put)
        try:
            self._token = self._shell.submit(discover, self._complete, self._failed)
        except TrackerError as error:
            self._failed(error)

    def _add(self, candidate: EmulatorCandidate) -> None:
        if candidate in self._seen:
            return
        self._seen.add(candidate)
        location = (f"{candidate.flatpak_id} ({candidate.installation or 'automatic'})"
                    if candidate.flatpak_id else display_path(candidate.executable, self._home))
        suffix = " · libretro core required" if candidate.needs_core else ""
        title = candidate.name
        if candidate.emudeck_launcher:
            title += " · EmuDeck launcher"
            if candidate.recommended:
                title += " · recommended"
            self.launcher_note.show()
        item = QListWidgetItem(f"{title}{suffix}\n{location}")
        item.setData(Qt.ItemDataRole.UserRole, candidate)
        path = str(candidate.executable)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title}{suffix} · {location} · {path}")
        item.setToolTip(f"{path}\n{_EMUDECK_EXPLANATION}" if candidate.emudeck_launcher else path)
        self.results.addItem(item)
        if self.results.count() == 1:
            self.results.setCurrentItem(item)

    def _publish(self) -> None:
        for _ in range(64):
            try:
                candidate = self._items.get_nowait()
            except Empty:
                break
            if self._closing is None:
                self._add(candidate)

    def _complete(self, result: DiscoveryResult) -> None:
        if self._abandoned:
            return
        self._publish()
        if self._closing is None:
            for candidate in result.candidates:
                self._add(candidate)
        count = len(self._seen)
        details = [f"Found {count} emulator{'s' if count != 1 else ''}."]
        if result.limited:
            details.append("Search limit reached. Try Search folder.")
        if not count:
            details.append("Try Search folder or Browse in Settings.")
        self._settle(" ".join((*details, *result.warnings)))

    def _failed(self, error: TrackerError) -> None:
        if self._abandoned:
            return
        self._settle("Search cancelled." if isinstance(error, Cancelled) else str(error))

    def _settle(self, message: str) -> None:
        self._token = None
        if self._closing is not None:
            self.done(self._closing)
            return
        self.status.setText(message)
        self.installed.setEnabled(True)
        self.folder.setEnabled(True)

    def _finish(self, code: QDialog.DialogCode) -> None:
        if self._closing is not None:
            return
        self._closing = code
        if self._token is None:
            self.done(code)
            return
        self._token.cancel()
        self.status.setText("Stopping search…")
        self.use.setEnabled(False)
        self.cancel.setEnabled(False)

    def accept(self) -> None:
        row = self.results.currentItem()
        if row is not None:
            self.candidate = row.data(Qt.ItemDataRole.UserRole)
            self._finish(QDialog.DialogCode.Accepted)

    def reject(self) -> None:
        self._finish(QDialog.DialogCode.Rejected)

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.reject()
