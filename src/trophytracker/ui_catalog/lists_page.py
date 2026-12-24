"""Account list selection, membership editing and built-in list protections."""
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QInputDialog, QMessageBox, QVBoxLayout, QWidget

from ..diagnostics import redactor
from ..domain import CatalogRow, GameList
from ..errors import TrackerError
from ..jobs import Cancellation
from ..ui_shell.components import Button, FlowLayout, label
from ..ui_shell.ports import Display, Page, Services, ShellPort
from ..ui_shell.theme import PAGE_MARGINS
from .table import GameTable


@dataclass(frozen=True, slots=True)
class ListResult:
    definitions: tuple[GameList, ...]
    selected: GameList | None
    rows: tuple[CatalogRow, ...]
    consoles: dict[int, str]


class ListsPage(Page):
    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._shell = shell
        self._foundation = services.foundation
        self._display = Display(None, -1)
        self._revision = 0
        self._read: Cancellation | None = None
        self._shown_id: int | None = None
        self._pending = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(12)
        layout.addWidget(label("Your lists", "title"))
        subtitle = label("Organize your favorites and keep track of your backlog.")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        toolbar = QWidget()
        controls = FlowLayout(toolbar)
        self.selector = QComboBox()
        self.selector.setAccessibleName("Choose a game list")
        self.selector.setMinimumWidth(200)
        self.selector.currentIndexChanged.connect(self._selection_changed)
        controls.addWidget(self.selector)
        self.new = Button("New List", variant="primary", compact=True)
        self.rename = Button("Rename", compact=True)
        self.delete = Button("Delete", variant="danger", compact=True)
        for button, action in ((self.new, self._create), (self.rename, self._rename),
                               (self.delete, self._delete)):
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addWidget(toolbar)

        self.status = label("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.settings = Button("Open Settings", variant="ghost", compact=True)
        self.settings.clicked.connect(lambda: shell.navigate("settings"))
        layout.addWidget(self.settings)
        self.retry = Button("Retry lists", compact=True)
        self.retry.clicked.connect(self.refresh)
        self.retry.hide()
        layout.addWidget(self.retry)

        self.table = GameTable(False, services, shell)
        self.table.action_requested.connect(self._remove)
        layout.addWidget(self.table, 1)
        self._update_controls()
        self._set_status("Choose an account in Settings to see your lists.")

    def set_display(self, display: Display) -> None:
        if display == self._display:
            return
        self._display = display
        self._invalidate()
        self._shown_id = None
        self._pending = False
        self.selector.blockSignals(True)
        self.selector.clear()
        self.selector.blockSignals(False)
        self.table.set_display(display)
        self.table.replace((), {}, retain=False)
        self.retry.hide()
        self._update_controls()
        if display.account is None:
            self._set_status("Choose an account in Settings to see your lists.")
        else:
            self._set_status("Loading lists…")
            if self.isVisible():
                self.refresh()

    def set_visible(self, visible: bool) -> None:
        if visible:
            self.refresh()

    def refresh(self) -> None:
        self._load(self._selected_id())

    def data_changed(self, areas: frozenset[str]) -> None:
        if "artwork" in areas:
            self.table.clear_art()
        if areas & {"lists", "catalog", "progress", "artwork"}:
            self.refresh()

    def _selected_id(self) -> int | None:
        return self.selector.currentData()

    def _invalidate(self) -> None:
        self._revision += 1
        if self._read is not None:
            self._read.cancel()
            self._read = None

    def _load(self, preferred: int | None) -> None:
        self._invalidate()
        self.retry.hide()
        display = self._display
        if display.account is None:
            self._set_status("Choose an account in Settings to see your lists.")
            return
        revision = self._revision
        account_id = display.account.id
        foundation = self._foundation
        if not self.table.rows.rows:
            self._set_status("Loading lists…")

        def work(token: Cancellation) -> ListResult:
            token.check()
            definitions = foundation.lists.definitions(account_id)
            selected = next((item for item in definitions if item.id == preferred), None)
            if selected is None:
                selected = next((item for item in definitions if not item.blocked),
                                definitions[0] if definitions else None)
            token.check()
            with foundation.database.transaction():
                rows = foundation.lists.games(account_id, selected.id) if selected else ()
                consoles = {console.id: console.name for console in foundation.catalog.consoles()}
            return ListResult(definitions, selected, rows, consoles)

        def success(result: ListResult) -> None:
            if revision != self._revision:
                return
            selected = result.selected
            self.selector.blockSignals(True)
            self.selector.clear()
            for definition in result.definitions:
                self.selector.addItem(definition.name, definition.id)
                self.selector.setItemData(self.selector.count() - 1, definition.blocked,
                                          self._blocked_role())
            self.selector.setCurrentIndex(self.selector.findData(selected.id) if selected else -1)
            self.selector.blockSignals(False)
            selected_id = selected.id if selected else None
            self.table.rows.action = ("Unblock this game" if selected and selected.blocked
                                      else "Remove from this list")
            self.table.replace(result.rows, result.consoles, retain=self._shown_id == selected_id)
            self._shown_id = selected_id
            if selected is None:
                self._set_status("No lists exist yet. Choose New List to create one.")
            elif not result.rows:
                self._set_status("Nothing is in this list yet.")
            elif selected.blocked:
                self._set_status("Use the minus button to unblock a game. The built-in list cannot be renamed or deleted.")
            else:
                self._set_status("")
            self._update_controls()

        def failure(error: TrackerError) -> None:
            if revision == self._revision:
                message = redactor.redact(str(error))
                self._set_status(f"Could not refresh lists. {message}")
                self.retry.show()
                self._update_controls()

        self._read = self._shell.submit(work, success, failure, display=display)

    @staticmethod
    def _blocked_role() -> int:
        return Qt.ItemDataRole.UserRole + 1

    def _selection_changed(self) -> None:
        self._update_controls()
        self.refresh()

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _update_controls(self) -> None:
        has_account = self._display.account is not None
        self.settings.setVisible(not has_account)
        selected = self._selected_id()
        self.selector.setEnabled(has_account and self.selector.count() > 0 and not self._pending)
        editable = has_account and selected is not None and not self._pending
        custom = editable and not self.selector.currentData(self._blocked_role())
        self.rename.setEnabled(custom)
        self.delete.setEnabled(custom)
        self.new.setEnabled(not self._pending)
        self.table.setEnabled(editable and selected == self._shown_id)

    def _create(self) -> None:
        display = self._display
        if display.account is None:
            QMessageBox.warning(self, "New List", "Sign in and choose an account before creating a list.")
            return
        name, accepted = QInputDialog.getText(self, "New List", "List name")
        if accepted and name.strip() and display == self._display:
            self._mutate("New List", partial(self._foundation.lists.create, display.account.id, name))

    def _rename(self) -> None:
        display = self._display
        list_id = self._selected_id()
        if display.account is None or list_id is None or not self.rename.isEnabled():
            return
        name, accepted = QInputDialog.getText(self, "Rename list", "List name",
                                              text=self.selector.currentText())
        if accepted and display == self._display:
            self._mutate("Rename list",
                         partial(self._foundation.lists.rename, display.account.id, list_id, name),
                         preferred=list_id)

    def _delete(self) -> None:
        display = self._display
        list_id = self._selected_id()
        if display.account is None or list_id is None or not self.delete.isEnabled():
            return
        answer = QMessageBox.question(
            self, "Delete list",
            f"Delete “{self.selector.currentText()}” and its memberships? "
            "Your games, ROM files and account will remain.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes and display == self._display:
            self._mutate("Delete list", partial(self._foundation.lists.delete, display.account.id, list_id))

    def _remove(self, game_id: int) -> None:
        account = self._display.account
        list_id = self._selected_id()
        if account is None or list_id is None or self._pending or list_id != self._shown_id:
            return
        self._mutate(self.table.rows.action,
                     partial(self._foundation.lists.remove, account.id, list_id, game_id),
                     preferred=list_id)

    def _mutate(self, title: str, operation: Callable[[], GameList | None], *,
                preferred: int | None = None) -> None:
        self._pending = True
        self._update_controls()

        def work(token: Cancellation) -> GameList | None:
            token.check()
            return operation()

        def success(result: GameList | None) -> None:
            self._pending = False
            self._update_controls()
            self._shell.notify_changes(frozenset({"lists"}))
            self._load(result.id if result is not None else preferred)

        def failure(error: TrackerError) -> None:
            self._pending = False
            self._update_controls()
            QMessageBox.warning(self, title, redactor.redact(str(error)))

        self._shell.submit(work, success, failure, display=self._display)


def create_lists(services: Services, shell: ShellPort) -> Page:
    return ListsPage(services, shell)
