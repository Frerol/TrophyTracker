"""Settings sections for Systems, Accounts, Sync and Backup."""
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from ..diagnostics import redactor
from ..domain import Account
from ..errors import Cancelled, TrackerError
from ..jobs import JobSnapshot
from ..transfer.restore import validate_restore_source
from .components import (
    Button, EditorDialog, ElidedLabel, Message, Panel, avatar_pixmap, divider, field_label, label,
    tab_bar, text_field, wrapped,
)
from .systems_page import SystemsPage
from .sync_settings import SyncSettings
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
        self._restore: Callable[[Path], None] | None = None
        self._vault_retry_pending = False
        self._avatar_account: int | None = None
        self.setProperty("role", "page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        header = QWidget()
        header.setMaximumWidth(1040)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(PAGE_MARGINS[0], 24, PAGE_MARGINS[2], 0)
        header_layout.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(label("Settings", "title"), 1)
        self.tabs = tab_bar("Settings sections")
        self._sections = QStackedWidget()
        self.systems = SystemsPage(services, shell)
        self.sync = SyncSettings(services, shell)
        self.sync.accounts_requested.connect(lambda: self.show_section("Accounts"))
        self._account_dialog = self._account_form()
        accounts = self._accounts_panel()
        self._section_names = ("Systems", "Accounts", "Sync", "Backup")
        for name, content in zip(self._section_names, (self.systems, accounts, self.sync, self._backup_panel())):
            self.tabs.addTab(name)
            self._sections.addWidget(self._section(content, name))
        top.addWidget(self.systems.scan_all)
        top.addWidget(self.systems.add)
        header_layout.addLayout(top)
        header_layout.addSpacing(17)
        header_layout.addWidget(self.tabs)
        header_layout.addWidget(divider())
        self.tabs.currentChanged.connect(self._select_section)
        self.systems.saved.connect(lambda: self._sections.widget(0).verticalScrollBar().setValue(0))
        header_row = QHBoxLayout()
        header_row.addStretch()
        header_row.addWidget(header, 1)
        header_row.addStretch()
        outer.addLayout(header_row)
        outer.addWidget(self._sections, 1)
        self._select_section(0)

    def _select_section(self, index: int) -> None:
        self._sections.setCurrentIndex(index)
        self.systems.add.setVisible(index == 0)
        self.systems.scan_all.setVisible(index == 0)

    @staticmethod
    def _section(content: QWidget, name: str) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
        layout.setContentsMargins(PAGE_MARGINS[0], 16, PAGE_MARGINS[2], PAGE_MARGINS[3])
        layout.setSpacing(CARD_GAP)
        layout.addWidget(content)
        layout.addStretch()
        outer.addStretch()
        outer.addWidget(body, 1)
        outer.addStretch()
        return scroll

    def show_section(self, name: str) -> None:
        self.tabs.setCurrentIndex(self._section_names.index(name))

    def _account_form(self) -> QDialog:
        dialog = EditorDialog(self)
        dialog.setWindowTitle("Add account")
        dialog.setMinimumWidth(430)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.addWidget(label("Add account", "dialogTitle"))
        layout.addWidget(wrapped("Enter your RetroAchievements username and Web API key."))
        self.username = text_field("Username")
        self.key = text_field("Web API key")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        for title, field in (("Username", self.username), ("Web API key", self.key)):
            layout.addWidget(field_label(title, field, "U" if field is self.username else "K"))
            layout.addWidget(field)
        self._credential_message = Message(inset=True, tone="danger")
        layout.addWidget(self._credential_message)
        footer = QHBoxLayout()
        footer.addStretch()
        self._cancel_account = Button("Cancel")
        self._cancel_account.clicked.connect(dialog.reject)
        footer.addWidget(self._cancel_account)
        self.save_account = Button("Save Account", variant="primary")
        self.save_account.clicked.connect(self._save_account)
        footer.addWidget(self.save_account)
        layout.addLayout(footer)
        for button in (self._cancel_account, self.save_account):
            button.setAutoDefault(False)
        dialog.finished.connect(lambda _: self.key.clear())
        return dialog

    def _open_account_form(self) -> None:
        self._credential_message.hide()
        self._account_dialog.open()
        self.username.setFocus()

    def _accounts_panel(self) -> QWidget:
        body = QWidget()
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(CARD_GAP)
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(12)
        account_heading = QHBoxLayout()
        account_heading.addWidget(wrapped("RetroAchievements accounts", "heading"), 1)
        self.add_account = Button("Add account", variant="primary")
        self.add_account.clicked.connect(self._open_account_form)
        account_heading.addWidget(self.add_account)
        layout.addLayout(account_heading)
        self.displayed = QWidget()
        displayed = QHBoxLayout(self.displayed)
        displayed.setContentsMargins(0, 0, 0, 0)
        displayed.setSpacing(14)
        self._avatar = QLabel()
        self._avatar.setFixedSize(64, 64)
        displayed.addWidget(self._avatar)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addStretch()
        self._displayed_name = ElidedLabel("", "heading")
        names.addWidget(self._displayed_name)
        names.addWidget(label("Displayed account"))
        names.addStretch()
        displayed.addLayout(names, 1)
        self.sign_out = Button("Sign out", compact=True)
        self.sign_out.clicked.connect(self._sign_out)
        displayed.addWidget(self.sign_out)
        self._displayed_remove = QHBoxLayout()
        displayed.addLayout(self._displayed_remove)
        layout.addWidget(self.displayed)
        self.displayed.hide()
        self._others = QVBoxLayout()
        self._others.setSpacing(8)
        layout.addLayout(self._others)
        self._accounts_empty = Message("No saved accounts", "Add an account to sync your profile.", icon="+", inset=True)
        layout.addWidget(self._accounts_empty)
        self.saved_accounts: tuple[Account, ...] = ()
        self.account_actions: dict[tuple[str, int], Button] = {}
        self.account_status = wrapped("")
        self.account_status.hide()
        layout.addWidget(self.account_status)
        self.fallback_notice = Message(inset=True, tone="gold")
        self.fallback_message = self.fallback_notice.body
        self.fallback_status = wrapped("")
        self.fallback_notice.layout().insertWidget(1, self.fallback_status)
        self.retry_vault = Button("Try the Vault Again")
        self.retry_vault.clicked.connect(self._retry_vault)
        self.fallback_notice.add_action(self.retry_vault)
        layout.addWidget(self.fallback_notice)
        row.addWidget(panel, 1, Qt.AlignmentFlag.AlignTop)

        help_card = Panel()
        help_layout = QVBoxLayout(help_card)
        help_layout.setContentsMargins(18, 16, 18, 18)
        help_layout.setSpacing(12)
        help_layout.addWidget(label("Find your Web API key", "heading"))
        for step in ("1. Sign in on RetroAchievements.", "2. Open your account settings.",
                     "3. Copy the Web API key into Add account."):
            help_layout.addWidget(wrapped(step, "body"))
        help_layout.addWidget(wrapped(
            "The key gives access to your account data. TrophyTracker keeps it in the credential vault of "
            "your operating system. If the vault is unavailable, the key stays in the local database and "
            "local backups can contain it. Portable exports never contain it."))
        site = Button("Open RetroAchievements")
        site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://retroachievements.org/")))
        help_layout.addWidget(site, alignment=Qt.AlignmentFlag.AlignLeft)
        row.addWidget(help_card, 1, Qt.AlignmentFlag.AlignTop)
        self._account_pending = False
        self._update_account_actions()
        return body

    def _backup_panel(self) -> QWidget:
        body = QWidget()
        body.setMaximumWidth(760)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        for title, description, action in (
            ("Create local backup", "Saves your accounts, systems, library, progress and lists in a private file "
             "on this computer. Covers you chose are not included.", self._backup),
            ("Restore backup", "Replaces the current data with a backup, after asking for confirmation and "
             "making a safety copy. Covers you chose are not included.", self._restore_backup),
            ("Export portable database", "Creates a single file with your data to take to another computer. "
             "API keys are removed.", self._export),
            ("Import legacy data", "Copies the supported data of an earlier TrophyTracker installation.", self._import),
        ):
            panel = Panel()
            row = QHBoxLayout(panel)
            row.setContentsMargins(18, 18, 18, 18)
            row.setSpacing(20)
            button = Button(title, variant="primary" if action == self._backup else "secondary")
            button.setFixedWidth(300)
            button.clicked.connect(action)
            row.addWidget(button)
            row.addWidget(wrapped(description), 1)
            layout.addWidget(panel)
        self.backup_status = wrapped("")
        layout.addWidget(self.backup_status)
        return body

    def set_restore_handler(self, restore: Callable[[Path], None]) -> None:
        self._restore = restore

    def configure_emulator(self, console_id: int) -> None:
        self.show_section("Systems")
        self.systems.open_editor(console_id)

    def set_display(self, display: Display) -> None:
        self.systems.set_display(display)
        self.sync.set_display(display)
        self._update_account_actions()

    def refresh(self) -> None:
        self._refresh_accounts()
        self.systems.refresh()
        self.sync.read_last_sync()

    def data_changed(self, areas: frozenset[str]) -> None:
        if "accounts" in areas:
            self._refresh_accounts()
        if areas.intersection({"accounts", "progress"}):
            self.sync.read_last_sync()
        if areas.intersection({"accounts", "catalog", "emulators", "roms"}):
            self.systems.refresh()

    def _refresh_accounts(self, *, retried: bool = False) -> None:
        self._accounts_request += 1
        revision = self._accounts_request
        all_accounts = self._services.foundation.accounts.all

        def complete(accounts: tuple[Account, ...]) -> None:
            if revision != self._accounts_request:
                return
            self.saved_accounts = accounts
            self._render_accounts()
            self._show_fallback_notice(accounts, retried=retried)

        self._shell.submit(lambda token: all_accounts(), complete, self._warn)

    def _render_accounts(self) -> None:
        self.account_actions.clear()
        for layout in (self._others, self._displayed_remove):
            while layout.count():
                widget = layout.takeAt(0).widget()
                widget.hide()
                widget.deleteLater()
        self._accounts_empty.setVisible(not self.saved_accounts)
        self.displayed.hide()
        for account in self.saved_accounts:
            remove = Button("Remove", variant="danger", compact=True)
            remove.setAccessibleName(f"Remove {account.username}")
            remove.clicked.connect(lambda _, item=account: self._remove(item))
            self.account_actions["remove", account.id] = remove
            if account.active:
                self._displayed_name.set_full_text(account.username)
                self._displayed_remove.addWidget(remove)
                self.displayed.show()
                if self._avatar_account != account.id:
                    self._draw_avatar(account.username, None)
                continue
            row = QWidget()
            column = QVBoxLayout(row)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(8)
            column.addWidget(divider())
            line = QHBoxLayout()
            line.setSpacing(10)
            picture = QLabel()
            picture.setPixmap(avatar_pixmap(account.username, self.devicePixelRatioF(), size=32))
            line.addWidget(picture)
            line.addWidget(ElidedLabel(account.username, "strong"), 1)
            show = Button("Display", compact=True)
            show.setAccessibleName(f"Display {account.username}")
            show.clicked.connect(lambda _, item=account: self._activate(item))
            self.account_actions["display", account.id] = show
            line.addWidget(show)
            line.addWidget(remove)
            column.addLayout(line)
            self._others.addWidget(row)
        self._update_account_actions()

    def _draw_avatar(self, username: str, image: QImage | None) -> None:
        self._avatar.setPixmap(avatar_pixmap(username, self._avatar.devicePixelRatioF(), size=64, image=image))

    def set_avatar(self, image: QImage | None) -> None:
        """Show the picture the window loaded for the displayed account."""
        account = self._shell.display().account
        self._avatar_account = account.id if account else None
        self._draw_avatar(account.username if account else "", image)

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
        self.fallback_notice.set_message("API key stored in the local database", message)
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
            self.fallback_status.show()
        else:
            self.fallback_status.hide()
        self.fallback_notice.show()
        self.retry_vault.setEnabled(not self._vault_retry_pending)

    def _retry_vault(self) -> None:
        accounts = self._services.foundation.accounts
        self._vault_retry_pending = True
        self._set_account_pending(True)
        self.fallback_status.setText("Trying the credential vault again…")
        self.fallback_status.show()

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
        self._account_pending = pending
        self._update_account_actions()

    def _update_account_actions(self) -> None:
        pending = self._account_pending
        for button in self.account_actions.values():
            button.setEnabled(not pending)
        self.sign_out.setEnabled(self._shell.display().account is not None and not pending)
        for button in (self.add_account, self.save_account, self._cancel_account, self.retry_vault):
            button.setEnabled(not pending)

    def _sign_out(self) -> None:
        self._set_account_pending(True)

        def complete(_: None) -> None:
            self._set_account_pending(False)
            self._accounts_changed()

        self._shell.submit(lambda _: self._services.foundation.accounts.sign_out(),
                           complete, self._account_failed)

    def _save_account(self) -> None:
        if not self._account_dialog.isVisible():
            return
        username, key = self.username.text().strip(), self.key.text().strip()
        if not username or not key:
            self._credential_message.set_message("Credentials needed", "Enter both your username and Web API key.")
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
            self._account_dialog.accept()
            self.account_status.setText("Account saved. Choose Display to see its profile.")
            self.account_status.show()
            self._accounts_changed()

        def failed(error: TrackerError) -> None:
            settle()
            self._credential_message.set_message("Unable to save account", redactor.redact(str(error)))

        self._shell.submit(lambda token: save(username, key, activate=False), complete, failed)

    def _activate(self, account: Account) -> None:
        activate = self._services.foundation.accounts.activate
        self._set_account_pending(True)

        def complete(_: Account) -> None:
            self._set_account_pending(False)
            self._accounts_changed()

        self._shell.submit(lambda token: activate(account.id), complete, self._account_failed)

    def _remove(self, account: Account) -> None:
        account_id, name = account.id, account.username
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

    def job_changed(self, snapshot: JobSnapshot) -> None:
        self.systems.job_changed(snapshot)
        self.sync.job_changed(snapshot)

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
