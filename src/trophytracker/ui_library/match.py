"""Searchable manual match picker for a library copy."""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QVBoxLayout, QWidget,
)

from ..domain import Game
from ..ui_shell.components import Button, label


class MatchDialog(QDialog):
    """Choose a catalog game for one indexed ROM copy."""

    def __init__(self, parent: QWidget | None, games: Iterable[Game],
                 console_name: str, filename: str, suggested: Game | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Match to Game")
        self.resize(420, 480)
        self.setAccessibleName("Match to Game")
        self._games = tuple(sorted(games, key=lambda game: (game.title.casefold(), game.id)))
        self._suggested = suggested
        self._selected_game: Game | None = None

        layout = QVBoxLayout(self)
        prompt = label(f"Choose a game for {filename} on {console_name}.")
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        self.search = QLineEdit()
        self.search.setAccessibleName("Search games")
        self.search.setPlaceholderText("Search games")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)

        self.results = QListWidget()
        self.results.setAccessibleName("Games")
        self.results.currentItemChanged.connect(lambda *_: self._selection_changed())
        self.results.itemDoubleClicked.connect(lambda *_: self.accept())
        layout.addWidget(self.results, 1)

        self.suggestion = QLabel()
        self.suggestion.setTextFormat(Qt.TextFormat.PlainText)
        self.suggestion.setProperty("role", "secondary")
        self.suggestion.setWordWrap(True)
        self.suggestion.setAccessibleName("Title suggestion")
        if suggested is not None:
            self.suggestion.setText(f"Suggested match: {suggested.title}")
            self.suggestion.show()
        else:
            self.suggestion.setText("")
            self.suggestion.hide()
        layout.addWidget(self.suggestion)

        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_button = Button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.match_button = Button("Match", variant="primary")
        self.match_button.clicked.connect(self.accept)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.match_button)
        layout.addLayout(actions)

        self._filter("")

    @property
    def games(self) -> tuple[Game, ...]:
        return self._games

    @property
    def selected_game(self) -> Game | None:
        item = self.results.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _filter(self, _: str = "") -> None:
        previous = self.selected_game
        text = self.search.text().strip().casefold()
        self.results.blockSignals(True)
        self.results.clear()
        selected_item: QListWidgetItem | None = None
        for game in self._games:
            if text and text not in game.title.casefold():
                continue
            item = QListWidgetItem(game.title)
            item.setData(Qt.ItemDataRole.UserRole, game)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, game.title)
            self.results.addItem(item)
            if previous is not None and game.id == previous.id:
                selected_item = item
        if selected_item is None and previous is None and self._suggested is not None:
            for row in range(self.results.count()):
                item = self.results.item(row)
                game = item.data(Qt.ItemDataRole.UserRole)
                if game.id == self._suggested.id:
                    selected_item = item
                    break
        if selected_item is not None:
            self.results.setCurrentItem(selected_item)
            self.results.scrollToItem(selected_item)
        self.results.blockSignals(False)
        self._selection_changed()

    def _selection_changed(self) -> None:
        selected = self.selected_game
        self._selected_game = selected
        self.match_button.setEnabled(selected is not None)
        if self._suggested is not None and selected is not None and selected.id == self._suggested.id:
            self.suggestion.setText(f"Suggested match: {self._suggested.title}")
            self.suggestion.show()
        elif self._suggested is not None and selected is None:
            self.suggestion.setText(f"Suggested match: {self._suggested.title}")
            self.suggestion.show()
        elif self._suggested is None:
            self.suggestion.hide()
