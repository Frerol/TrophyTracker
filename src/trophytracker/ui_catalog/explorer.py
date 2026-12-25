"""Account-scoped catalog browsing and coordinated synchronization."""
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox, QProgressBar, QVBoxLayout, QWidget

from ..diagnostics import redactor
from ..domain import CatalogFilter, CatalogRow, Console, GameList, GameType
from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation, JobContext, JobHandle, JobSnapshot, JobState
from ..sync import SyncSummary
from ..ui_shell.components import Button, FlowLayout, label, search_field
from ..ui_shell.ports import Display, Page, Services, ShellPort
from .filters import checklist, median_popup
from .table import GameTable

_TYPES = (GameType.RETAIL, GameType.HOMEBREW, GameType.HACK, GameType.DEMO, GameType.PROTOTYPE)
_NAMES = ("Sync Profile, Systems and Events", "Sync Median Times", "Sync ROM Hashes")
_ALL_CONSOLES = "Fetch All Console Lists"
_SELECTED_CONSOLES = "Fetch Selected Console Lists"
_AREAS = frozenset({"catalog", "lists", "progress", "roms", "artwork"})


@dataclass(frozen=True, slots=True)
class SearchResult:
    rows: tuple[CatalogRow, ...]
    total: int
    consoles: tuple[Console, ...]
    lists: tuple[GameList, ...]
    coverage: frozenset[int]
    registry: tuple[int, ...]


class Explorer(Page):
    query_changed = Signal(str)

    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._foundation = services.foundation
        self._sync = services.sync
        self._shell = shell
        self._display = Display(None, -1)
        self._revision = 0
        self._read: Cancellation | None = None
        self._menu_read: Cancellation | None = None
        self._menu_revision = 0
        self._menu: QMenu | None = None
        self._consoles: tuple[Console, ...] = ()
        self._lists: tuple[GameList, ...] = ()
        self._console_ids: tuple[int, ...] = ()
        self._types: tuple[GameType, ...] = ()
        self._list_ids: tuple[int, ...] = ()
        self._minutes: int | None = None
        self._loaded = False
        self._owned: JobHandle[SyncSummary | tuple[int, ...]] | None = None
        self._registry: tuple[int, ...] = ()
        self._missing_lists: tuple[int, ...] = ()
        self._visible = False
        self._highest = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = search_field("Search catalog titles")
        layout.addWidget(self.search)
        self.search.textChanged.connect(self._query_edited)
        self.search.returnPressed.connect(lambda: self.reload(immediate=True))
        self._debounce = QTimer(self, singleShot=True, interval=150)
        self._debounce.timeout.connect(self._query)

        filters = QWidget()
        filter_layout = FlowLayout(filters)
        layout.addWidget(filters)
        self.console = Button("All Consoles", variant="chip")
        self.type = Button("Type: All", variant="chip")
        self.median = Button("Median Time", variant="chip")
        self.installed = Button("Installed", variant="chip")
        self.lists = Button("Lists", variant="chip")
        self.console.setAccessibleDescription("Filter by console")
        self.type.setAccessibleDescription("Filter by game type")
        self.console.clicked.connect(self._console_popup)
        self.type.clicked.connect(self._type_popup)
        self.median.clicked.connect(self._median_popup)
        self.installed.clicked.connect(self._filter_changed)
        self.lists.clicked.connect(self._list_popup)
        reset = Button("Reset", compact=True)
        reset.setAccessibleName("Reset catalog filters")
        reset.clicked.connect(self._reset_filters)
        for button in (self.console, self.type, self.median, self.installed, self.lists, reset):
            filter_layout.addWidget(button)

        strip = QWidget()
        sync_layout = FlowLayout(strip)
        layout.addWidget(strip)
        self._sync_buttons = tuple(
            Button(name, variant="primary" if index == 0 else "secondary", compact=True)
            for index, name in enumerate(_NAMES)
        )
        for button, action in zip(self._sync_buttons, (self._combined, self._medians, self._hashes)):
            button.clicked.connect(action)
            sync_layout.addWidget(button)
        self._all_consoles = Button(_ALL_CONSOLES, compact=True)
        self._all_consoles.setToolTip("One Web API request per console. An uncached console registry needs one lookup first.")
        self._all_consoles.clicked.connect(self._fetch_all)
        sync_layout.addWidget(self._all_consoles)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(280)
        self.progress.setAccessibleName("Catalog synchronization progress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        sync_layout.addWidget(self.progress)
        self.cancel = Button("Cancel sync", compact=True)
        self.cancel.hide()
        self.cancel.clicked.connect(self._cancel)
        sync_layout.addWidget(self.cancel)
        self.status = label("")
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)

        self.count = label("0 of 0 games")
        self.count.setWordWrap(True)
        results = QWidget()
        result_layout = FlowLayout(results)
        result_layout.addWidget(self.count)
        self._fetch_missing = Button("Fetch Game Lists", compact=True)
        self._fetch_missing.clicked.connect(self._fetch_selected)
        self._fetch_missing.hide()
        result_layout.addWidget(self._fetch_missing)
        details = Button("View achievements", compact=True)
        details.setEnabled(False)
        result_layout.addWidget(details)
        layout.addWidget(results)
        self.table = GameTable(True, services, shell)
        self.table.setMinimumHeight(180)
        self.table.action_requested.connect(self._open_actions)
        details.clicked.connect(self.table.open_selected)
        self.table.selectionModel().selectionChanged.connect(
            lambda: details.setEnabled(self.table.selectionModel().hasSelection()))
        self.table.rows.modelReset.connect(lambda: details.setEnabled(False))
        layout.addWidget(self.table, 1)
        self._enable_sync()

    def set_display(self, display: Display) -> None:
        if display == self._display:
            return
        self._display = display
        self._invalidate_query()
        self._close_popups()
        self._consoles = ()
        self._lists = ()
        self._console_ids = ()
        self._list_ids = ()
        self._loaded = False
        self.table.set_display(display)
        self.table.replace((), {}, retain=False)
        self.count.setText("0 of 0 games")
        if self._owned is None:
            self._set_status("")
        self._enable_sync()
        self._update_labels()
        if self.isVisible():
            self.reload(immediate=True)

    def set_visible(self, visible: bool) -> None:
        was_visible, self._visible = self._visible, visible
        if visible and not was_visible:
            self.reload(immediate=True)
        elif not visible:
            self._invalidate_query()
            self._close_popups()

    def reset_root(self) -> None:
        self.set_query("")
        self._reset_filters()

    def refresh(self) -> None:
        self.reload(immediate=True)

    def data_changed(self, areas: frozenset[str]) -> None:
        if "artwork" in areas:
            self.table.clear_art()
        if areas & _AREAS:
            self.refresh()

    def set_query(self, text: str) -> None:
        self.search.setText(text)

    def _query_edited(self, text: str) -> None:
        self.reload()
        self.query_changed.emit(text)

    def _invalidate_query(self) -> None:
        self._revision += 1
        self._missing_lists = ()
        self._fetch_missing.hide()
        self._debounce.stop()
        if self._read is not None:
            self._read.cancel()
            self._read = None

    def reload(self, *, immediate: bool = False) -> None:
        self._invalidate_query()
        self._close_menu()
        if immediate:
            self._query()
        else:
            self._debounce.start()

    def _query(self) -> None:
        display = self._display
        if display.account is None:
            self.count.setText("0 of 0 games")
            return
        account_id = display.account.id
        revision = self._revision
        foundation = self._foundation
        criteria = CatalogFilter(
            text=self.search.text(), installed_only=self.installed.isChecked(),
            max_median_seconds=self._minutes * 60 if self._minutes is not None else None,
            explorer=True, console_ids=self._console_ids, game_types=self._types, list_ids=self._list_ids,
        )
        if not self._loaded:
            self.count.setText("Loading catalog…")

        def work(token: Cancellation) -> SearchResult:
            token.check()
            definitions = tuple(item for item in foundation.lists.definitions(account_id) if not item.blocked)
            valid_lists = {item.id for item in definitions}
            filters = replace(criteria, list_ids=tuple(i for i in criteria.list_ids if i in valid_lists))
            token.check()
            with foundation.database.transaction():
                rows = foundation.catalog.search(account_id, filters)
                total = foundation.catalog.total()
                consoles = foundation.catalog.configurable_consoles()
                coverage = foundation.catalog.list_coverage()
                registry = foundation.catalog.registry_ids()
            return SearchResult(rows, total, consoles, definitions, coverage, registry)

        def success(result: SearchResult) -> None:
            if revision != self._revision:
                return
            self._loaded = True
            self._consoles, self._lists = result.consoles, result.lists
            self._registry = result.registry
            console_names = {item.id: item.name for item in result.consoles}
            self._list_ids = tuple(item.id for item in result.lists if item.id in self._list_ids)
            console_ids = tuple(key for key in self._console_ids if key in console_names)
            if console_ids != self._console_ids:
                self._console_ids = console_ids
                self._filter_changed()
                return
            self._update_labels()
            self.table.replace(result.rows, console_names)
            self._missing_lists = tuple(key for key in self._console_ids if key not in result.coverage)
            counts = f"{len(result.rows):,} of {result.total:,} games"
            if not result.registry:
                counts += " in local catalog · Coverage unknown"
            elif not set(result.registry).difference({101, 102}) <= result.coverage:
                counts += " in local catalog · Partial catalog"
            if self._missing_lists:
                missing = ", ".join(console_names[key] for key in self._missing_lists)
                counts += f" · Game lists not fetched for {missing}"
            self.count.setText(counts)
            self._fetch_missing.setVisible(bool(self._missing_lists))
            self._enable_sync()

        def failure(error: TrackerError) -> None:
            if revision == self._revision:
                self.count.setText("Could not refresh catalog. Change the search or press Enter to retry.")
                self.count.setToolTip(redactor.redact(str(error)))

        self.count.setToolTip("")
        self._read = self._shell.submit(work, success, failure, display=display)

    def _console_popup(self) -> None:
        self.console.setChecked(bool(self._console_ids))
        options = tuple((console.id, console.name) for console in self._consoles)
        checklist(self.console, "Console filter", options, self._console_ids,
                  self._set_consoles, all_text="All Consoles")

    def _type_popup(self) -> None:
        self.type.setChecked(bool(self._types))
        checklist(self.type, "Game type filter", tuple((kind, kind.value) for kind in _TYPES),
                  self._types, self._set_types, all_text="All")

    def _median_popup(self) -> None:
        self.median.setChecked(self._minutes is not None)
        median_popup(self.median, self._minutes, self._set_minutes)

    def _list_popup(self) -> None:
        self.lists.setChecked(bool(self._list_ids))
        checklist(self.lists, "List filter", tuple((item.id, item.name) for item in self._lists),
                  self._list_ids, self._set_lists)

    def _set_consoles(self, values: tuple[int, ...]) -> None:
        self._console_ids = values
        self._filter_changed()

    def _set_types(self, values: tuple[GameType, ...]) -> None:
        self._types = values
        self._filter_changed()

    def _set_lists(self, values: tuple[int, ...]) -> None:
        self._list_ids = values
        self._filter_changed()

    def _set_minutes(self, value: int | None) -> None:
        self._minutes = value
        self._filter_changed()

    def _reset_filters(self) -> None:
        self._console_ids = ()
        self._types = ()
        self._list_ids = ()
        self._minutes = None
        self.installed.setChecked(False)
        self._filter_changed()

    def _filter_changed(self) -> None:
        self._update_labels()
        self.reload(immediate=True)

    def _update_labels(self) -> None:
        names = [item.name for item in self._consoles if item.id in self._console_ids]
        self.console.setText(names[0] if len(names) == 1 else f"{len(names)} consoles" if names else "All Consoles")
        self.type.setText(self._types[0].value if len(self._types) == 1 else
                          f"{len(self._types)} types" if self._types else "Type: All")
        self.median.setText(f"Median Time: {self._minutes} min" if self._minutes else "Median Time")
        self.installed.setText("Installed: Yes" if self.installed.isChecked() else "Installed")
        self.lists.setText(f"Lists: {len(self._list_ids)}" if self._list_ids else "Lists")
        self.console.setChecked(bool(self._console_ids))
        self.type.setChecked(bool(self._types))
        self.median.setChecked(self._minutes is not None)
        self.lists.setChecked(bool(self._list_ids))

    def _close_popups(self) -> None:
        self._close_menu()
        for button in (self.console, self.type, self.median, self.lists):
            for dialog in button.findChildren(QDialog):
                dialog.close()

    def _close_menu(self) -> None:
        self._menu_revision += 1
        if self._menu_read is not None:
            self._menu_read.cancel()
            self._menu_read = None
        if self._menu is not None:
            self._menu.close()
            self._menu = None

    def _open_actions(self, game_id: int) -> None:
        display = self._display
        if display.account is None:
            return
        self._close_menu()
        revision = self._menu_revision
        account_id = display.account.id
        repository = self._foundation.lists

        def work(token: Cancellation) -> tuple[tuple[GameList, ...], tuple[int, ...]]:
            token.check()
            definitions = repository.definitions(account_id)
            token.check()
            return definitions, repository.memberships(account_id, game_id)

        def apply(result: tuple[tuple[GameList, ...], tuple[int, ...]]) -> None:
            position = self.table.rows.positions.get(game_id)
            if revision != self._menu_revision or position is None or not self.table.isVisible():
                return
            menu = QMenu(self.table)
            menu.setAccessibleName("Add to list or block game")
            definitions, memberships = result
            for definition in definitions:
                if definition.blocked:
                    continue
                action = menu.addAction(definition.name.replace("&", "&&"))
                action.setCheckable(True)
                action.setChecked(definition.id in memberships)
                action.triggered.connect(partial(self._add, display, game_id, definition.id))
            if not menu.isEmpty():
                menu.addSeparator()
            menu.addAction("Block", partial(self._add, display, game_id, None))
            menu.aboutToHide.connect(self._menu_hidden)
            self._menu = menu
            index = self.table.rows.index(position, self.table.rows.columnCount() - 1)
            rect = self.table.visualRect(index)
            menu.popup(self.table.viewport().mapToGlobal(rect.bottomLeft()))

        def failed(error: TrackerError) -> None:
            if revision == self._menu_revision:
                self._warn("Game lists", error)

        self._menu_read = self._shell.submit(work, apply, failed, display=display)

    def _menu_hidden(self) -> None:
        menu = self._menu
        self._menu = None
        if menu is not None:
            menu.deleteLater()
        if self.table.isVisible():
            self.table.setFocus()

    def _add(self, display: Display, game_id: int, list_id: int | None, checked: bool = False) -> None:
        if display != self._display or display.account is None:
            return
        account_id = display.account.id
        repository = self._foundation.lists

        def work(token: Cancellation) -> None:
            token.check()
            target = list_id if list_id is not None else repository.blocked(account_id).id
            repository.add(account_id, target, game_id)

        def done(_: None) -> None:
            self.reload(immediate=True)
            self._shell.notify_changes(frozenset({"lists"}))

        self._shell.submit(work, done, lambda error: self._warn("Game lists", error), display=display)

    def _warn(self, title: str, error: TrackerError) -> None:
        QMessageBox.warning(self, title, redactor.redact(str(error)))

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _enable_sync(self) -> None:
        for button in (*self._sync_buttons, self._all_consoles, self._fetch_missing):
            button.setEnabled(self._display.account is not None and self._owned is None)
        if self._display.account is None and self._owned is None:
            self._set_status("Choose an account to browse and synchronize the catalog.")

    def _combined(self) -> None:
        self._start(_NAMES[0], self._sync.combined)

    def _fetch_selected(self) -> None:
        if self._missing_lists:
            self._start(_SELECTED_CONSOLES, partial(self._sync.fetch_catalog, console_ids=self._missing_lists))

    def _fetch_all(self) -> None:
        if self._display.account is None or self._owned is not None or self._warn_busy():
            return
        if self._registry:
            self._confirm_full_catalog(self._registry)
        else:
            self._start("Fetch Console Registry", self._sync.refresh_registry)

    def _confirm_full_catalog(self, consoles: tuple[int, ...]) -> None:
        self._registry = consoles
        if not consoles:
            self._set_status("RetroAchievements did not return any consoles.")
            return
        display = self._display
        answer = QMessageBox.question(
            self, _ALL_CONSOLES,
            f"Fetch lists and ROM hashes for all {len(consoles):,} consoles? "
            f"This makes {len(consoles):,} Web API requests before any retries.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes and display == self._display:
            self._start(_ALL_CONSOLES, partial(self._sync.fetch_catalog, console_ids=consoles))

    def _medians(self) -> None:
        self._start(_NAMES[1], self._sync.medians)

    def _hashes(self) -> None:
        display = self._display
        if self._owned is not None or display.account is None or self._warn_busy():
            return
        answer = QMessageBox.question(
            self, "Sync ROM Hashes",
            "Fetch achievement definitions and median times as well as ROM hashes?\n\n"
            "No fetches hashes only, one request per game. Consoles with local ROMs are fetched first "
            "(about 45 minutes for those consoles and 1 hour 40 minutes for the whole catalog). "
            "Yes uses detailed mode, up to three requests per game and about 4 hours. "
            "A later run resumes eligible work.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        if answer in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No) and display == self._display:
            self._start(_NAMES[2], partial(self._sync.hashes, expanded=answer == QMessageBox.StandardButton.Yes))

    def _warn_busy(self) -> bool:
        active = self._foundation.jobs.active()
        if active is None:
            return False
        QMessageBox.warning(self, "Synchronization busy", f"{active.name} is already running.")
        return True

    def _start(self, name: str, work: Callable[[JobContext], SyncSummary | tuple[int, ...]]) -> None:
        display = self._display
        if self._owned is not None or display.account is None:
            return

        def success(result: SyncSummary | tuple[int, ...]) -> None:
            if isinstance(result, tuple):
                if self._visible:
                    self._confirm_full_catalog(result)
                return
            if name == _NAMES[0]:
                message = "Profile, systems and events synchronized."
            elif name in (_ALL_CONSOLES, _SELECTED_CONSOLES):
                message = f"Fetched game lists and hashes for {result.consoles:,} consoles."
            elif name == _NAMES[1]:
                if result.values:
                    message = f"{result.values:,} games received median times."
                elif result.games:
                    message = "No new published median times were received."
                else:
                    message = "All available median times are already up to date."
            else:
                message = f"{result.values:,} games received hashes. Previously unmatched ROMs were rechecked."
            if result.notice:
                message += f" {result.notice}"
            elif result.failures:
                message += f" {result.failures:,} requests failed. Run again to retry."
            self._set_status(message)
            if name in _NAMES[1:] and self.isVisible():
                QMessageBox.information(self, name, message)

        def failure(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                self._set_status(redactor.redact(str(error)))
                if self.isVisible():
                    self._warn(name, error)

        try:
            self._owned = self._shell.coordinate(name, work, success, failure, display=display)
        except TrackerError as error:
            self._warn(name, error)
            return
        self._highest = 0
        self.progress.setValue(0)
        self.progress.setFormat("Starting… %p%")
        self.progress.show()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self._set_status(f"{name} is running.")
        self._enable_sync()

    def _cancel(self) -> None:
        if self._owned is not None:
            self._owned.cancel()
            self.cancel.setEnabled(False)
            self._set_status("Cancelling synchronization…")

    def job_changed(self, snapshot: JobSnapshot) -> None:
        if self._owned is None or snapshot.id != self._owned.id:
            return
        if snapshot.state is JobState.RUNNING:
            if snapshot.progress is None:
                return
            progress = snapshot.progress
            fraction = progress.completed / progress.total if progress.total else 0
            phase_percent = round(100 * min(1, max(0, fraction)))
            phases = ("Catalog", "Profile", "Events")
            value = phase_percent
            text = progress.phase
            if progress.total is not None:
                text += f" {progress.completed:,}/{progress.total:,}"
            if snapshot.name == _NAMES[0] and progress.phase in phases:
                value = round((phases.index(progress.phase) * 100 + phase_percent) / len(phases))
                text += f" ({phase_percent}% phase)"
            self._highest = max(self._highest, value)
            self.progress.setValue(self._highest)
            self.progress.setFormat(f"{text} · %p%")
            self.progress.setAccessibleDescription(text)
            self._set_status(progress.detail or f"{snapshot.name} is running.")
            return
        self._owned = None
        self.cancel.hide()
        self.progress.hide()
        if snapshot.state is JobState.SUCCEEDED:
            self.progress.setValue(100)
            self.progress.setFormat("Finished · %p%")
            self._set_status(f"{snapshot.name} finished.")
        elif snapshot.state is JobState.CANCELLED:
            self.progress.setFormat("Cancelled · %p%")
            self._set_status("Synchronization cancelled. Saved updates are available.")
        else:
            self.progress.setFormat("Failed · %p%")
            self._set_status(f"{snapshot.name} failed.")
        self._enable_sync()
        areas = {"catalog"}
        if self._display.account is not None and self._display.account.id == snapshot.account_id:
            areas.update({"progress", "roms", "events"})
        if self._visible:
            self.refresh()
        self._shell.notify_changes(frozenset(areas))


def create_explorer(services: Services, shell: ShellPort) -> Explorer:
    return Explorer(services, shell)
