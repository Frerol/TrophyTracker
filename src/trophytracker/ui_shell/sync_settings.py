"""Synchronization actions and their inline, account-scoped job feedback."""
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QBoxLayout, QMessageBox, QVBoxLayout, QWidget

from ..diagnostics import redactor
from ..domain import Account
from ..errors import AuthenticationError, BusyError, Cancelled, RateLimitError, RequestError, TrackerError
from ..jobs import Cancellation, JobContext, JobHandle, JobSnapshot, JobState
from ..sync import SyncSummary
from .components import Button, Message, Panel, label, progress_bar, wrapped
from .ports import Display, Services, ShellPort
from .theme import CARD_GAP
from .times import exact_time, relative_time

_PROFILE = "Sync Profile"
_COMBINED = "Sync Catalog and Profile"
_MEDIANS = "Sync Median Times"
_HASHES = "Sync ROM Hashes"


class SyncSettings(QWidget):
    accounts_requested = Signal()

    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._foundation = services.foundation
        self._jobs = self._foundation.jobs
        self._sync = services.sync
        self._shell = shell
        self._display = shell.display()
        self._owned: JobHandle[SyncSummary] | None = None
        self._owner: Display | None = None
        self._read: Cancellation | None = None
        self._highest = 0

        self._pair = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._pair.setContentsMargins(0, 0, 0, 0)
        self._pair.setSpacing(CARD_GAP)
        status = Panel()
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(18, 16, 18, 16)
        status_layout.setSpacing(10)
        status_layout.addWidget(label("Status", "heading"))
        status_layout.addWidget(label("Last profile sync"))
        self.last_sync = label("—", "stat")
        status_layout.addWidget(self.last_sync)
        self.result = wrapped("")
        self.result.hide()
        status_layout.addWidget(self.result)
        self.busy = wrapped("")
        status_layout.addWidget(self.busy)
        self.feedback = Message(inset=True, tone="gold")
        self._open_accounts = Button("Open Accounts", variant="quiet", compact=True)
        self._open_accounts.clicked.connect(self.accounts_requested)
        self.feedback.add_action(self._open_accounts)
        status_layout.addWidget(self.feedback)
        self.progress = progress_bar("Synchronization progress")
        self.progress.hide()
        status_layout.addWidget(self.progress)
        self.cancel = Button("Cancel sync")
        self.cancel.clicked.connect(self._cancel)
        self.cancel.hide()
        status_layout.addWidget(self.cancel, alignment=Qt.AlignmentFlag.AlignLeft)
        self._pair.addWidget(status, 1, Qt.AlignmentFlag.AlignTop)

        actions = Panel()
        column = QVBoxLayout(actions)
        column.setContentsMargins(18, 16, 18, 16)
        column.setSpacing(12)
        column.addWidget(label("Sync actions", "heading"))
        self.buttons = []
        self._action_rows = []
        for name, description, action in (
            (_PROFILE, "Refresh points, completion progress and awards.",
             lambda: self._start(_PROFILE, self._sync.profile)),
            (_COMBINED, "Refresh the catalog for your systems, then your profile and events.",
             lambda: self._start(_COMBINED, self._sync.combined)),
            (_MEDIANS, "Fetch published completion times for games in the catalog.",
             lambda: self._start(_MEDIANS, self._sync.medians)),
            (_HASHES, "Fetch hashes and recheck previously unmatched ROMs.", self._hashes),
        ):
            row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
            row.setSpacing(14)
            self._action_rows.append(row)
            button = Button(name, variant="primary" if name == _PROFILE else "secondary")
            button.clicked.connect(action)
            self.buttons.append(button)
            row.addWidget(button)
            row.addWidget(wrapped(description), 1)
            column.addLayout(row)
        width = max(button.sizeHint().width() for button in self.buttons)
        for button in self.buttons:
            button.setFixedWidth(max(220, width))
        self._pair.addWidget(actions, 1, Qt.AlignmentFlag.AlignTop)
        self.refresh()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        wide = event.size().width() >= 710
        across, down = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
        self._pair.setDirection(across if wide else down)
        card = (event.size().width() - CARD_GAP) // 2 if wide else event.size().width()
        for row in self._action_rows:
            row.setDirection(across if card >= 430 else down)
            row.setSpacing(14 if card >= 430 else 6)

    def set_display(self, display: Display) -> None:
        if not display.matches(self._display):
            self.result.hide()
            self.result.clear()
            self.feedback.hide()
            self.progress.hide()
            self.cancel.hide()
        self._display = display
        self.refresh()

    def read_last_sync(self) -> None:
        if self._read is not None:
            self._read.cancel()
        display = self._display
        if display.account is None:
            return
        account_id = display.account.id

        def complete(account: Account) -> None:
            if display.matches(self._display):
                self._display = Display(account, display.generation)
                self.refresh()

        self._read = self._shell.submit(lambda _: self._foundation.accounts.get(account_id),
                                        complete, lambda _: None, display=display)

    def refresh(self) -> None:
        account = self._display.account
        timestamp = account.last_sync if account else None
        if timestamp is None:
            self.last_sync.setText("Never synced" if account else "No account selected")
        else:
            self.last_sync.setText(relative_time(timestamp, datetime.now(UTC)).capitalize())
        exact = exact_time(timestamp) if timestamp else ""
        self.last_sync.setToolTip(exact)
        self.last_sync.setAccessibleDescription(exact)
        self._show_availability(self._jobs.active())

    def _show_availability(self, active: JobSnapshot | None) -> None:
        account = self._display.account
        owned = self._owned is not None and self._owner is not None and self._owner.matches(self._display)
        text = (f"{active.name} is running." if active and not owned else
                "Choose a displayed account to sync." if account is None else "")
        if not owned:
            self.busy.setText(text)
            self.busy.setVisible(bool(text))
        for button in self.buttons:
            button.setEnabled(account is not None and self._owned is None)

    def _ready(self) -> bool:
        active = self._jobs.active()
        self._show_availability(active)
        return active is None and self._display.account is not None and self._owned is None

    def _hashes(self) -> None:
        if not self._ready():
            return
        display = self._display
        answer = QMessageBox.question(
            self, _HASHES,
            "Fetch achievement definitions and median times as well as ROM hashes?\n\n"
            "No fetches hashes only, one request per game. Consoles with local ROMs are fetched first. "
            "Yes uses detailed mode, up to three requests per game. A later run resumes eligible work.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        if display.matches(self._display) and answer in (QMessageBox.StandardButton.Yes,
                                                          QMessageBox.StandardButton.No):
            self._start(_HASHES, partial(self._sync.hashes, expanded=answer == QMessageBox.StandardButton.Yes))

    def _start(self, name: str, work: Callable[[JobContext], SyncSummary]) -> None:
        if not self._ready():
            return
        display = self._display

        def complete(summary: SyncSummary) -> None:
            if name == _PROFILE:
                outcome = "Profile synchronized."
            elif name == _COMBINED:
                outcome = "Catalog, profile and events synchronized."
            elif name == _HASHES:
                outcome = f"{summary.values:,} games received hashes. Previously unmatched ROMs were rechecked."
            elif summary.values:
                outcome = f"{summary.values:,} games received median times."
            elif summary.games:
                outcome = "No new published median times were received."
            else:
                outcome = "All available median times are already up to date."
            if summary.notice:
                outcome += f" {summary.notice}"
            elif summary.failures:
                outcome += f" {summary.failures:,} requests failed. Run again to retry."
            self._record(outcome)

        try:
            self._owned = self._shell.coordinate(name, work, complete, self._failed, display=display)
        except TrackerError as error:
            self._failed(error)
            return
        self._owner = display
        self.feedback.hide()
        self._highest = 0
        self._show_progress(f"{name} is running.")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.refresh()

    def _record(self, text: str) -> None:
        self.result.setText(redactor.redact(text))
        self.result.show()

    def _show_progress(self, text: str) -> None:
        self.busy.setText(redactor.redact(text))
        self.busy.show()
        self.progress.setAccessibleDescription(self.busy.text())

    def _show_error(self, title: str, text: str, *, account_help: bool = False) -> None:
        self._open_accounts.setVisible(account_help)
        self.feedback.set_message(title, redactor.redact(text))

    def _failed(self, error: TrackerError) -> None:
        if isinstance(error, Cancelled):
            return
        if isinstance(error, BusyError):
            self._show_progress(f"{error.running} is running.")
        elif isinstance(error, AuthenticationError):
            self._show_error("API key rejected", "Saved data is still available. Check your key in Accounts.",
                             account_help=True)
        elif isinstance(error, RateLimitError):
            self._show_error("RetroAchievements rate limit", f"{error} Saved updates are available.")
        elif isinstance(error, RequestError):
            self._show_error("Unable to reach RetroAchievements", "Saved data is still available. " + str(error))
        else:
            self._show_error("Synchronization failed", str(error))

    def _cancel(self) -> None:
        if self._owned is not None:
            self._owned.cancel()
            self._show_progress("Cancelling synchronization…")
            self.cancel.setEnabled(False)

    def job_changed(self, snapshot: JobSnapshot) -> None:
        if self._owned is None or snapshot.id != self._owned.id:
            self.refresh()
            return
        visible = self._owner is not None and self._owner.matches(self._display)
        if snapshot.state is JobState.RUNNING:
            progress = snapshot.progress
            if visible and progress:
                total = progress.total
                status = progress.phase
                if total is not None:
                    status += f" · {progress.completed:,}/{total:,}"
                if progress.detail:
                    status += f" · {progress.detail}"
                if self.cancel.isEnabled():
                    self._show_progress(status)
                phases = ("Catalog", "Profile", "Events")
                if snapshot.name == _COMBINED:
                    if progress.phase in phases:
                        fraction = min(1, max(0, progress.completed / total)) if total else 0
                        self._highest = max(self._highest, round((phases.index(progress.phase) + fraction) * 100 / 3))
                        self.progress.setRange(0, 100)
                        self.progress.setValue(self._highest)
                else:
                    self.progress.setRange(0, max(1, total) if total is not None else 0)
                    self.progress.setValue(progress.completed)
            return
        self._owned = self._owner = None
        self.progress.hide()
        self.cancel.hide()
        if snapshot.state is JobState.SUCCEEDED:
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
        self.refresh()
        if visible and snapshot.state is JobState.CANCELLED:
            self._record("Synchronization cancelled. Saved updates are available.")
        areas = {"catalog"} if snapshot.name != _PROFILE else set()
        if visible:
            areas.update({"progress", "roms", "events"})
        if areas:
            self._shell.notify_changes(frozenset(areas))
