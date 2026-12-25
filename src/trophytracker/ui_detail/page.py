"""Shared account, cache and game actions for contextual detail screens."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import QInputDialog, QLabel, QMenu, QVBoxLayout, QWidget

from ..artwork import ArtRequest, ArtworkImage
from ..domain import GameDetail
from ..errors import AuthenticationError, RateLimitError, TrackerError
from ..jobs import Cancellation
from ..launch import LaunchResult
from ..sync.detail import detail_due
from ..ui_shell.components import Button, ElidedLabel, Message, StatusLabel, label
from ..ui_shell.ports import Display, Page, Services, ShellPort
from ..ui_shell.theme import PAGE_MARGINS
from .badges import greyscale, pixmap
from .data import LocalDetail, read_local

if TYPE_CHECKING:
    from .comments import CommentsPanel


def plain(text: str = "", role: str = "secondary") -> QLabel:
    widget = label(text, role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def external(kind: str, identifier: int, page: str = "") -> None:
    QDesktopServices.openUrl(QUrl(f"https://retroachievements.org/{kind}/{identifier}{page}"))


def date_text(value: datetime | None) -> str:
    if value is None:
        return "No unlock date recorded"
    return value.strftime("%Y-%m-%d %H:%M %Z").rstrip()


_ENDPOINT = re.compile(r"\bAPI_[A-Za-z0-9_-]+\.php\b")


def user_error_text(error: TrackerError) -> str:
    """Hide Web API endpoint names while preserving a user-facing reason."""
    return _ENDPOINT.sub("RetroAchievements", str(error)).strip()


def freshness(value: datetime | None) -> str:
    if value is None:
        return "Progress has never been refreshed."
    minutes = max(0, int((datetime.now(UTC) - value).total_seconds() // 60))
    if minutes == 0:
        relative = "just now"
    elif minutes < 60:
        relative = f"{minutes} min ago"
    elif minutes < 1440:
        relative = f"{minutes // 60} h ago"
    else:
        relative = f"{minutes // 1440} d ago"
    return f"Last synced {relative} · {value:%Y-%m-%d %H:%M %Z}"


class DetailPage(Page):
    def __init__(self, services: Services, shell: ShellPort, game_id: int, back_text: str,
                 achievement_id: int | None = None) -> None:
        super().__init__()
        self.services = services
        self.shell = shell
        self.game_id = game_id
        self.achievement_id = achievement_id
        self.display = Display(None, -1)
        self.local: LocalDetail | None = None
        self._visible = False
        self._read: Cancellation | None = None
        self._fetch: Cancellation | None = None
        self._art: Cancellation | None = None
        self._art_request: ArtRequest | None = None
        self._art_image: ArtworkImage | None = None
        self._art_grey = False
        self._art_pixmaps: dict[bool, QPixmap] = {}
        self._play: Cancellation | None = None
        self._list_token: Cancellation | None = None
        self._launch_error = False
        self._installation_read: Cancellation | None = None
        self.comments_panel: CommentsPanel | None = None

        kind, identifier = ("achievement", achievement_id) if achievement_id else ("game", game_id)
        self.layout_main = QVBoxLayout(self)
        self.layout_main.setContentsMargins(*PAGE_MARGINS)
        self.layout_main.setSpacing(16)
        self._back_width = 560 if achievement_id else 220
        self.back_button = Button("", variant="ghost", compact=True)
        self.back_button.setProperty("role", "textAction")
        self._set_back_label(back_text)
        self.back_button.clicked.connect(shell.back)
        self.refresh_button = Button("Refresh progress", compact=True)
        self.refresh_button.clicked.connect(self._explicit_refresh)
        self.refresh_button.setEnabled(False)

        self.fresh = plain()
        self.status = StatusLabel("Detail status", "Loading saved information…")
        self.problem = Message()
        self.retry = Button("Try again", variant="primary", compact=True)
        self.retry.clicked.connect(self._explicit_refresh)
        self.accounts = Button("Open Accounts", variant="primary", compact=True)
        self.accounts.clicked.connect(shell.manage_accounts)
        self.problem.add_action(self.retry)
        self.problem.add_action(self.accounts)
        self.play = Button("Play now" if achievement_id else "Play", variant="primary")
        self.play.clicked.connect(self._launch)
        self.play.hide()
        self.configure = Button("Configure emulator")
        self.configure.clicked.connect(self._configure)
        self.configure.hide()
        self.ra = Button("Open on RA")
        self.ra.setToolTip("Open this page on RetroAchievements in the browser")
        self.ra.clicked.connect(lambda: external(kind, identifier))
        self.comments = Button("Comment on RA", compact=True)
        self.comments.setToolTip("Open the comments on RetroAchievements in the browser to write or reply")
        self.comments.clicked.connect(lambda: external(kind, identifier, "/comments"))
        self.installation = plain()
        self.rom_path = ElidedLabel("", "caption", middle=True)
        self.rom_path.hide()
        self._clock = QTimer(self, interval=60_000)
        self._clock.timeout.connect(self._update_freshness)

    def _set_back_label(self, text: str) -> None:
        self.back_button.setText(self.back_button.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, self._back_width))
        self.back_button.setToolTip(text)
        self.back_button.setAccessibleName(text)

    def set_display(self, display: Display) -> None:
        self.display = display
        self.refresh_button.setEnabled(display.account is not None)

    def set_visible(self, visible: bool) -> None:
        returning = visible and self.local is not None
        self._visible = visible
        if visible:
            self._clock.start()
            if returning:
                self.refresh()
            return
        self._clock.stop()
        for token in (self._read, self._fetch, self._art, self._play, self._list_token, self._installation_read):
            if token is not None:
                token.cancel()
        if self.comments_panel is not None:
            self.comments_panel.stop()
        if self._art is not None:
            self._art_request = None
        self._read = self._fetch = self._art = self._play = self._list_token = self._installation_read = None

    def refresh(self) -> None:
        if self._read is not None:
            self._read.cancel()
        account_id = self.display.account.id if self.display.account else None
        services, game_id = self.services, self.game_id

        def done(local: LocalDetail) -> None:
            if self._read is not request:
                return
            first_open = self.local is None
            self._read = None
            self.local = local
            self._render()
            self._refresh_progress(force=first_open and self.achievement_id is None and local.game.console_id == 101)

        def failed(error: TrackerError) -> None:
            if self._read is request:
                self._read = None
                self.status.setText(str(error))

        request = self.shell.submit(lambda token: read_local(services, account_id, game_id, token),
                                    done, failed, display=self.display)
        self._read = request
        self._load_comments()

    def _load_comments(self, *, force: bool = False) -> None:
        if self._visible and self.comments_panel is not None:
            self.comments_panel.load(self.display, force=force)

    def _show_problem(self, title: str, body: str, *, sign_in: bool = False) -> None:
        self.status.clear()
        self.retry.setVisible(not sign_in)
        self.accounts.setVisible(sign_in)
        self.problem.set_message(title, body)

    def _explicit_refresh(self) -> None:
        self.refresh_local_actions()
        self._refresh_progress(force=True)
        self._load_comments(force=True)

    def _refresh_progress(self, *, force: bool) -> None:
        account = self.display.account
        if not self._visible or self.local is None or self._fetch is not None:
            return
        if account is None:
            self.status.setText("Choose a saved account in Settings to refresh progress.")
            return
        if not force and not detail_due(self.local.progress, datetime.now(UTC)):
            self.status.clear()
            return
        self.problem.set_message("", "")
        self.status.setText("Refreshing from RetroAchievements…")
        self.refresh_button.setEnabled(False)
        sync, game_id, account_id = self.services.sync, self.game_id, account.id

        def done(progress: GameDetail) -> None:
            if self._fetch is not request:
                return
            self._fetch = None
            self.refresh_button.setEnabled(True)
            self.local = replace(self.local, progress=progress)
            self.status.clear()
            self._render()
            if self.local.game.console_id == 101:
                self.shell.notify_changes(frozenset({"events", "progress"}))

        def failed(error: TrackerError) -> None:
            if self._fetch is not request:
                return
            self._fetch = None
            self.refresh_button.setEnabled(True)
            title = "Could not refresh progress"
            message = user_error_text(error)
            sign_in = isinstance(error, AuthenticationError)
            if sign_in:
                title = "API key not accepted"
                message = ("RetroAchievements could not authenticate this account. "
                           "Check its API key in Settings.")
            elif isinstance(error, RateLimitError):
                title = "RetroAchievements asked to wait"
            progress = self.local.progress
            if not progress.achievements and progress.checked_at is None:
                message += " The achievement list is not available offline."
            else:
                message += " The saved information below is still available."
            self._show_problem(title, message, sign_in=sign_in)

        request = self.shell.submit(lambda token: sync.game_detail(account_id, game_id, token, force=force),
                                    done, failed, display=self.display)
        self._fetch = request

    def _update_freshness(self) -> None:
        self.fresh.setText(freshness(self.local.progress.checked_at if self.local else None))

    def _render(self) -> None:
        self._update_freshness()
        self._render_installation()

    def _render_installation(self) -> None:
        local = self.local
        if local is None:
            return
        self.play.setVisible(local.installed and local.emulator is not None)
        self.play.setEnabled(self._play is None)
        self.configure.setVisible(local.installed and (local.emulator is None or self._launch_error))
        if local.copy is None:
            message = "This game is not in your library."
        elif not local.installed:
            message = "ROM file unavailable. Check that its folder or drive is connected, then refresh."
        elif local.emulator is None:
            message = "No emulator configured."
        else:
            message = f"Emulator: {local.emulator.flatpak_id or local.emulator.executable.name}"
        self.installation.setText(message)
        self.rom_path.setVisible(local.copy is not None)
        if local.copy is not None:
            self.rom_path.set_full_text(str(local.copy.path))

    def _configure(self) -> None:
        if self.local and self.local.copy:
            self.shell.configure_emulator(self.local.copy.console_id)

    def _launch(self) -> None:
        account = self.display.account
        if account is None or self._play is not None:
            return
        self.play.setEnabled(False)
        launch, game_id, account_id = self.services.launch, self.game_id, account.id

        def work(token: Cancellation) -> LaunchResult:
            token.check()
            return launch.play_game(account_id, game_id)

        def done(result: LaunchResult) -> None:
            if self._play is not request:
                return
            self._play = None
            self._launch_error = False
            self._render_installation()
            self.status.setText("Game started." if result.recency_saved
                                else "Game started. Launch history could not be saved.")
            self.shell.notify_changes(frozenset({"roms", "session"}))

        def failed(error: TrackerError) -> None:
            if self._play is not request:
                return
            self._play = None
            self._launch_error = True
            self._render_installation()
            self.status.setText(str(error))
            self.refresh_local_actions()

        request = self.shell.submit(work, done, failed, display=self.display)
        self._play = request

    def refresh_local_actions(self) -> None:
        account = self.display.account
        services, game_id = self.services, self.game_id

        if self._installation_read is not None:
            self._installation_read.cancel()

        def done(local: LocalDetail) -> None:
            if self._installation_read is request and self.local:
                self._installation_read = None
                self.local = replace(self.local, copy=local.copy, installed=local.installed, emulator=local.emulator)
                self._render_installation()

        def failed(error: TrackerError) -> None:
            if self._installation_read is request:
                self._installation_read = None

        request = self.shell.submit(
            lambda token: read_local(services, account.id if account else None, game_id, token),
            done, failed, display=self.display,
        )
        self._installation_read = request

    def _art_pixmap(self, grey: bool) -> QPixmap | None:
        image = self._art_image
        if image is None:
            return None
        cached = self._art_pixmaps.get(grey)
        if cached is None:
            cached = pixmap(greyscale(image) if grey else image)
            self._art_pixmaps[grey] = cached
        return cached

    def _load_art(self, widget: QLabel, request: ArtRequest | None, fallback: str, *,
                  grey: bool = False) -> None:
        self._art_grey = grey
        if request is None:
            if self._art is not None:
                self._art.cancel()
                self._art = None
            self._art_request = None
            self._art_image = None
            self._art_pixmaps.clear()
            widget.setText(fallback)
            return
        if request == self._art_request:
            if self._art_image is not None:
                rendered = self._art_pixmap(grey)
                if rendered is not None:
                    widget.setPixmap(rendered)
            return
        if self._art is not None:
            self._art.cancel()
        self._art_request = request
        self._art_image = None
        self._art_pixmaps.clear()
        widget.setText(fallback)
        artwork = self.services.artwork

        def done(image: ArtworkImage | None) -> None:
            if self._art is token:
                self._art = None
                self._art_image = image
                self._art_pixmaps.clear()
                if image is not None:
                    rendered = self._art_pixmap(self._art_grey)
                    if rendered is not None:
                        widget.setPixmap(rendered)

        token = self.shell.submit(lambda cancel: artwork.load(request, cancel),
                                  done, lambda error: done(None), display=self.display)
        self._art = token

    def add_to_list(self, anchor: QWidget) -> None:
        account = self.display.account
        if account is None or self._list_token is not None:
            return
        lists, account_id, game_id = self.services.foundation.lists, account.id, self.game_id

        def show(definitions) -> None:
            if self._list_token is not read:
                return
            self._list_token = None
            menu = QMenu(anchor)
            menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            for definition in definitions:
                if not definition.blocked:
                    action = menu.addAction(definition.name)
                    action.triggered.connect(lambda checked=False, identifier=definition.id: save(identifier))
            menu.addAction("New list…", create)
            menu.popup(anchor.mapToGlobal(anchor.rect().bottomLeft()))

        def create() -> None:
            name, accepted = QInputDialog.getText(self, "New list", "List name")
            if accepted and self._visible and self.display == self.shell.display():
                save(None, name)

        def save(list_id: int | None, name: str = "") -> None:
            if not self._visible or self._list_token is not None:
                return
            database = self.services.foundation.database

            def work(token: Cancellation) -> None:
                token.check()
                with database.transaction(write=True):
                    identifier = list_id if list_id is not None else lists.create(account_id, name).id
                    lists.add(account_id, identifier, game_id)

            def done(_result: None) -> None:
                if self._list_token is write:
                    self._list_token = None
                    self.status.setText("Game added to list.")
                    self.shell.notify_changes(frozenset({"lists"}))

            def write_failed(error: TrackerError) -> None:
                if self._list_token is write:
                    failed(error)

            write = self.shell.submit(work, done, write_failed, display=self.display)
            self._list_token = write

        def failed(error: TrackerError) -> None:
            if self._visible:
                self._list_token = None
                self.status.setText(str(error))

        def load_failed(error: TrackerError) -> None:
            if self._list_token is read:
                failed(error)

        read = self.shell.submit(lambda token: lists.definitions(account_id), show, load_failed,
                                 display=self.display)
        self._list_token = read
