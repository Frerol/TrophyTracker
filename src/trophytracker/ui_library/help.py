"""The next step for a Library card that cannot be played as it is."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from ..domain import LibraryEntry
from ..ui_shell.components import Button, EditorDialog, ElidedLabel, Message
from .formatting import counted_games


class CardHelpDialog(EditorDialog):
    """One shared message with the actions that can solve the problem."""

    def __init__(self, title: str, body: str, detail: str,
                 actions: tuple[tuple[str, Callable[[], None]], ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        self.message = Message(title, body, tone="gold", inset=True)
        layout.addWidget(self.message)
        self.detail = ElidedLabel(detail, "inset", middle=True)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.detail)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.buttons: dict[str, Button] = {}
        for index, (text, action) in enumerate(actions):
            button = Button(text, variant="secondary" if index else "primary")
            button.clicked.connect(lambda checked=False, run=action: self._run(run))
            row.addWidget(button)
            self.buttons[text] = button
        row.addStretch(1)
        close = Button("Close", variant="quiet")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)

    def _run(self, action: Callable[[], None]) -> None:
        self.accept()
        action()


def folder_text(folder: Path, games: int) -> str:
    stay = "stays" if games == 1 else "stay"
    return (f"The folder {folder} cannot be opened or is empty. If it is on an external or network drive, "
            f"connect the drive and check again. {counted_games(games)} from it {stay} in your library.")


def unrecognized_text(entry: LibraryEntry, console: str, *, hashes_missing: bool) -> str:
    if not any(copy.digest for copy in entry.copies):
        return (f"TrophyTracker could not calculate the hash of {entry.title}, so it cannot tell which game "
                "it is. GameCube and Wii RVZ, WIA and GCZ files need Dolphin installed and free disk space. "
                "You can verify the hashes again or choose the game yourself.")
    if hashes_missing:
        return (f"The list of known {console} files has not been downloaded yet, so {entry.title} "
                "cannot be recognized. Downloading it takes one request.")
    return (f"RetroAchievements has a game with this title, but does not list this file of {entry.title}. "
            "It can be another region or revision, a modified ROM or a damaged file. You can choose the game "
            "yourself, but achievements may not work with this file.")
