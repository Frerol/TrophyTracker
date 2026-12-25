"""Library page: virtualized covers, scanning, matching and hash recovery."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog,
    QMenu, QMessageBox, QStackedWidget, QTextBrowser, QVBoxLayout,
    QWidget,
)

from ..console_names import console_name as readable_console_name
from ..artwork import ArtRequest
from ..domain import CatalogFilter, Game, LibraryEntry, LibraryStatus, RomCopy
from ..errors import BusyError, Cancelled, TrackerError, ValidationError
from ..jobs import Cancellation, JobSnapshot, JobState
from ..library import ScanResult, suggest_title
from ..roms import rom_title
from ..ui_shell.components import (
    Button, FlowLayout, Message, Panel, StatusLabel, label, pill_combo, search_field,
)
from ..ui_shell.ports import Display, GameRoute, Page, Services, ShellPort
from ..ui_shell.theme import CARD_GAP, PAGE_MARGINS
from .covers import COVER_SIZE, CoverCache, image_from_artwork
from .folders import create_folders_dialog
from .formatting import (
    details_sections, details_text, indexed_count_text, scan_summary,
    verify_summary,
)
from .grid import CoverGrid
from .help import CardHelpDialog, folder_text, unrecognized_text
from .match import MatchDialog
from .states import (
    CardState, EntryKey, LibraryFilter, card_state, entry_key, in_filter, title_keys, unavailable_copies,
)

if TYPE_CHECKING:
    from ..sync import SyncSummary

_UNSET = object()


@dataclass(frozen=True, slots=True)
class _LibrarySnapshot:
    account_id: int
    base_entries: tuple[LibraryEntry, ...]
    entries: tuple[LibraryEntry, ...]
    total_files: int
    folders: tuple[object, ...]
    console_names: dict[int, str]
    configured_consoles: frozenset[int]
    missing_hash_consoles: tuple[int, ...]
    unavailable: dict[int, Path]
    states: dict[EntryKey, CardState]


class LibraryPage(Page):
    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._display = shell.display()
        self._account_id: object = _UNSET
        self._loaded_account_id: int | None = None
        self._has_data = False
        self._load_seq = 0
        self._query = ""
        self._status = LibraryFilter.ALL
        self._system_id: int | None = None
        self._entries: tuple[LibraryEntry, ...] = ()
        self._base_entries: tuple[LibraryEntry, ...] = ()
        self._total_files = 0
        self._folders: tuple[object, ...] = ()
        self._console_names: dict[int, str] = {}
        self._configured_consoles: frozenset[int] = frozenset()
        self._missing_hash_consoles: tuple[int, ...] = ()
        # None means that the folders have to be checked again.
        self._unavailable: dict[int, Path] | None = None
        self._states: dict[EntryKey, CardState] = {}
        self._snapshot: _LibrarySnapshot | None = None
        self._summary_result: ScanResult | None = None
        self._summary_kind: str | None = None
        self._job_id: int | None = None
        self._job_kind: str | None = None
        self._job_name: str | None = None
        self._job_handle = None
        self._job_display: Display | None = None
        self._job_cancelable = True
        self._cancelling = False
        self._attempted_auto_hashes: set[tuple[int, int]] = set()
        self._pending_progress_text: str | None = None
        self._last_progress_paint = 0.0
        self._match_dialog: MatchDialog | None = None
        self._folders_dialog: QDialog | None = None
        self._details_dialog: QDialog | None = None
        self._help_dialog: CardHelpDialog | None = None
        self._context_menu: QMenu | None = None
        self._visible = False
        self._covers = CoverCache()

        self.setProperty("role", "page")
        self._build_ui()
        self._progress_timer = QTimer(self, singleShot=True, interval=50)
        self._progress_timer.timeout.connect(self._flush_progress_text)
        self.set_display(self._display)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*PAGE_MARGINS)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        self.title_label = label("Library", "title")
        heading.addWidget(self.title_label)
        self.count_label = label("", "secondary")
        self.count_label.setAccessibleName("Indexed ROM count")
        self.count_label.setMinimumWidth(90)
        heading.addWidget(self.count_label)
        header.addLayout(heading)
        header.addStretch(1)
        self.folders_button = Button("Folders")
        self.folders_button.clicked.connect(self.open_folders)
        header.addWidget(self.folders_button)
        self.scan_button = Button("Scan")
        self.scan_button.setAccessibleName("Scan")
        self.scan_menu = QMenu(self.scan_button)
        self.scan_menu.setToolTipsVisible(True)
        self.scan_all_action = QAction("Scan all folders", self)
        self.scan_all_action.triggered.connect(lambda *_: self._scan_all())
        self.verify_action = QAction("Verify hashes", self)
        self.verify_action.setToolTip(
            "Recompute hashes with the current hasher and re-match indexed ROMs.")
        self.verify_action.triggered.connect(lambda *_: self._verify_hashes())
        self.scan_file_action = QAction("Scan a ROM file", self)
        self.scan_file_action.triggered.connect(lambda *_: self._scan_rom_file())
        self.scan_menu.addAction(self.scan_all_action)
        self.scan_menu.addAction(self.verify_action)
        self.scan_menu.addSeparator()
        self.scan_menu.addAction(self.scan_file_action)
        self.scan_button.setMenu(self.scan_menu)
        header.addWidget(self.scan_button)
        outer.addLayout(header)

        self.toolbar = QWidget()
        toolbar_layout = FlowLayout(self.toolbar, spacing=8)
        self.search = search_field("Search library")
        self.search.setFixedWidth(200)
        self.search.textChanged.connect(self._search_changed)
        toolbar_layout.addWidget(self.search)
        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.chips: dict[LibraryFilter, Button] = {}
        for status, text in (
            (LibraryFilter.ALL, "All"),
            (LibraryFilter.IN_PROGRESS, "In progress"),
            (LibraryFilter.MASTERED, "Mastered"),
            (LibraryFilter.NO_ACHIEVEMENTS, "No achievements"),
            (LibraryFilter.PROBLEMS, "With problems"),
        ):
            chip = Button(text, variant="chip")
            chip.setAccessibleName(f"Filter {text}")
            chip.clicked.connect(lambda checked=False, value=status: self._set_status(value))
            self.filter_group.addButton(chip)
            self.chips[status] = chip
            toolbar_layout.addWidget(chip)
        self.chips[LibraryFilter.ALL].setChecked(True)
        self.system_combo = pill_combo("System")
        self.system_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.system_combo.setMaximumWidth(164)
        self.system_combo.addItem("All systems", None)
        self.system_combo.currentIndexChanged.connect(self._system_changed)
        toolbar_layout.addWidget(self.system_combo)
        outer.addWidget(self.toolbar)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.status_label = StatusLabel("Library status")
        status_row.addWidget(self.status_label, 1)
        self.cancel_button = Button("Cancel", compact=True)
        self.cancel_button.clicked.connect(self._cancel_job)
        self.cancel_button.hide()
        status_row.addWidget(self.cancel_button)
        outer.addLayout(status_row)

        self.summary_panel = Panel()
        summary_layout = QHBoxLayout(self.summary_panel)
        summary_layout.setContentsMargins(12, 8, 12, 8)
        self.summary_label = label("", "secondary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setAccessibleName("Library summary")
        summary_layout.addWidget(self.summary_label, 1)
        self.details_button = Button("Details", compact=True)
        self.details_button.clicked.connect(self._show_details)
        self.details_button.hide()
        summary_layout.addWidget(self.details_button)
        self.summary_panel.hide()
        outer.addWidget(self.summary_panel)

        self.hint_panel = Message("", "", icon="?")
        self.hint_label = self.hint_panel.body
        self.hint_label.setAccessibleName("Unmatched ROM help")
        self.fetch_hashes_button = Button("Fetch catalog hashes", compact=True)
        self.fetch_hashes_button.clicked.connect(self._manual_hash_fetch)
        self.hint_panel.add_action(self.fetch_hashes_button)
        self.hint_panel.hide()
        outer.addWidget(self.hint_panel)

        self.content_stack = QStackedWidget()
        self.empty_panel = QWidget()
        empty_layout = QVBoxLayout(self.empty_panel)
        empty_layout.setContentsMargins(24, 24, 24, 24)
        empty_layout.addStretch(1)
        self.empty_message = Message("", "", icon="i")
        self.empty_message.setFixedWidth(480)
        self.empty_label = self.empty_message.body
        self.empty_label.setAccessibleName("Library state")
        self.empty_action = Button("Add a folder", variant="primary")
        self.empty_action.clicked.connect(self.open_folders)
        self.clear_filters_button = Button("Clear search and filters")
        self.clear_filters_button.clicked.connect(self.reset_root)
        self.empty_message.add_action(self.empty_action)
        self.empty_message.add_action(self.clear_filters_button)
        empty_layout.addWidget(self.empty_message, alignment=Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addStretch(2)
        self.grid = CoverGrid(self._covers)
        self.grid.cover_requested.connect(self._request_cover)
        self.grid.activated.connect(self._activate_index)
        self.grid.play_requested.connect(self._play_index)
        self.grid.help_requested.connect(self._show_help)
        self.grid.context_requested.connect(self._show_context_menu)
        self.content_stack.addWidget(self.empty_panel)
        self.content_stack.addWidget(self.grid)
        outer.addWidget(self.content_stack, 1)

        self.footer_note = label(
            "Scanning indexes existing files in place and does not move or download ROMs. "
            "ROM files are never deleted.",
            "caption",
        )
        self.footer_note.setWordWrap(True)
        outer.addWidget(self.footer_note)

    # ------------------------------------------------------------- page API
    def set_display(self, display: Display) -> None:
        new_id = display.account.id if display.account is not None else None
        previous = self._account_id
        self._display = display
        if previous is _UNSET or new_id != previous:
            self._account_id = new_id
            self._reset_for_account(new_id)

    def refresh(self) -> None:
        if self._display.account is None:
            self._load_seq += 1
            self._show_no_account_state()
            return
        self._unavailable = None
        # Decoded UI covers may be stale after hidden-page file or cover changes.
        # The artwork service keeps its own bounded decoded cache, so clearing this
        # one only forces a cheap re-decode for visible cards.
        self._covers.clear()
        self._request_reload(preserve_scroll=True)

    def set_visible(self, visible: bool) -> None:
        self._visible = visible

    def reset_root(self) -> None:
        if self._display.account is None:
            return
        self._query = ""
        self._status = LibraryFilter.ALL
        self._system_id = None
        self._set_controls_from_filters()
        blocker = QSignalBlocker(self.system_combo)
        try:
            self.system_combo.setCurrentIndex(max(0, self.system_combo.findData(None)))
        finally:
            del blocker
        self._request_reload(preserve_scroll=False)

    def job_changed(self, snapshot: JobSnapshot) -> None:
        if snapshot.id != self._job_id:
            return
        if snapshot.state is JobState.RUNNING:
            if not self._cancelling:
                self._handle_progress(snapshot)
            return
        kind = self._job_kind
        account_matches = (
            self._display.account is not None
            and snapshot.account_id == self._display.account.id
        )
        self._clear_job_ui()
        if snapshot.state is JobState.CANCELLED:
            self.status_label.setText(self._cancelled_text(kind))
        elif snapshot.state is JobState.FAILED and not account_matches:
            self.status_label.setText("")
        elif snapshot.state is JobState.SUCCEEDED and not account_matches:
            self.status_label.setText("")

    def data_changed(self, areas: frozenset[str]) -> None:
        if "artwork" in areas:
            self._covers.clear()
            self.grid.viewport().update()
        if areas.intersection({"accounts", "roms", "progress", "catalog", "lists",
                               "emulators", "artwork"}):
            if self._display.account is None:
                self._show_no_account_state()
            else:
                self._unavailable = None
                self._request_reload(preserve_scroll=True)

    # ------------------------------------------------------- account state
    def _reset_for_account(self, account_id: int | None) -> None:
        self._load_seq += 1
        self._query = ""
        self._status = LibraryFilter.ALL
        self._system_id = None
        self._set_controls_from_filters()
        self._clear_data()
        self._clear_summary()
        if self._match_dialog is not None:
            self._match_dialog.reject()
            self._match_dialog = None
        if self._job_id is None:
            self.status_label.setText("")
        if account_id is None:
            self._show_no_account_state()
        else:
            self.count_label.setText("Loading library…")
            self._show_empty("Loading library…")
            self._update_header_buttons()

    def _clear_data(self) -> None:
        self._entries = ()
        self._base_entries = ()
        self._total_files = 0
        self._folders = ()
        self._console_names = {}
        self._configured_consoles = frozenset()
        self._missing_hash_consoles = ()
        self._unavailable = None
        self._states = {}
        self._snapshot = None
        self._has_data = False
        self._loaded_account_id = None
        self._covers.clear()
        self.grid.set_data((), {}, frozenset(), preserve_scroll=False)
        self._hint_panel_clear()
        blocker = QSignalBlocker(self.system_combo)
        try:
            self.system_combo.clear()
            self.system_combo.addItem("All systems", None)
            self.system_combo.setCurrentIndex(0)
        finally:
            del blocker

    def _show_no_account_state(self) -> None:
        self.count_label.setText("No account selected")
        self._show_empty("Choose an account in the sidebar to see its library.")
        self._hint_panel_clear()
        self.status_label.setText("")
        self.cancel_button.hide()
        self._update_header_buttons()

    def _set_controls_from_filters(self) -> None:
        blocker = QSignalBlocker(self.search)
        try:
            self.search.setText(self._query)
        finally:
            del blocker
        for status, chip in self.chips.items():
            blocker = QSignalBlocker(chip)
            try:
                chip.setChecked(status == self._status)
            finally:
                del blocker

    def _update_header_buttons(self) -> None:
        has_account = self.display_account_id() is not None
        running = self._job_id is not None
        self.folders_button.setEnabled(has_account)
        self.scan_button.setEnabled(has_account and not running)
        for action in (self.scan_all_action, self.verify_action, self.scan_file_action):
            action.setEnabled(has_account and not running)
        self.search.setEnabled(has_account)
        self.system_combo.setEnabled(has_account)
        for chip in self.chips.values():
            chip.setEnabled(has_account)
        self.empty_action.setEnabled(has_account and not running)

    def display_account_id(self) -> int | None:
        account = self._display.account
        return account.id if account is not None else None

    # ---------------------------------------------------------- data loading
    def _request_reload(self, *, preserve_scroll: bool) -> None:
        display = self._display
        account = display.account
        if account is None:
            self._load_seq += 1
            self._clear_data()
            self._show_no_account_state()
            return
        self._load_seq += 1
        sequence = self._load_seq
        account_id = account.id
        text = self._query
        status = self._status
        console_id = self._system_id
        known_unavailable = self._unavailable
        if not self._has_data or self._loaded_account_id != account_id:
            self.count_label.setText("Loading library…")
            self._show_empty("Loading library…")
        services = self._services

        def work(token: Cancellation) -> _LibrarySnapshot:
            token.check()
            foundation = services.foundation
            roms = foundation.roms
            catalog = foundation.catalog
            base = roms.entries(account_id)
            stored = status.stored_status
            if not text and console_id is None and stored == LibraryStatus.ALL:
                filtered = base
            else:
                filtered = roms.entries(account_id, text=text, console_id=console_id, status=stored)
            folders = roms.folders(account_id)
            names = {console.id: console.name for console in catalog.configurable_consoles()}
            configured = frozenset(config.console_id
                                   for config in foundation.emulators.all())
            missing = catalog.missing_hash_consoles(account_id)
            token.check()
            unavailable = (unavailable_copies(base, folders) if known_unavailable is None
                           else known_unavailable)
            token.check()
            unmatched = {entry.console_id for entry in base if entry.game is None}
            titles = {cid: title_keys(catalog.titles(cid)) for cid in unmatched}
            states = {entry_key(entry): card_state(entry, unavailable, missing, titles) for entry in base}
            filtered = tuple(entry for entry in filtered
                             if in_filter(states.get(entry_key(entry), CardState.READY), status))
            token.check()
            return _LibrarySnapshot(
                account_id=account_id,
                base_entries=base,
                entries=filtered,
                total_files=sum(len(entry.copies) for entry in base),
                folders=folders,
                console_names=names,
                configured_consoles=configured,
                missing_hash_consoles=missing,
                unavailable=unavailable,
                states=states,
            )

        def complete(snapshot: _LibrarySnapshot) -> None:
            if sequence != self._load_seq:
                return
            self._apply_snapshot(snapshot, preserve_scroll=preserve_scroll)

        def failed(error: TrackerError) -> None:
            if sequence != self._load_seq or isinstance(error, Cancelled):
                return
            self._load_failed(error)

        self._shell.submit(work, complete, failed, display=display)

    def _load_failed(self, error: TrackerError) -> None:
        if self._has_data:
            if self._job_id is None:
                self.status_label.setText(f"Could not refresh the library: {error}")
        else:
            self.count_label.setText("Library unavailable")
            self._show_empty(str(error), title="Could not load the library")

    def _apply_snapshot(self, snapshot: _LibrarySnapshot, *, preserve_scroll: bool) -> None:
        if self._display.account is None or self._display.account.id != snapshot.account_id:
            return
        available_ids = sorted({entry.console_id for entry in snapshot.base_entries},
                               key=lambda cid: (
                                   readable_console_name(cid, snapshot.console_names.get(cid)).casefold(),
                                   cid,
                               ))
        dropped_system = self._system_id is not None and self._system_id not in available_ids
        if dropped_system:
            self._system_id = None
        self._snapshot = snapshot
        self._loaded_account_id = snapshot.account_id
        self._has_data = True
        self._base_entries = snapshot.base_entries
        self._entries = snapshot.entries
        self._total_files = snapshot.total_files
        self._folders = snapshot.folders
        self._console_names = dict(snapshot.console_names)
        self._configured_consoles = snapshot.configured_consoles
        self._missing_hash_consoles = snapshot.missing_hash_consoles
        self._unavailable = snapshot.unavailable
        self._states = snapshot.states
        problems = sum(state.problem for state in snapshot.states.values())
        self.chips[LibraryFilter.PROBLEMS].setText(f"With problems {problems:,}" if problems else "With problems")
        self.count_label.setText(indexed_count_text(
            self._total_files, has_account=True, loaded=True))
        self._populate_system_combo(available_ids)
        self._update_header_buttons()
        if dropped_system:
            self._request_reload(preserve_scroll=preserve_scroll)
            return
        self.grid.set_data(self._entries, self._console_names,
                           self._configured_consoles, states=self._states, preserve_scroll=preserve_scroll)
        if not self._base_entries:
            self._show_empty(
                "No ROMs are indexed yet. Add a folder for a console, then scan it to index "
                "your ROM files.",
                title="Your library is empty", show_add=True,
            )
            self._hint_panel_clear()
        elif not self._entries:
            self._hint_panel_clear()
            whole = not self._query.strip() and self._system_id is None
            if self._status == LibraryFilter.PROBLEMS and whole:
                self._show_empty("Every folder is available and every file is recognized.",
                                 title="No problems found", show_clear=True)
            else:
                self._show_empty("No local ROMs match the current search and filters.",
                                 title="Nothing found", show_clear=True)
        else:
            self.content_stack.setCurrentWidget(self.grid)
            self._update_hint()

    def _populate_system_combo(self, console_ids: list[int]) -> None:
        blocker = QSignalBlocker(self.system_combo)
        try:
            self.system_combo.clear()
            self.system_combo.addItem("All systems", None)
            for console_id in console_ids:
                name = self._console_name(console_id)
                self.system_combo.addItem(name, console_id)
            index = self.system_combo.findData(self._system_id)
            self.system_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            del blocker

    def _show_empty(self, message: str, *, title: str = "", show_add: bool = False,
                    show_clear: bool = False) -> None:
        self.empty_message.set_message(title, message)
        self.empty_action.setVisible(show_add)
        self.empty_action.setEnabled(show_add and self._display.account is not None
                                     and self._job_id is None)
        self.clear_filters_button.setVisible(show_clear)
        self.content_stack.setCurrentWidget(self.empty_panel)

    def _console_name(self, console_id: int) -> str:
        return readable_console_name(console_id, self._console_names.get(console_id))

    # ---------------------------------------------------------- filtering
    def _search_changed(self, text: str) -> None:
        if text == self._query:
            return
        self._query = text
        if self._display.account is not None:
            self._request_reload(preserve_scroll=False)

    def _set_status(self, status: LibraryFilter) -> None:
        if status == self._status:
            return
        self._status = status
        self._set_controls_from_filters()
        if self._display.account is not None:
            self._request_reload(preserve_scroll=False)

    def _system_changed(self, _: int) -> None:
        value = self.system_combo.currentData()
        if value == self._system_id:
            return
        self._system_id = value
        if self._display.account is not None:
            self._request_reload(preserve_scroll=False)

    # ---------------------------------------------------------- hint panel
    def _hint_panel_clear(self) -> None:
        self.hint_panel.hide()

    def _update_hint(self) -> None:
        if (self._status not in {LibraryFilter.NO_ACHIEVEMENTS, LibraryFilter.PROBLEMS} or not self._entries):
            self._hint_panel_clear()
            return
        unmatched = [entry for entry in self._entries if entry.game is None
                     and self._states.get(entry_key(entry)) is not CardState.FOLDER_UNAVAILABLE]
        if not unmatched:
            self._hint_panel_clear()
            return
        without_digest = [entry for entry in unmatched
                          if not any(copy.digest for copy in entry.copies)]
        with_digest = [entry for entry in unmatched
                       if any(copy.digest for copy in entry.copies)]
        visible_consoles = {entry.console_id for entry in with_digest}
        missing = sorted(set(self._missing_hash_consoles) & visible_consoles,
                         key=lambda cid: (self._console_name(cid).casefold(), cid))
        parts: list[str] = []
        if without_digest:
            subject = ("this file's hash" if len(without_digest) == 1
                       else "these files' hashes")
            parts.append(
                f"TrophyTracker could not calculate {subject}. For RVZ, WIA and GCZ "
                "on GameCube or Wii, Dolphin (dolphin-tool or its Flatpak) and free disk "
                "space are needed. Install Dolphin with free disk space, then use Verify "
                "hashes or right-click a card and choose Match to game to match it by hand."
            )
        if with_digest:
            if missing:
                names = ", ".join(self._console_name(cid) for cid in missing)
                parts.append(
                    f"Catalog hashes have not been fetched for {names}. Fetching takes one "
                    "request per console."
                )
            else:
                parts.append(
                    "These files' hashes are not in the RetroAchievements catalog. They may be "
                    "hacks, translations or other dumps without an achievement set. Right-click "
                    "a card and choose Match to game to associate a file manually."
                )
        self.hint_panel.set_message("", "\n\n".join(parts))
        if missing:
            self.fetch_hashes_button.show()
            self.fetch_hashes_button.setEnabled(self._job_kind != "hash_fetch")
        else:
            self.fetch_hashes_button.hide()

    # -------------------------------------------------------- progress/job
    def _default_status(self, kind: str) -> str:
        return {
            "scan": "Scanning ROM files…",
            "verify": "Verifying ROM hashes…",
            "auto_match": "Checking the file's hash…",
            "hash_fetch": "Fetching catalog hashes…",
        }.get(kind, "Working…")

    def _cancelled_text(self, kind: str | None) -> str:
        if kind == "scan":
            return "Scan cancelled. Files indexed so far are kept."
        if kind == "verify":
            return "Verification cancelled. Completed results are kept."
        if kind == "auto_match":
            return "Automatic match cancelled."
        if kind == "hash_fetch":
            return "Catalog hash fetch cancelled. Completed results were kept."
        return "Operation cancelled."

    def _handle_progress(self, snapshot: JobSnapshot) -> None:
        kind = self._job_kind
        progress = snapshot.progress
        if kind == "auto_match":
            self._queue_progress("Checking the file's hash…")
            return
        if kind == "hash_fetch":
            if progress is None:
                self._queue_progress("Fetching catalog hashes…")
                return
            if progress.total is not None:
                text = f"Fetching catalog hashes {progress.completed}/{progress.total}"
            else:
                text = f"Fetching catalog hashes {progress.completed}"
            if progress.detail:
                text += f" · {progress.detail}"
            self._queue_progress(text)
            return
        if progress is None:
            self._queue_progress(self._default_status(kind or "scan"))
            return
        phase = progress.phase or ("Scanning" if kind == "scan" else "Verifying")
        if kind == "scan":
            text = f"{phase} · {progress.completed} discovered"
        else:
            total = f"/{progress.total}" if progress.total is not None else ""
            text = f"{phase} · {progress.completed}{total}"
        if progress.detail:
            text += f" · {progress.detail}"
        self._queue_progress(text)

    def _queue_progress(self, text: str) -> None:
        self._pending_progress_text = text
        now = time.monotonic()
        if now - self._last_progress_paint >= 0.05:
            self.status_label.setText(text)
            self._last_progress_paint = now
            self._pending_progress_text = None
        elif not self._progress_timer.isActive():
            self._progress_timer.start()

    def _flush_progress_text(self) -> None:
        if (self._pending_progress_text is not None and self._job_id is not None
                and not self._cancelling):
            self.status_label.setText(self._pending_progress_text)
            self._last_progress_paint = time.monotonic()
        self._pending_progress_text = None

    def _run_job(self, kind: str, name: str, work: Callable, success: Callable,
                 failure: Callable, display: Display, *, cancelable: bool = True,
                 quiet_busy: bool = False, status_text: str | None = None):
        reference: dict[str, object] = {"called": False}

        def on_success(result) -> None:
            reference["called"] = True
            if reference.get("id") is not None and self._job_id == reference.get("id"):
                self._clear_job_ui()
            success(result)

        def on_failure(error: TrackerError) -> None:
            reference["called"] = True
            if reference.get("id") is not None and self._job_id == reference.get("id"):
                self._clear_job_ui()
            failure(error)

        try:
            handle = self._shell.coordinate(name, work, on_success, on_failure,
                                            display=display)
        except BusyError as error:
            if not quiet_busy:
                QMessageBox.warning(self, "Library", str(error))
            return None, error
        except TrackerError as error:
            if not quiet_busy and not isinstance(error, Cancelled):
                QMessageBox.warning(self, "Library", str(error))
            return None, error
        if reference["called"]:
            return handle, None
        reference["id"] = handle.id
        self._job_id = handle.id
        self._job_kind = kind
        self._job_name = name
        self._job_handle = handle
        self._job_display = display
        self._job_cancelable = cancelable
        self._cancelling = False
        self._pending_progress_text = None
        self._last_progress_paint = 0.0
        self._progress_timer.stop()
        self.cancel_button.setText("Cancel")
        self.cancel_button.setVisible(cancelable)
        self.cancel_button.setEnabled(cancelable)
        self.status_label.setText(status_text or self._default_status(kind))
        self._update_header_buttons()
        self._update_hint()
        return handle, None

    def _clear_job_ui(self) -> None:
        self._job_id = None
        self._job_kind = None
        self._job_name = None
        self._job_handle = None
        self._job_display = None
        self._job_cancelable = False
        self._cancelling = False
        self._pending_progress_text = None
        self._progress_timer.stop()
        self.cancel_button.hide()
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")
        self._update_header_buttons()
        self._update_hint()

    def _cancel_job(self) -> None:
        if self._job_handle is None or self._cancelling:
            return
        self._cancelling = True
        self._progress_timer.stop()
        self._pending_progress_text = None
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")
        kind = self._job_kind
        if kind == "scan":
            message = "Cancelling scan… Files indexed so far will be kept."
        elif kind == "verify":
            message = "Cancelling verification… Completed results will be kept."
        elif kind == "hash_fetch":
            message = "Cancelling catalog hash fetch… Completed results will be kept."
        else:
            message = "Cancelling…"
        self.status_label.setText(message)
        self._job_handle.cancel()

    def _check_no_active_job(self) -> bool:
        active = self._services.foundation.jobs.active()
        if active is None:
            return True
        QMessageBox.warning(
            self, "Library",
            f"{active.name} is running. Wait for it to finish before starting another operation.")
        return False

    # --------------------------------------------------------------- scans
    def _scan_all(self) -> None:
        display = self._display
        if display.account is None or not self._check_no_active_job():
            return
        account_id = display.account.id
        roms = self._services.foundation.roms

        def work(token: Cancellation):
            token.check()
            return roms.folders(account_id)

        def complete(folders) -> None:
            if not folders:
                QMessageBox.information(
                    self, "Scan ROM folders",
                    "No ROM folders are configured yet. Add a folder for a console first.")
                self.open_folders()
                return
            self._start_scan(display)

        self._shell.submit(work, complete, self._background_error, display=display)

    def _verify_hashes(self) -> None:
        display = self._display
        if display.account is None or not self._check_no_active_job():
            return
        account_id = display.account.id
        roms = self._services.foundation.roms

        def work(token: Cancellation):
            token.check()
            return len(roms.copies(account_id))

        def complete(count: int) -> None:
            if count == 0:
                QMessageBox.information(
                    self, "Verify hashes",
                    "There is nothing to re-hash yet. Scan a ROM folder first.")
                return
            self._start_scan(display, verify=True)

        self._shell.submit(work, complete, self._background_error, display=display)

    def _scan_rom_file(self) -> None:
        display = self._display
        if display.account is None or not self._check_no_active_job():
            return
        names = dict(self._console_names)
        if not names:
            services = self._services

            def work(token: Cancellation) -> dict[int, str]:
                token.check()
                return {console.id: console.name
                        for console in services.foundation.catalog.configurable_consoles()}

            self._shell.submit(work, lambda found: self._choose_rom_file(display, found),
                               self._background_error, display=display)
        else:
            self._choose_rom_file(display, names)

    def _choose_rom_file(self, display: Display, names: dict[int, str]) -> None:
        if self._display.account is None or self._display.account.id != (
                display.account.id if display.account else None):
            return
        choices = sorted(((name, console_id) for console_id, name in names.items()),
                         key=lambda item: (item[0].casefold(), item[1]))
        if not choices:
            QMessageBox.warning(self, "Scan a ROM file", "No consoles are available yet.")
            return
        labels = [name for name, _ in choices]
        choice, accepted = QInputDialog.getItem(
            self, "Scan a ROM file", "Select the console for this ROM file:",
            labels, 0, False)
        if not accepted or not choice:
            return
        console_id = next((cid for name, cid in choices if name == choice), choices[0][1])
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose ROM file", "", "All files (*)")
        if not filename:
            return
        self._start_scan(display, path=Path(filename), console_id=console_id)

    def scan_folders(self, folder_ids: tuple[int, ...], display: Display) -> None:
        if display.matches(self._display) and folder_ids:
            self._start_scan(display, folder_ids=folder_ids)

    def _start_scan(self, display: Display, *, folder_id: int | None = None,
                    path: Path | None = None, console_id: int | None = None,
                    verify: bool = False, folder_ids: tuple[int, ...] = ()) -> None:
        library = self._services.library
        if verify:
            kind = "verify"
            name = "Verify ROM hashes"
            work = lambda ctx: library.verify(ctx)
        elif path is not None and console_id is not None:
            kind = "scan"
            name = "Scan ROM file"
            work = lambda ctx, target=path, target_console=console_id: library.scan_file(
                ctx, target, target_console)
        elif folder_id is not None:
            kind = "scan"
            name = "Scan ROM folder"
            work = lambda ctx, target=folder_id: library.scan(ctx, folder_id=target)
        elif folder_ids:
            kind = "scan"
            name = "Scan new ROM folders"
            work = lambda ctx: library.scan(ctx, folder_ids=folder_ids)
        else:
            kind = "scan"
            name = "Scan ROM folders"
            work = lambda ctx: library.scan(ctx)

        def success(result: ScanResult) -> None:
            self._apply_scan_result(kind, display, result)

        def failure(error: TrackerError) -> None:
            if isinstance(error, Cancelled):
                self.status_label.setText(self._cancelled_text(kind))
                self._covers.clear()
                self._shell.notify_changes(frozenset({"roms", "artwork"}))
                self._request_reload(preserve_scroll=True)
                return
            self.status_label.setText("Scan failed." if kind == "scan" else "Verification failed.")
            QMessageBox.warning(self, name, str(error))
            self._request_reload(preserve_scroll=True)

        self._run_job(kind, name, work, success, failure, display)

    def _apply_scan_result(self, kind: str, display: Display, result: ScanResult) -> None:
        self._invalidate_artwork_ids(result.invalidated_rom_ids)
        if kind == "verify":
            text = verify_summary(result)
        else:
            text = scan_summary(result)
        self._set_summary(text, result, kind)
        self.status_label.setText(
            "Verification complete." if kind == "verify" else "Scan complete.")
        self._shell.notify_changes(frozenset({"roms", "artwork"}))
        self._request_reload(preserve_scroll=True)
        account_id = display.account.id if display.account is not None else None
        if account_id is not None:
            self._schedule_auto_hash_fetch(account_id)

    def _background_error(self, error: TrackerError) -> None:
        if isinstance(error, Cancelled):
            return
        QMessageBox.warning(self, "Library", str(error))

    # --------------------------------------------------------- summaries
    def _set_summary(self, text: str, result: ScanResult, kind: str) -> None:
        self._summary_result = result
        self._summary_kind = kind
        self.summary_label.setText(text)
        sections = details_sections(result, verify=kind == "verify")
        self.details_button.setVisible(bool(sections))
        self.summary_panel.show()

    def _clear_summary(self) -> None:
        self._summary_result = None
        self._summary_kind = None
        self.summary_label.setText("")
        self.details_button.hide()
        self.summary_panel.hide()

    def _show_details(self) -> None:
        if self._summary_result is None or self._summary_kind is None:
            return
        sections = details_sections(self._summary_result,
                                    verify=self._summary_kind == "verify")
        if not sections:
            return
        title = "Verification details" if self._summary_kind == "verify" else "Scan details"
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(520, 420)
        dialog.setAccessibleName(title)
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()
        browser.setAccessibleName(title)
        browser.setPlainText(details_text(sections))
        layout.addWidget(browser, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close_button = Button("Close")
        close_button.clicked.connect(dialog.accept)
        row.addWidget(close_button)
        layout.addLayout(row)
        dialog.finished.connect(dialog.deleteLater)
        self._details_dialog = dialog
        dialog.open()

    # -------------------------------------------------------- folders/dialog
    def open_folders(self) -> None:
        if self._display.account is None:
            QMessageBox.information(
                self, "ROM folders", "Choose an account before configuring ROM folders.")
            return
        dialog = create_folders_dialog(self._services, self._shell, self)
        dialog.set_scan_delegate(self._scan_from_folders_dialog)
        dialog.finished.connect(lambda *_: self._folders_finished(dialog))
        dialog.finished.connect(dialog.deleteLater)
        self._folders_dialog = dialog
        dialog.open()

    def _folders_finished(self, dialog: QDialog) -> None:
        if self._folders_dialog is dialog:
            self._folders_dialog = None

    def _scan_from_folders_dialog(self, folder_id: int | None, path: Path | None,
                                  console_id: int | None, display: Display) -> None:
        if folder_id is not None:
            self._start_scan(display, folder_id=folder_id)
        elif path is not None and console_id is not None:
            self._start_scan(display, path=path, console_id=console_id)

    # ---------------------------------------------------------- play/remove
    def _activate_index(self, index: int) -> None:
        entries = self.grid.entries
        if 0 <= index < len(entries):
            game = entries[index].game
            if game is not None:
                self._shell.open_game(GameRoute(game.id))
            elif self.grid.state(index).problem:
                self._show_help(index)
            else:
                self._play_entry(entries[index])

    def _play_index(self, index: int) -> None:
        entries = self.grid.entries
        if 0 <= index < len(entries):
            self._play_entry(entries[index])

    def _show_help(self, index: int) -> None:
        entries = self.grid.entries
        if not 0 <= index < len(entries):
            return
        entry, state = entries[index], self.grid.state(index)
        if not state.problem:
            self._shell.configure_emulator(entry.console_id)
            return
        path = entry.copies[0].path
        if state is CardState.FOLDER_UNAVAILABLE:
            unavailable = self._unavailable or {}
            folder = unavailable.get(entry.copies[0].id, path.parent)
            games = sum(any(unavailable.get(copy.id) == folder for copy in item.copies)
                        for item in self._base_entries)
            title, body, detail = "Folder unavailable", folder_text(folder, games), str(path)
            actions = (("Check again", self.refresh), ("Manage folders", self.open_folders))
        else:
            copy = entry.copies[0]
            missing = entry.console_id in self._missing_hash_consoles
            title, detail = "File not recognized", str(path)
            body = unrecognized_text(entry, self._console_name(entry.console_id), hashes_missing=missing)
            match = ("Match to game", lambda: self._begin_match(entry, change=False))
            if not copy.digest:
                actions = (("Verify hashes", self._verify_hashes), match)
            elif missing:
                actions = (("Fetch catalog hashes", self._manual_hash_fetch), match)
            else:
                actions = (match,)
            if entry.console_id in self._configured_consoles:
                actions = (*actions, ("Play anyway", lambda: self._play_entry(entry)))
        dialog = CardHelpDialog(title, body, detail, actions, self)
        self._help_dialog = dialog
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def _play_entry(self, entry: LibraryEntry) -> None:
        display = self._display
        if display.account is None:
            return
        account_id = display.account.id
        foundation = self._services.foundation
        entry_copy = entry

        def inspect(token: Cancellation):
            token.check()
            existing = False
            for copy in entry_copy.copies:
                token.check()
                try:
                    if copy.path.is_file():
                        existing = True
                        break
                except OSError:
                    continue
            config = foundation.emulators.get(entry_copy.console_id)
            return existing, config is not None, account_id

        def complete(result) -> None:
            existing, configured, captured_account = result
            if not existing:
                missing = entry_copy.copies[0].path if entry_copy.copies else ""
                reply = QMessageBox.question(
                    self, "Remove missing ROM",
                    f"{entry_copy.title} could not be found at {missing}.\n\n"
                    "Remove this entry from Library? Only library index records are removed; "
                    "ROM files on disk are left untouched.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._remove_entry(entry_copy, display)
                return
            if not configured:
                console_name = self._console_name(entry_copy.console_id)
                reply = QMessageBox.question(
                    self, "Configure emulator",
                    f"No emulator is configured for {console_name}. Configure one now in Settings?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._shell.configure_emulator(entry_copy.console_id)
                return
            self._launch_entry(entry_copy, captured_account, display)

        self._shell.submit(inspect, complete, self._background_error, display=display)

    def _launch_entry(self, entry: LibraryEntry, account_id: int, display: Display) -> None:
        launch = self._services.launch
        if entry.game is not None:
            game_id = entry.game.id

            def work(token: Cancellation):
                token.check()
                return launch.play_game(account_id, game_id)
        else:
            rom_id = entry.copies[0].id

            def work(token: Cancellation):
                token.check()
                return launch.play_copy(account_id, rom_id)

        def complete(result) -> None:
            self._shell.notify_changes(frozenset({"roms"}))
            self._request_reload(preserve_scroll=True)

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                QMessageBox.warning(self, "Play", str(error))

        self._shell.submit(work, complete, failed, display=display)

    def _remove_entry(self, entry: LibraryEntry, display: Display | None = None) -> None:
        display = display or self._display
        if display.account is None:
            return
        account_id = display.account.id
        game_id = entry.game.id if entry.game is not None else None
        rom_ids = tuple(copy.id for copy in entry.copies)
        roms = self._services.foundation.roms

        def work(token: Cancellation):
            token.check()
            if game_id is not None:
                return roms.forget_game(account_id, game_id)
            if rom_ids:
                return int(roms.forget_copy(account_id, rom_ids[0]))
            return 0

        def complete(_: int) -> None:
            self._invalidate_artwork_ids(rom_ids)
            self._shell.notify_changes(frozenset({"roms", "artwork"}))
            self._request_reload(preserve_scroll=True)

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                QMessageBox.warning(self, "Remove from Library", str(error))

        self._shell.submit(work, complete, failed, display=display)

    # ---------------------------------------------------------- context menu
    def _show_context_menu(self, index: int, global_pos) -> None:
        menu = self.build_context_menu(index)
        if menu is None:
            return
        menu.setAccessibleName("Library card actions")
        self._context_menu = menu
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(global_pos)

    def build_context_menu(self, index: int) -> QMenu | None:
        entries = self.grid.entries
        if not 0 <= index < len(entries):
            return None
        entry = entries[index]
        menu = QMenu(self)
        play_action = menu.addAction("Play")
        play_action.setEnabled(entry.console_id in self._configured_consoles
                               and self.grid.state(index) is not CardState.FOLDER_UNAVAILABLE)
        play_action.triggered.connect(lambda *_: self._play_entry(entry))
        if entry.game is None:
            menu.addAction("Match to game",
                           lambda *_: self._begin_match(entry, change=False))
            menu.addAction("Choose cover", lambda *_: self._choose_cover(entry))
        else:
            menu.addAction("View achievements", lambda: self._shell.open_game(GameRoute(entry.game.id)))
            menu.addAction("Change match",
                           lambda *_: self._begin_match(entry, change=True))
            if any(copy.manual for copy in entry.copies):
                menu.addAction("Use automatic match",
                               lambda *_: self._begin_automatic_match(entry))
        menu.addAction("Configure emulator",
                       lambda *_: self._shell.configure_emulator(entry.console_id))
        menu.addSeparator()
        menu.addAction("Remove from Library", lambda *_: self._remove_entry(entry))
        return menu

    # ------------------------------------------------------ manual matching
    def _begin_match(self, entry: LibraryEntry, *, change: bool) -> None:
        display = self._display
        if display.account is None:
            return
        copies = entry.copies
        if not copies:
            return
        copy: RomCopy | None = None
        if len(copies) == 1:
            copy = copies[0]
        else:
            names = [item.path.name for item in copies]
            chosen, accepted = QInputDialog.getItem(
                self, "Choose a ROM copy",
                f"Which file do you want to match for {entry.title}?",
                names, 0, False)
            if not accepted:
                return
            copy = next((item for item in copies if item.path.name == chosen), copies[0])
        if copy is None:
            return
        selected_copy = copy
        console_id = selected_copy.console_id
        console_name = self._console_name(console_id)
        catalog = self._services.foundation.catalog

        def work(token: Cancellation):
            token.check()
            rows = catalog.search(None, CatalogFilter(console_id=console_id))
            games = tuple(row.game for row in rows
                          if row.game.console_id == console_id and row.game.has_achievements)
            token.check()
            return games

        def complete(games: tuple[Game, ...]) -> None:
            if not games:
                QMessageBox.information(
                    self, "Match to Game",
                    f"No achievement-enabled games for {console_name} are in the local "
                    "catalog. Get this console's game list in Settings, under Systems, first.")
                return
            suggested = suggest_title(rom_title(selected_copy.path), games)
            dialog = MatchDialog(self, games, console_name, selected_copy.path.name, suggested)
            self._match_dialog = dialog

            def accepted() -> None:
                game = dialog.selected_game
                if game is None:
                    return
                if game.id == selected_copy.game_id:
                    return
                self._apply_manual_match(display, selected_copy, game)

            dialog.accepted.connect(accepted)
            dialog.finished.connect(lambda *_: self._match_finished(dialog))
            dialog.finished.connect(dialog.deleteLater)
            dialog.open()

        self._shell.submit(work, complete, self._background_error, display=display)

    def _match_finished(self, dialog: MatchDialog) -> None:
        if self._match_dialog is dialog:
            self._match_dialog = None

    def _apply_manual_match(self, display: Display, copy: RomCopy, game: Game) -> None:
        if display.account is None:
            return
        account_id = display.account.id
        rom_id = copy.id
        game_id = game.id
        roms = self._services.foundation.roms

        def work(token: Cancellation):
            token.check()
            return roms.set_match(account_id, rom_id, game_id, manual=True)

        def complete(_: RomCopy) -> None:
            self._invalidate_artwork_ids((rom_id,))
            self._shell.notify_changes(frozenset({"roms", "artwork"}))
            self._request_reload(preserve_scroll=True)

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                QMessageBox.warning(self, "Match to Game", str(error))

        self._shell.submit(work, complete, failed, display=display)

    def _begin_automatic_match(self, entry: LibraryEntry) -> None:
        display = self._display
        if display.account is None or not self._check_no_active_job():
            return
        manual_ids = tuple(copy.id for copy in entry.copies if copy.manual)
        if not manual_ids:
            return
        account_id = display.account.id
        library = self._services.library

        def success(result: ScanResult) -> None:
            self._invalidate_artwork_ids(result.invalidated_rom_ids)
            self._shell.notify_changes(frozenset({"roms", "artwork"}))
            self._request_reload(preserve_scroll=True)
            self._inspect_automatic_match(account_id, manual_ids, display)

        def failure(error: TrackerError) -> None:
            if isinstance(error, Cancelled):
                self.status_label.setText("Automatic match cancelled.")
            else:
                self.status_label.setText(f"Automatic match failed: {error}")

        self._run_job(
            "auto_match", "Verify ROM hashes",
            lambda ctx: library.automatic_match(ctx, manual_ids),
            success, failure, display, cancelable=False,
            status_text="Checking the file's hash…",
        )

    def _inspect_automatic_match(self, account_id: int, manual_ids: tuple[int, ...],
                                 display: Display) -> None:
        foundation = self._services.foundation

        def work(token: Cancellation):
            token.check()
            roms = foundation.roms
            catalog = foundation.catalog
            copies: list[RomCopy] = []
            for rom_id in manual_ids:
                token.check()
                try:
                    copies.append(roms.copy(account_id, rom_id))
                except TrackerError:
                    continue
            titles: set[str] = set()
            unmatched = False
            unmatched_consoles: set[int] = set()
            for copy in copies:
                if copy.game_id is None:
                    unmatched = True
                    unmatched_consoles.add(copy.console_id)
                else:
                    game = catalog.game(copy.game_id)
                    if game is not None:
                        titles.add(game.title)
            missing = tuple(catalog.missing_hash_consoles(account_id))
            needs_followup = bool(unmatched_consoles & set(missing))
            ordered = tuple(sorted(titles, key=lambda title: (title.casefold(), title)))
            return ordered, unmatched, needs_followup, missing

        def complete(data) -> None:
            titles, unmatched, needs_followup, missing = data
            if unmatched:
                if titles:
                    text = (
                        "Automatic match finished. Some re-hashed files have no catalog match "
                        "and moved to Unmatched. Matched: " + ", ".join(titles) + "."
                    )
                else:
                    text = (
                        "Automatic match finished: the re-hashed file has no catalog match, "
                        "so the entry moved to Unmatched."
                    )
            elif titles:
                text = "Automatic match finished. Resulting games: " + ", ".join(titles) + "."
            else:
                text = "Automatic match finished."
            self.status_label.setText(text)
            current = self._shell.display()
            if (needs_followup and current.account is not None
                    and current.account.id == account_id):
                self._start_hash_fetch(
                    account_id, missing, automatic=False, bypass=True,
                    manual=False, display=current, busy_inline=True, append_busy=True)

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                self.status_label.setText(f"Automatic match failed: {error}")
    
        self._shell.submit(work, complete, failed, display=display)

    # ------------------------------------------------------------ choose cover
    def _choose_cover(self, entry: LibraryEntry) -> None:
        display = self._display
        if display.account is None or entry.game is not None or not entry.copies:
            return
        copy = entry.copies[0]
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose cover image", "",
            "Image files (*.png *.jpg *.jpeg *.bmp *.gif)")
        if not filename:
            return
        account_id = display.account.id
        artwork = self._services.artwork
        if artwork is None:
            return
        source = Path(filename)

        def work(token: Cancellation) -> None:
            token.check()
            artwork.choose_cover(account_id, copy.id, source, token)

        def complete(_: None) -> None:
            self._invalidate_artwork_ids((copy.id,))
            self._shell.notify_changes(frozenset({"artwork"}))
            self._request_reload(preserve_scroll=True)

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                QMessageBox.warning(self, "Choose cover", str(error))

        self._shell.submit(work, complete, failed, display=display)

    # ------------------------------------------------- automatic hash fetch
    def _schedule_auto_hash_fetch(self, account_id: int) -> None:
        current = self._shell.display()
        if current.account is None or current.account.id != account_id:
            return
        catalog = self._services.foundation.catalog

        def work(token: Cancellation):
            token.check()
            return tuple(catalog.missing_hash_consoles(account_id))

        def complete(missing: tuple[int, ...]) -> None:
            if not missing:
                return
            current_now = self._shell.display()
            if current_now.account is None or current_now.account.id != account_id:
                return
            eligible = tuple(console_id for console_id in missing
                             if (account_id, console_id) not in self._attempted_auto_hashes)
            if not eligible:
                return
            self._start_hash_fetch(account_id, eligible, automatic=True, bypass=False,
                                   manual=False, display=current_now, busy_inline=True)

        self._shell.submit(work, complete, lambda _error: None, display=current)

    def _manual_hash_fetch(self) -> None:
        display = self._display
        if display.account is None:
            return
        account_id = display.account.id
        missing = tuple(self._missing_hash_consoles)
        if not missing:
            return
        self._start_hash_fetch(account_id, missing, automatic=False, bypass=False,
                               manual=True, display=self._shell.display())

    def _start_hash_fetch(self, account_id: int, consoles: tuple[int, ...], *,
                          automatic: bool, bypass: bool, manual: bool, display: Display,
                          busy_inline: bool = False, append_busy: bool = False) -> None:
        if display.account is None or display.account.id != account_id:
            return
        sync = self._services.sync
        work = lambda ctx: sync.console_hashes(ctx, automatic=automatic)

        def success(summary: "SyncSummary") -> None:
            self.status_label.setText(self._hash_fetch_completion(summary))
            self._shell.notify_changes(frozenset({"roms", "artwork"}))
            self._request_reload(preserve_scroll=True)

        def failure(error: TrackerError) -> None:
            if isinstance(error, Cancelled):
                self.status_label.setText(
                    "Catalog hash fetch cancelled. Completed results were kept.")
                self._shell.notify_changes(frozenset({"roms", "artwork"}))
                self._request_reload(preserve_scroll=True)
                return
            text = (
                f"Catalog hash fetch stopped. {error} Use Fetch catalog hashes in the "
                "Unmatched filter to retry."
            )
            self.status_label.setText(text)
            self._shell.notify_changes(frozenset({"catalog", "roms"}))
            self._request_reload(preserve_scroll=True)

        handle, error = self._run_job(
            "hash_fetch", "Fetch catalog hashes", work, success, failure, display,
            cancelable=True, quiet_busy=True, status_text="Fetching catalog hashes…",
        )
        if handle is not None:
            self._attempted_auto_hashes.update((account_id, cid) for cid in consoles)
            return
        if isinstance(error, BusyError):
            message = (
                f"Catalog hashes cannot be fetched now because {error.running} is running. "
                "Use the Unmatched filter later to fetch them.")
            if manual:
                QMessageBox.warning(self, "Fetch catalog hashes", str(error))
            if append_busy and self.status_label.text().strip():
                self.status_label.setText(self.status_label.text() + " " + message)
            else:
                self.status_label.setText(message)
        elif isinstance(error, TrackerError) and not isinstance(error, Cancelled):
            if manual:
                QMessageBox.warning(self, "Fetch catalog hashes", str(error))
            self.status_label.setText(
                f"Catalog hash fetch failed: {error}. Use Fetch catalog hashes in the "
                "Unmatched filter to retry.")

    @staticmethod
    def _hash_fetch_completion(summary: "SyncSummary") -> str:
        rematched = int(getattr(summary, "rematched", 0) or 0)
        remaining = int(getattr(summary, "remaining_unmatched", 0) or 0)
        failures = int(getattr(summary, "failures", 0) or 0)
        matched_text = f"{rematched} {'ROM' if rematched == 1 else 'ROMs'} matched automatically"
        remaining_text = f"{remaining} {'remains' if remaining == 1 else 'remain'} unmatched"
        text = f"Catalog hashes fetched: {matched_text}, {remaining_text}."
        if failures:
            text += (
                f" Some console lookups failed ({failures}). Use Fetch catalog hashes in "
                "the Unmatched filter to retry."
            )
        return text

    # ------------------------------------------------------------ artwork
    def _invalidate_artwork_ids(self, rom_ids) -> None:
        ids = tuple(int(rom_id) for rom_id in rom_ids)
        if not ids:
            return
        self._covers.invalidate_rom_ids(ids)
        artwork = self._services.artwork
        if artwork is not None:
            artwork.invalidate(ids)

    def _request_cover(self, entry: LibraryEntry) -> None:
        display = self._display
        if display.account is None or not entry.copies:
            self._covers.finish_pending(entry)
            return
        if not self._covers.is_pending(entry):
            return
        copy = entry.copies[0]
        request = ArtRequest(
            "rom",
            COVER_SIZE,
            game=entry.game,
            rom=copy,
            console_name=self._console_name(entry.console_id),
            title=entry.title if entry.game is None else entry.game.title,
        )
        artwork = self._services.artwork
        if artwork is None:
            self._covers.finish_pending(entry)
            self._covers.mark_failed(entry)
            return

        def work(token: Cancellation):
            return artwork.load(request, token)

        def complete(image) -> None:
            if not self._covers.is_pending(entry):
                return
            self._covers.finish_pending(entry)
            if image is None:
                self._covers.mark_failed(entry)
                self.grid.viewport().update()
                return
            qimage = image_from_artwork(image, COVER_SIZE)
            if qimage is None:
                self._covers.mark_failed(entry)
            else:
                self._covers.put(entry, qimage)
            self.grid.viewport().update()

        def failed(error: TrackerError) -> None:
            if not self._covers.is_pending(entry):
                return
            self._covers.finish_pending(entry)
            if not isinstance(error, Cancelled):
                self._covers.mark_failed(entry)
            self.grid.viewport().update()

        self._shell.submit(work, complete, failed, display=display)


def create_library(services: Services, shell: ShellPort) -> Page:
    """Create the account-scoped Library destination page."""
    return LibraryPage(services, shell)
