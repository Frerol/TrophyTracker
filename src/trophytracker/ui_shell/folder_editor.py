"""A shared modal for choosing one ROM folder for a known console."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ..errors import ValidationError
from ..roms import normalize_path
from .components import Button, EditorDialog, Message, label, text_field, wrapped
from .path_text import display_path, entered_path


class FolderEditor(EditorDialog):
    def __init__(self, parent: QWidget, console: str, home: Path | None,
                 path: Path | None = None) -> None:
        super().__init__(parent)
        self._home = home
        self.selected_path: Path | None = None
        title = "Change ROM folder" if path is not None else "Add ROM folder"
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        self.setMinimumWidth(520)
        self.resize(560, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)
        layout.addWidget(label(title, "dialogTitle"))
        layout.addWidget(wrapped("Choose where this console’s ROMs are stored. Scans index the files in place."))

        self.path = text_field("ROM folder path", "Enter a folder path")
        if path is not None:
            self.path.setText(display_path(path, home))
        self.path.textChanged.connect(self._path_changed)
        caption = label("&Path")
        caption.setTextFormat(Qt.TextFormat.AutoText)
        caption.setBuddy(self.path)
        layout.addWidget(caption)
        row = QHBoxLayout()
        row.addWidget(self.path, 1)
        self.browse = Button("Browse")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.browse)
        layout.addLayout(row)
        layout.addWidget(label("Console", "caption"))
        layout.addWidget(wrapped(console, "strong"))
        self.message = Message(inset=True, tone="danger")
        layout.addWidget(self.message)

        actions = QHBoxLayout()
        actions.addStretch()
        cancel = Button("Cancel")
        cancel.clicked.connect(self.reject)
        self.save = Button("Choose folder" if path is not None else "Add folder", variant="primary")
        self.save.clicked.connect(self._accept_path)
        for button in (cancel, self.save):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.path.returnPressed.connect(self._accept_path)
        self.path.setFocus()
        self._path_changed(self.path.text())

    def _path_changed(self, text: str) -> None:
        self.path.setToolTip(str(entered_path(text, self._home)) if text else "")

    def _browse(self) -> None:
        initial = self.path.toolTip()
        directory = QFileDialog.getExistingDirectory(self, "Choose ROM folder", initial)
        if directory:
            self.path.setText(display_path(Path(directory), self._home))

    def _accept_path(self) -> None:
        try:
            self.selected_path = normalize_path(entered_path(self.path.text().strip(), self._home))
        except ValidationError as error:
            self.message.set_message("Folder path required", str(error))
            self.path.setFocus()
            return
        self.accept()
