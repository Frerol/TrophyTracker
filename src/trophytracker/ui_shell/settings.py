"""Settings sections for Systems, Accounts, Sync and Backup."""
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from ..diagnostics import redactor
from ..domain import Account
from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation, JobSnapshot, JobState
from ..transfer.restore import validate_restore_source
from .components import Button, FlowLayout, Panel, label
from .systems_page import SystemsPage
from .ports import Display, Page, Services, ShellPort
from .theme import CARD_GAP, PAGE_MARGINS

if TYPE_CHECKING:
    from ..transfer import ImportSummary


class Settings(Page):
    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._accounts_request = 0
        self._profile_job: int | None = None
        self._restore: Callable[[Path], None] | None = None
        self._vault_retry_pending = False
        self.setProperty("role", "page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        header = QWidget()
        header.setMaximumWidth(1040)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top = QHBoxLayout(header)
        top.setContentsMargins(PAGE_MARGINS[0], PAGE_MARGINS[1], PAGE_MARGINS[2], 0)
        top.setSpacing(CARD_GAP)
        top.addWidget(label("Settings", "title"))
        group = QButtonGroup(self)
        self._section_buttons: dict[str, Button] = {}
        self._sections = QStackedWidget()
        self.systems = SystemsPage(services, shell)
        for index, (name, content) in enumerate((
                ("Systems", self.systems), ("Accounts", self._accounts_panel()),
                ("Sync", self._sync_panel()), ("Backup", self._backup_panel()))):
            button = Button(name, variant="chip")
            group.addButton(button, index)
            self._section_buttons[name] = button
            top.addWidget(button)
            section = self._section(content, name)
            self._sections.addWidget(section)
            if name == "Systems":
                self.systems.saved.connect(lambda area=section: area.verticalScrollBar().setValue(0))
        group.idClicked.connect(self._sections.setCurrentIndex)
        top.addStretch()
        header_row = QHBoxLayout()
        header_row.addStretch()
        header_row.addWidget(header, 1)
        header_row.addStretch()
        outer.addLayout(header_row)
        outer.addWidget(self._sections, 1)
        self.show_section("Systems")

    @staticmethod
    def _section(content: QWidget, name: str) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setAccessibleName(f"{name} settings")
        viewport = QWidget()
        viewport.setProperty("role", "page")
        scroll.setWidget(viewport)
        outer = QHBoxLayout(viewport)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        body.setMaximumWidth(1040)
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(CARD_GAP)
        layout.addWidget(content)
        layout.addStretch()
        outer.addStretch()
        outer.addWidget(body, 1)
        outer.addStretch()
        return scroll

    def show_section(self, name: str) -> None:
        self._section_buttons[name].click()

    def _accounts_panel(self) -> Panel:
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.addWidget(label("Accounts", "heading"))
        explanation = label("One saved account can be displayed at a time.")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.accounts = QListWidget()
        self.accounts.setAccessibleName("Saved accounts")
        self.accounts.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.accounts.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.accounts.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.accounts.setFixedHeight(36)
        layout.addWidget(self.accounts)
        form = QFormLayout()
        self.username = QLineEdit()
        self.username.setAccessibleName("Username")
        self.key = QLineEdit()
        self.key.setAccessibleName("API key")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("&Username", self.username)
        form.addRow("API &Key", self.key)
        layout.addLayout(form)
        self.save_account = Button("Save Account", variant="primary")
        self.save_account.clicked.connect(self._save_account)
        layout.addWidget(self.save_account, alignment=Qt.AlignmentFlag.AlignLeft)
        self.account_status = label("")
        self.account_status.setWordWrap(True)
        layout.addWidget(self.account_status)
        self.fallback_notice = Panel()
        fallback_layout = QVBoxLayout(self.fallback_notice)
        self.fallback_message = label("")
        self.fallback_message.setWordWrap(True)
        fallback_layout.addWidget(self.fallback_message)
        self.fallback_status = label("")
        self.fallback_status.setWordWrap(True)
        fallback_layout.addWidget(self.fallback_status)
        fallback_actions = FlowLayout()
        self.retry_vault = Button("Try the Vault Again")
        self.retry_vault.clicked.connect(self._retry_vault)
        fallback_actions.addWidget(self.retry_vault)
        fallback_layout.addLayout(fallback_actions)
        self.fallback_notice.hide()
        layout.addWidget(self.fallback_notice)
        actions = FlowLayout()
        self.activate = Button("Display Selected Account")
        self.remove = Button("Remove Selected", variant="danger")
        self.activate.clicked.connect(self._activate)
        self.remove.clicked.connect(self._remove)
        actions.addWidget(self.activate)
        actions.addWidget(self.remove)
        layout.addLayout(actions)
        return panel

    def _backup_panel(self) -> Panel:
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.addWidget(label("Backup", "heading"))
        transfers = FlowLayout()
        for title, action in (
            ("Import legacy data", self._import), ("Create local backup", self._backup),
            ("Export portable database", self._export), ("Restore backup", self._restore_backup),
        ):
            button = Button(title, compact=True)
            button.clicked.connect(action)
            transfers.addWidget(button)
        layout.addLayout(transfers)
        self.backup_status = label("")
        self.backup_status.setWordWrap(True)
        layout.addWidget(self.backup_status)
        return panel

    def _sync_panel(self) -> Panel:
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.addWidget(label("Profile and sync", "heading"))
        layout.addWidget(label("Refresh points, completion progress and awards."))
        self.sync_button = Button("Sync Profile", variant="primary")
        self.sync_button.clicked.connect(self._sync_profile)
        self.sync_status = label("")
        self.sync_status.setWordWrap(True)
        layout.addWidget(self.sync_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.cancel_profile = Button("Cancel sync", compact=True)
        self.cancel_profile.hide()
        layout.addWidget(self.cancel_profile, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.sync_status)
        return panel

    def set_restore_handler(self, restore: Callable[[Path], None]) -> None:
        self._restore = restore

    def configure_emulator(self, console_id: int) -> None:
        self.show_section("Systems")
        self.systems.open_editor(console_id)

    def set_display(self, display: Display) -> None:
        self.systems.set_display(display)

    def refresh(self) -> None:
        self._refresh_accounts()
        self.systems.refresh()

    def data_changed(self, areas: frozenset[str]) -> None:
        if "accounts" in areas:
            self._refresh_accounts()
        if areas.intersection({"accounts", "catalog", "emulators", "roms"}):
            self.systems.refresh()

    def _refresh_accounts(self, *, retried: bool = False) -> None:
        self._accounts_request += 1
        revision = self._accounts_request
        all_accounts = self._services.foundation.accounts.all

        def complete(accounts: tuple[Account, ...]) -> None:
            if revision != self._accounts_request:
                return
            current = self.accounts.currentItem()
            selected = current.data(Qt.ItemDataRole.UserRole) if current else None
            self.accounts.clear()
            if not accounts:
                self.account_status.setText("No saved accounts. Enter credentials to add an account.")
            elif self.account_status.text().startswith("No saved accounts"):
                self.account_status.clear()
            for account in accounts:
                suffix = " (active)" if account.active else ""
                item = QListWidgetItem(f"{account.username}{suffix}")
                item.setData(Qt.ItemDataRole.UserRole, account.id)
                self.accounts.addItem(item)
                if account.id == selected:
                    self.accounts.setCurrentItem(item)
            row_height = self.accounts.sizeHintForRow(0) if accounts else 0
            self.accounts.setFixedHeight(max(36, row_height * len(accounts) + 8))
            self._show_fallback_notice(accounts, retried=retried)

        self._shell.submit(lambda token: all_accounts(), complete, self._warn)

    def _show_fallback_notice(self, accounts: tuple[Account, ...], *, retried: bool) -> None:
        affected = [account for account in accounts if account.key_in_fallback]
        if not affected:
            self.fallback_notice.hide()
            self.fallback_message.clear()
            self.fallback_status.clear()
            return
        names = [account.username for account in affected]
        if len(names) == 1:
            subject = names[0]
            message = (
                f"The operating system credential vault could not store the API key for {subject}. "
                "The key is kept in the local database, so local backups can contain it."
            )
        else:
            if len(names) == 2:
                subject = f"{names[0]} and {names[1]}"
            else:
                subject = ", ".join(names[:-1]) + f", and {names[-1]}"
            message = (
                f"The operating system credential vault could not store the API keys for {subject}. "
                "Those keys are kept in the local database, so local backups can contain them."
            )
        self.fallback_message.setText(message)
        if retried:
            if len(affected) == 1:
                status = (
                    "The retry could not move the key to the credential vault. The key is still "
                    "kept in the local database, and local backups can still contain it."
                )
            else:
                status = (
                    "The retry could not move all the keys to the credential vault. They are "
                    "still kept in the local database, and local backups can still contain them."
                )
            self.fallback_status.setText(status)
        else:
            self.fallback_status.clear()
        self.fallback_notice.show()
        self.retry_vault.setEnabled(not self._vault_retry_pending)

    def _retry_vault(self) -> None:
        accounts = self._services.foundation.accounts
        self._vault_retry_pending = True
        self._set_account_pending(True)
        self.fallback_status.setText("Trying the credential vault again…")

        def complete(_: int) -> None:
            self._vault_retry_pending = False
            self._set_account_pending(False)
            self._refresh_accounts(retried=True)

        def failed(error: TrackerError) -> None:
            self._vault_retry_pending = False
            self._set_account_pending(False)
            self._refresh_accounts(retried=True)
            self._warn(error)

        try:
            self._shell.submit(lambda token: accounts.reconcile(), complete, failed)
        except Cancelled:
            self._vault_retry_pending = False
            self._set_account_pending(False)
            self.fallback_status.clear()

    def _warn(self, error: Exception) -> None:
        QMessageBox.warning(self, "Settings", redactor.redact(str(error)))

    def _set_account_pending(self, pending: bool) -> None:
        for button in (self.save_account, self.activate, self.remove, self.retry_vault):
            button.setEnabled(not pending)

    def _save_account(self) -> None:
        username, key = self.username.text().strip(), self.key.text().strip()
        if not username or not key:
            self._warn(TrackerError("Username and API key are both required."))
            return
        redactor.register(key)
        save = self._services.foundation.accounts.save
        self._set_account_pending(True)
        self.username.setReadOnly(True)
        self.key.setReadOnly(True)

        def settle() -> None:
            self._set_account_pending(False)
            self.username.setReadOnly(False)
            self.key.setReadOnly(False)

        def complete(_: Account) -> None:
            settle()
            self.username.clear()
            self.key.clear()
            self.account_status.setText("Account saved.")
            self._accounts_changed()

        def failed(error: TrackerError) -> None:
            settle()
            self._warn(error)

        self._shell.submit(lambda token: save(username, key, activate=False), complete, failed)

    def _selected_account(self) -> tuple[int, str] | None:
        item = self.accounts.currentItem()
        if item is None:
            QMessageBox.information(self, "Accounts", "Select a saved account first.")
            return None
        return item.data(Qt.ItemDataRole.UserRole), item.text()

    def _activate(self) -> None:
        selected = self._selected_account()
        if selected is None:
            return
        account_id, _ = selected
        activate = self._services.foundation.accounts.activate
        self._set_account_pending(True)

        def complete(_: Account) -> None:
            self._set_account_pending(False)
            self._accounts_changed()

        self._shell.submit(lambda token: activate(account_id), complete, self._account_failed)

    def _remove(self) -> None:
        selected = self._selected_account()
        if selected is None:
            return
        account_id, name = selected
        accounts = self._services.foundation.accounts
        self._set_account_pending(True)

        def confirm(counts: dict[str, int]) -> None:
            details = "\n".join(f"• {category}: {count}" for category, count in counts.items() if count)
            if not details:
                details = "This account has no stored data yet."
            reply = QMessageBox.question(
                self, "Remove saved account",
                f"Remove {name} and its stored account data?\n\n{details}\n\n"
                "ROM files on disk will remain in place. Account removal cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if reply != QMessageBox.StandardButton.Yes:
                self._set_account_pending(False)
                return

            def complete(_: None) -> None:
                self._set_account_pending(False)
                self._accounts_changed()

            try:
                self._shell.submit(lambda token: accounts.remove(account_id), complete,
                                   self._account_failed)
            except Cancelled:
                self._set_account_pending(False)

        self._shell.submit(lambda token: accounts.removal_counts(account_id), confirm,
                           self._account_failed)

    def _account_failed(self, error: TrackerError) -> None:
        self._set_account_pending(False)
        self._warn(error)
        self._refresh_accounts()

    def _accounts_changed(self) -> None:
        self._refresh_accounts()
        self._shell.notify_changes(frozenset({"accounts"}))

    def _sync_profile(self) -> None:
        display = self._shell.display()
        if display.account is None:
            self._warn(TrackerError("Add or select a displayed account before syncing your profile."))
            return

        def complete(_: object) -> None:
            self._shell.notify_changes(frozenset({"progress"}))

        def failed(error: TrackerError) -> None:
            if not isinstance(error, Cancelled):
                self._warn(error)

        try:
            handle = self._shell.coordinate("Sync Profile", self._services.sync.profile,
                                            complete, failed, display=display)
        except TrackerError as error:
            self._warn(error)
        else:
            self._profile_job = handle.id
            self.sync_button.setEnabled(False)
            self.cancel_profile.clicked.connect(handle.cancel)
            self.cancel_profile.show()
            self.sync_status.setText("Syncing profile…")

    def job_changed(self, snapshot: JobSnapshot) -> None:
        self.systems.job_changed(snapshot)
        if snapshot.id != self._profile_job:
            return
        if snapshot.state is JobState.RUNNING:
            if snapshot.progress:
                progress = snapshot.progress
                count = f" {progress.completed}/{progress.total}" if progress.total is not None else ""
                self.sync_status.setText(f"Syncing profile · {progress.phase}{count}")
                if progress.detail:
                    self.sync_status.setText(progress.detail)
        else:
            self._profile_job = None
            self.cancel_profile.hide()
            self.cancel_profile.clicked.disconnect()
            self.sync_button.setEnabled(True)
            self.sync_status.setText({
                JobState.SUCCEEDED: "Profile synchronized.",
                JobState.FAILED: snapshot.error or "Profile sync failed. Try again.",
                JobState.CANCELLED: "Profile sync cancelled. Completed work was kept.",
            }[snapshot.state])

    def _import(self) -> None:
        from ..transfer.discovery import discover_legacy_database

        self._shell.submit(lambda token: discover_legacy_database(),
                           self._choose_legacy_source, self._warn)

    def _choose_legacy_source(self, default_source: Path) -> None:
        from ..transfer import LegacySource

        file, _ = QFileDialog.getOpenFileName(
            self, "Choose legacy database", str(default_source), "Databases (*.db *.sqlite *.sqlite3)")
        if not file:
            return
        covers = QFileDialog.getExistingDirectory(self, "Choose legacy local covers (optional)")
        source = LegacySource(Path(file), Path(covers) if covers else
                              Path(file).parent.parent / "cache" / "local_covers")
        importer = self._services.transfer.import_legacy

        def complete(summary: "ImportSummary") -> None:
            self.backup_status.setText(
                f"Import complete. Accounts: {summary.accounts}, requiring an API key: {summary.needs_key}. "
                f"Games: {summary.games}, ROMs: {summary.installed_roms}, folders: {summary.folders}, "
                f"lists: {summary.lists}, memberships: {summary.memberships}, "
                f"completions: {summary.completions}, preferences: {summary.preferences}, "
                f"emulators: {summary.emulators}, covers: {summary.covers}.")
            self._shell.notify_changes(frozenset({
                "accounts", "catalog", "progress", "lists", "roms", "emulators", "events", "artwork",
            }))

        self._shell.submit(lambda token: importer(source, token), complete, self._warn)

    def _backup(self) -> None:
        transfer = self._services.transfer
        coverage = "This backup includes database records. Covers you chose are not included."
        self.backup_status.setText(f"Creating a private local backup… {coverage}")
        self._shell.submit(lambda token: transfer.backup(),
                           lambda path: self.backup_status.setText(
                               f"Local backup saved to {path}. Keep this file private. {coverage}"),
                           self._transfer_failed)

    def _export(self) -> None:
        transfer = self._services.transfer
        self.backup_status.setText("Exporting portable database…")
        self._shell.submit(transfer.export, lambda path: self.backup_status.setText(
            f"Portable database exported to {path}."), self._transfer_failed)

    def _transfer_failed(self, error: TrackerError) -> None:
        self.backup_status.setText("Database operation failed.")
        self._warn(error)

    def _restore_backup(self) -> None:
        if self._restore is None:
            return
        source = choose_restore_source(self)
        if source is not None:
            target = self._services.foundation.paths.database
            self._shell.submit(lambda token: validate_restore_source(source, target),
                               lambda _: self._confirm_restore(source), self._warn)

    def _confirm_restore(self, source: Path) -> None:
        answer = QMessageBox.question(
            self, "Restore local backup",
            "Replace the current database, including account and library records, with this backup? "
            "A safety copy of the current database is made automatically before it is replaced. "
            "Covers you chose are not included in the backup.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes and self._restore is not None:
            self._restore(source)


def choose_restore_source(parent: QWidget | None) -> Path | None:
    file, _ = QFileDialog.getOpenFileName(parent, "Choose backup to restore", "",
                                          "Databases (*.db *.sqlite *.sqlite3)")
    return Path(file) if file else None


def create_settings(services: Services, shell: ShellPort) -> Page:
    return Settings(services, shell)
