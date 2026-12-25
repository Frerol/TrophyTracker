"""Home composition, profile synchronization and Continue Playing."""
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import ref

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout, QFileDialog, QHBoxLayout, QLabel, QMenu, QMessageBox,
    QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ..console_names import console_name
from ..artwork import ArtRequest
from ..diagnostics import redactor
from ..domain import Award, LibraryEntry, ProfileStats, RomCopy
from ..errors import AuthenticationError, BusyError, Cancelled, RateLimitError, TrackerError
from ..jobs import JobSnapshot
from ..launch import MissingEmulatorError, MissingRomError
from ..ui_shell.components import (
    Button, ElidedLabel, IconTile, Message, MetricCard, Panel, label,
    TitleLink, progress_bar, search_field, status_pill, wrapped,
)
from ..ui_shell.console_icons import console_tile
from ..ui_shell.ports import Display, GameRoute, Page, Services, ShellPort
from ..ui_shell.theme import CARD_GAP, PAGE_MARGINS
from .awards import AwardsPage
from .live import ActivityPanel, NowPlayingPanel
from ..ui_shell.times import as_utc, relative_time
from .widgets import counted, pixmap, scroll_area

if TYPE_CHECKING:
    from ..ui_catalog import Explorer


class _ContinueGameRow(Panel):
    def __init__(self, shell: ShellPort, route: GameRoute) -> None:
        super().__init__()
        self._shell = shell
        self._route = route

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._shell.open_game(self._route)
            event.accept()
            return
        super().mouseReleaseEvent(event)


@dataclass(frozen=True, slots=True)
class _HomeData:
    profile: ProfileStats | None
    entries: tuple[LibraryEntry, ...]
    consoles: dict[int, str]
    configured: frozenset[int]
    badges: int
    awards: int
    unread: int
    award_preview: tuple[Award, ...]


def _copy_time(copy: RomCopy) -> float:
    return as_utc(copy.last_launch).timestamp() if copy.last_launch else float("-inf")


_CONTINUE_PREVIEW = 5


def _award_style(award: Award) -> tuple[str, str]:
    """Colour an award by the kind the service reports, and name that kind."""
    if award.event:
        return "badgeTurquoise", "Event"
    kind = (award.kind or "").casefold()
    if "mastery" in kind:
        return "badgeGold", "Mastery"
    if "beaten" in kind:
        return "badgeSilver", "Game beaten"
    return "badgeBronze", award.kind or "Site award"


def _freshness(timestamp: datetime | None, now: datetime) -> str:
    if timestamp is None:
        return "Never synced"
    if (as_utc(now) - as_utc(timestamp)).total_seconds() >= 86400:
        return f"Last synced on {as_utc(timestamp):%Y-%m-%d}"
    return f"Last synced {relative_time(timestamp, now)}"


class HomePage(Page):
    def __init__(self, services: Services, shell: ShellPort, explorer: "Explorer") -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._explorer = explorer
        self._display = shell.display()
        self._visible = False
        self._expanded = False
        self._data = None
        self._version = 0
        self._opportunistic = False
        self._manual_job = None
        self._automatic_job = None
        self._sync_error = ""
        self._sync_error_title = ""
        self._artwork = []
        self._art_inflight = 0
        self._playing = set()
        self._rows_key = None
        self._show_every_game = False

        self.setProperty("role", "page")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(CARD_GAP)
        header = QHBoxLayout()
        title = QVBoxLayout()
        title.setSpacing(0)
        title.addWidget(label("Home", "title"))
        self._fresh = label("")
        title.addWidget(self._fresh)
        header.addLayout(title, 1)
        self._sync_button = Button("Sync Profile", variant="primary")
        self._sync_button.clicked.connect(lambda: self._sync_profile(force=True))
        header.addWidget(self._sync_button)
        self._cancel_sync = Button("Cancel sync", compact=True)
        self._cancel_sync.clicked.connect(self._cancel_profile)
        header.addWidget(self._cancel_sync)
        layout.addLayout(header)
        self._feedback = wrapped("")
        layout.addWidget(self._feedback)
        self._sync_message = Message(tone="gold")
        layout.addWidget(self._sync_message)
        retry = Button("Sync Profile", variant="quiet", compact=True)
        retry.clicked.connect(lambda: self._sync_profile(force=True))
        self._sync_message.add_action(retry)
        self._retry_sync = retry
        self._fix_account = Button("Open Accounts", variant="quiet", compact=True)
        self._fix_account.clicked.connect(lambda: self._shell.manage_accounts())
        self._sync_message.add_action(self._fix_account)
        self._search_row = QWidget()
        search = QHBoxLayout(self._search_row)
        search.setContentsMargins(0, 0, 0, 0)
        search.setSpacing(8)
        self._search = search_field("Search catalog")
        self._search.textChanged.connect(self._search_changed)
        self._search.returnPressed.connect(self._submit_query)
        search.addWidget(self._search, 1)
        self._back = Button("Back to Home", variant="quiet")
        self._back.clicked.connect(self.reset_root)
        search.addWidget(self._back)
        layout.addWidget(self._search_row)

        content = QWidget()
        dashboard = QVBoxLayout(content)
        dashboard.setContentsMargins(0, 0, 0, 0)
        dashboard.setSpacing(CARD_GAP)
        metrics = QHBoxLayout()
        metrics.setSpacing(CARD_GAP)
        leaderboard = Button("Leaderboard", variant="ghost", compact=True)
        leaderboard.setProperty("role", "textAction")
        leaderboard.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://retroachievements.org/ranking/beaten-games")))
        self._metrics = (
            MetricCard("Points", None),
            MetricCard("True points", None),
            MetricCard("Beaten games", None, action=leaderboard),
            MetricCard("Mastered games", None),
        )
        for metric in self._metrics:
            metrics.addWidget(metric, 1)
        dashboard.addLayout(metrics)

        self._now = NowPlayingPanel(services, shell, self._live_visible, self._read_home, self._queue_art)
        self._featured = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._featured.setSpacing(CARD_GAP)
        self._featured.addWidget(self._now, 52)
        awards = Panel()
        award_column = QVBoxLayout(awards)
        award_column.setContentsMargins(16, 14, 16, 14)
        award_column.setSpacing(8)
        award_header = QHBoxLayout()
        award_header.addWidget(wrapped("Badges and event awards", "heading"), 1)
        self._award_button = Button("View awards", variant="pill")
        self._award_button.clicked.connect(self._open_awards)
        award_header.addWidget(self._award_button)
        award_column.addLayout(award_header)
        self._award_summary = wrapped("")
        self._unread = status_pill("", "gold")
        award_column.addWidget(self._award_summary)
        self._award_tiles = QHBoxLayout()
        self._award_tiles.setSpacing(8)
        award_column.addLayout(self._award_tiles)
        award_column.addWidget(self._unread, alignment=Qt.AlignmentFlag.AlignLeft)
        award_column.addStretch()
        self._shown_awards = ()
        self._featured.addWidget(awards, 48)
        dashboard.addLayout(self._featured)

        self._pair = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._pair.setSpacing(CARD_GAP)
        self._continuing = Panel()
        column = QVBoxLayout(self._continuing)
        column.setContentsMargins(16, 14, 16, 14)
        column.setSpacing(12)
        column.addWidget(label("Continue Playing", "heading"))
        self._continue_rows = QVBoxLayout()
        self._continue_rows.setSpacing(10)
        column.addLayout(self._continue_rows)
        self._all_games = Button("", variant="quiet", compact=True)
        self._all_games.setProperty("role", "textAction")
        self._all_games.clicked.connect(self._toggle_games)
        column.addWidget(self._all_games, alignment=Qt.AlignmentFlag.AlignLeft)
        column.addStretch()
        self._activity = ActivityPanel(services, shell, self._queue_art)
        self._pair.addWidget(self._continuing, 66)
        self._pair.addWidget(self._activity, 34)
        dashboard.addLayout(self._pair)
        dashboard.addStretch()
        self._dashboard = scroll_area(content)
        self._dashboard.verticalScrollBar().valueChanged.connect(self._load_visible_art)
        layout.addWidget(self._dashboard, 1)
        explorer.search.hide()
        layout.addWidget(explorer, 1)
        explorer.query_changed.connect(self._mirror_query)
        explorer.set_display(self._display)

        self._timer = QTimer(self, interval=200)
        self._timer.timeout.connect(self._tick)
        self._show_explorer(False)
        self._render_home()
        self._header()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        width = event.size().width() - PAGE_MARGINS[0] - PAGE_MARGINS[2]
        direction = QBoxLayout.Direction.LeftToRight if width >= 710 else QBoxLayout.Direction.TopToBottom
        self._pair.setDirection(direction)
        self._featured.setDirection(direction)
        self._fit_awards()

    def set_display(self, display: Display) -> None:
        if display == self._display:
            return
        self._display = display
        self._version += 1
        self._opportunistic = False
        self._data = None
        self._rows_key = None
        self._show_every_game = False
        self._sync_error = ""
        self._sync_error_title = ""
        self._manual_job = self._automatic_job = None
        self._playing.clear()
        self._artwork.clear()
        self._art_inflight = 0
        self._explorer.set_display(display)
        self._activity.reset(display)
        self._now.reset(display)
        self.reset_root()
        self._render_home()
        self._header()

    def set_visible(self, visible: bool) -> None:
        self._visible = visible
        self._explorer.set_visible(visible and self._expanded)
        if visible:
            self._timer.start()
            self._header()
            if self._live_visible():
                self._now.tick()
        else:
            self._timer.stop()

    def reset_root(self) -> None:
        with QSignalBlocker(self._search):
            self._search.clear()
        self._explorer.set_query("")
        self._show_explorer(False)

    def open_explorer(self, text: str = "") -> None:
        if text:
            with QSignalBlocker(self._search):
                self._search.setText(text)
        self._explorer.set_query(self._search.text())
        self._show_explorer(True)
        self._explorer.reload(immediate=True)
        self._search.setFocus()

    def refresh(self) -> None:
        self._read_home(opportunistic=self._visible)
        if self._expanded:
            self._explorer.refresh()

    def job_changed(self, snapshot: JobSnapshot) -> None:
        self._explorer.job_changed(snapshot)
        self._header()

    def data_changed(self, areas: frozenset[str]) -> None:
        self._explorer.data_changed(areas)
        if areas & {"accounts", "catalog", "progress", "events", "roms", "emulators", "lists", "artwork"}:
            if "artwork" in areas:
                self._rows_key = None
            self._read_home()

    def _show_explorer(self, expanded: bool) -> None:
        self._expanded = expanded
        self.setProperty("catalogExpanded", expanded)
        self._dashboard.setVisible(not expanded)
        self._explorer.setVisible(expanded)
        self._explorer.set_visible(expanded and self._visible)
        self._search_row.setVisible(expanded)

    def _search_changed(self, text: str) -> None:
        was_expanded = self._expanded
        self._explorer.set_query(text)
        self._show_explorer(bool(text.strip()))
        if self._expanded and not was_expanded:
            self._explorer.reload(immediate=True)

    def _mirror_query(self, text: str) -> None:
        if not self._expanded:
            return
        with QSignalBlocker(self._search):
            self._search.setText(text)
        if not text.strip():
            self._show_explorer(False)

    def _submit_query(self) -> None:
        if self._expanded or self._search.text().strip():
            self.open_explorer()

    def _live_visible(self) -> bool:
        return self._visible and not self._expanded and not self.window().isMinimized()

    def _tick(self) -> None:
        self._header()
        if self._live_visible():
            self._activity.drain()
            self._now.tick()
            self._load_visible_art()

    def _header(self) -> None:
        account = self._display.account
        profile = self._data.profile if self._data else None
        timestamp = profile.synced_at if profile and profile.synced_at else account.last_sync if account else None
        self._fresh.setText(_freshness(timestamp, datetime.now(UTC)) if account else "No account selected")
        active = self._services.foundation.jobs.active()
        manual = self._manual_job is not None
        handle = self._manual_job or self._automatic_job
        own = active is not None and handle is not None and active.id == handle.id
        self._sync_button.setText("Syncing…" if manual else "Sync Profile")
        self._sync_button.setEnabled(account is not None and active is None and not manual)
        self._cancel_sync.setVisible(own)
        text = ""
        if own and active.progress and active.progress.detail:
            text = active.progress.detail
        elif active is not None and not own:
            text = f"{active.name} is running."

        self._feedback.setText(text)
        self._feedback.setVisible(bool(text))
        body = "Saved data is still available."
        if self._sync_error_title == "API key rejected":
            body += " Check your saved credentials in Settings."
        elif self._sync_error_title == "RetroAchievements rate limit":
            body += " " + self._sync_error
        if self._sync_error_title and not manual:
            self._sync_message.set_message(self._sync_error_title, body)
        else:
            self._sync_message.hide()
        self._sync_message.setToolTip(self._sync_error)
        rejected = self._sync_error_title == "API key rejected"
        self._fix_account.setVisible(rejected)
        self._retry_sync.setVisible(not rejected and self._sync_error_title != "RetroAchievements rate limit")
        self._retry_sync.setEnabled(account is not None and active is None)

    def _cancel_profile(self) -> None:
        handle = self._manual_job or self._automatic_job
        if handle is not None:
            handle.cancel()

    def _sync_profile(self, *, force: bool) -> None:
        account = self._display.account
        if account is None or self._services.foundation.jobs.active() is not None:
            return
        data = self._data
        if not force and data and data.profile and not data.profile.is_stale(datetime.now(UTC)):
            return
        sync, library = self._services.sync, self._services.library
        if force:
            self._sync_error = ""
            self._sync_error_title = ""

        def work(ctx):
            result = sync.profile(ctx, force=force)
            if force:
                library.purge_stale(account.id, ctx.token)
            return result

        def done(_result):
            if force:
                self._manual_job = None
            else:
                self._automatic_job = None
            self._sync_error = ""
            self._sync_error_title = ""
            self._header()
            self._read_home()
            self._shell.notify_changes(frozenset({"progress", "roms", "events"}))
            if force and self._live_visible():
                self._now.tick(force=True)

        def failed(error):
            if force:
                self._manual_job = None
            else:
                self._automatic_job = None
            if isinstance(error, RateLimitError):
                self._sync_error_title = "RetroAchievements rate limit"
            elif force and isinstance(error, AuthenticationError):
                self._sync_error_title = "API key rejected"
            elif force and not isinstance(error, Cancelled):
                self._sync_error_title = "Unable to sync profile"
            if self._sync_error_title:
                self._sync_error = redactor.redact(str(error))
            self._header()

        try:
            handle = self._shell.coordinate("Sync profile", work, done, failed, display=self._display)
        except BusyError:
            self._header()
        except TrackerError as error:
            failed(error)
        else:
            if force:
                self._manual_job = handle
            else:
                self._automatic_job = handle
            self._header()

    def _read_home(self, *, opportunistic: bool = False) -> None:
        account = self._display.account
        if account is None:
            return
        self._version += 1
        self._opportunistic |= opportunistic
        version = self._version
        foundation = self._services.foundation

        def read(token):
            token.check()
            with foundation.database.transaction():
                profile = foundation.progress.profile(account.id)
                awards = foundation.progress.awards(account.id)
                unread = foundation.progress.notices(account.id, kind="event", unread_only=True)
                consoles = {item.id: item.name for item in foundation.catalog.consoles()}
                configured = frozenset(item.console_id for item in foundation.emulators.all())
                entries = foundation.roms.continue_playing(account.id, 50)
            events = sum(item.event for item in awards)
            return _HomeData(profile, entries, consoles, configured, len(awards) - events, events, len(unread), awards[:4])

        def done(data):
            if version == self._version:
                self._data = data
                self._render_home()
                self._header()
                opportunistic, self._opportunistic = self._opportunistic, False
                if opportunistic and self._visible:
                    self._sync_profile(force=False)

        def failed(error):
            if version == self._version:
                self._opportunistic = False
                if self._data is None:
                    self._award_summary.setText("Unable to load cached Home data.")
                    self._award_summary.setToolTip(str(error))

        self._shell.submit(read, done, failed, display=self._display)

    def _render_home(self) -> None:
        data = self._data
        profile = data.profile if data else None
        if profile:
            for metric, value, note in zip(self._metrics, (
                profile.points, profile.true_points, profile.games_beaten, profile.games_mastered,
            ), ("Hardcore", "Weighted by rarity", "", f"{profile.average:.1f}% average completion")):
                metric.set_value(value, note)
        else:
            for metric in self._metrics:
                metric.set_value(None)
        self._award_summary.setText(
            f"{counted(data.badges, 'badge')} · {counted(data.awards, 'event award')}"
            if data and (data.badges or data.awards) else "Sync the profile to load awards.")
        self._render_awards(data.award_preview if data else ())
        self._set_unread(data.unread if data else 0)
        key = (data.entries, data.consoles, data.configured) if data else None
        if key is not None and key == self._rows_key:
            return
        self._rows_key = key
        while self._continue_rows.count():
            widget = self._continue_rows.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if data and data.entries:
            shown = data.entries if self._show_every_game else data.entries[:_CONTINUE_PREVIEW]
            for entry in shown:
                self._continue_rows.addWidget(self._continue_row(entry, data))
        else:
            if self._display.account is None:
                empty = Message("No account selected", "Choose or add an account to see your library.",
                                icon="?", inset=True)
                action = Button("Open Accounts", variant="quiet", compact=True)
                action.clicked.connect(lambda: self._shell.manage_accounts())
                empty.add_action(action)
                self._continue_rows.addWidget(empty)
            elif data is None:
                self._continue_rows.addWidget(wrapped("Loading your library…"))
            else:
                empty = Message("No games to continue", "Play a game from Library to see it here.",
                                icon="▱", inset=True)
                action = Button("Open Library", variant="quiet", compact=True)
                action.clicked.connect(lambda: self._shell.navigate("library"))
                empty.add_action(action)
                self._continue_rows.addWidget(empty)
        total = len(data.entries) if data else 0
        self._all_games.setText("Show less" if self._show_every_game else f"Show all ({total})")
        self._all_games.setAccessibleName("Show fewer games to continue" if self._show_every_game
                                          else f"Show all {total} games to continue")
        self._all_games.setVisible(total > _CONTINUE_PREVIEW)

    def _toggle_games(self) -> None:
        self._show_every_game = not self._show_every_game
        self._rows_key = None
        self._render_home()

    def _render_awards(self, awards: tuple[Award, ...]) -> None:
        if awards == self._shown_awards:
            return
        self._shown_awards = awards
        while self._award_tiles.count():
            widget = self._award_tiles.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        for award in awards:
            item = QWidget()
            tone, kind = _award_style(award)
            item.setAccessibleName(f"{award.name}, {kind}")
            column = QVBoxLayout(item)
            column.setContentsMargins(0, 1, 0, 0)
            column.setSpacing(5)
            badge = IconTile("★", 52, tone=tone)
            column.addWidget(badge, alignment=Qt.AlignmentFlag.AlignHCenter)
            if award.icon:
                self._queue_art(badge, ArtRequest("award", 48, fragment=award.icon))
            name = wrapped(award.name, "awardName")
            name.setToolTip(award.name)
            name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            column.addWidget(name)
            caption = wrapped(kind, "caption")
            caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            column.addWidget(caption)
            column.addStretch()
            self._award_tiles.addWidget(item, 1)
        self._fit_awards()

    def _set_unread(self, unread: int) -> None:
        self._unread.setText(counted(unread, "unread event"))
        self._unread.setVisible(bool(unread))

    def _fit_awards(self) -> None:
        """Three tiles fit beside Now Playing in the narrowest side-by-side layout."""
        narrow = self._featured.direction() == QBoxLayout.Direction.LeftToRight and self.width() < 860
        for index in range(3, self._award_tiles.count()):
            self._award_tiles.itemAt(index).widget().setVisible(not narrow)

    def _open_awards(self) -> None:
        page = AwardsPage(self._services, self._shell)
        page.events_read.connect(self._events_read)
        self._shell.open_detail(page)

    def _events_read(self) -> None:
        if self._data is not None:
            self._data = replace(self._data, unread=0)
        self._set_unread(0)
        self._read_home()

    def _continue_row(self, entry: LibraryEntry, data: _HomeData) -> QWidget:
        console = console_name(entry.console_id, data.consoles.get(entry.console_id))
        copy = max(entry.copies, key=_copy_time)
        route = GameRoute(entry.game.id) if entry.game else None
        row = _ContinueGameRow(self._shell, route) if route else QWidget()
        row.setProperty("role", "playingRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        cover = console_tile(entry.console_id, console, 44)
        cover.setToolTip(console)
        layout.addWidget(cover)
        request = ArtRequest("rom", 44, game=entry.game, rom=copy,
                             console_name=console, title=entry.title)
        self._queue_art(cover, request)
        details = QVBoxLayout()
        details.setSpacing(1)
        if route:
            title = TitleLink(entry.title)
            title.setAccessibleName(f"View achievements for {entry.title}")
            title.clicked.connect(lambda: self._shell.open_game(route))
            details.addWidget(title)
        else:
            details.addWidget(ElidedLabel(entry.title, "strong"))
        details.addWidget(ElidedLabel(console, "secondary"))
        count = None
        progress = entry.completion
        if progress:
            known = progress.unlocked is not None and progress.total is not None
            summary = (f"{progress.unlocked}/{progress.total} achievements" if known
                       else f"{progress.percentage:.0f}% complete")
            if known:
                number = f"{progress.unlocked}/{progress.total}"
            else:
                number = f"{progress.percentage:.0f}%"
            count = label(number)
            count.setToolTip(summary)
            count.setAccessibleName(summary)
            bar = progress_bar(summary)
            bar.setValue(round(progress.percentage))
            details.addSpacing(3)
            details.addWidget(bar)
        elif entry.game:
            summary = "Progress unavailable"
            details.addWidget(label(summary))
        else:
            summary = "No catalog match · Progress unavailable"
            details.addWidget(wrapped(summary))
        configured = entry.console_id in data.configured
        reason = "" if configured else "Configure an emulator in Settings."
        if reason:
            details.addWidget(wrapped(reason))
        row.setAccessibleName(" · ".join(filter(None, (entry.title, console, summary, reason))))
        layout.addLayout(details, 1)
        if count is not None:
            count.setMinimumWidth(44)
            count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(count)
        play = Button("Play", variant="primary", compact=True)
        play.setAccessibleName(f"Play {entry.title}")
        play.setEnabled(configured)
        play.clicked.connect(lambda: self._play(entry, play))
        layout.addWidget(play)
        if not route:
            more = Button("…", compact=True)
            more.setAccessibleName(f"More actions for {entry.title}")
            menu = QMenu(more)
            menu.addAction("Choose cover", lambda: self._choose_cover(copy.id))
            menu.addAction("Remove from Library", lambda: self._forget(copy.id))
            more.setMenu(menu)
            layout.addWidget(more)
        return row

    def _play(self, entry: LibraryEntry, button: Button) -> None:
        account = self._display.account
        launch = self._services.launch
        if account is None:
            return
        game_id = entry.game.id if entry.game else None
        rom_id = entry.copies[0].id
        key = (game_id, None if game_id is not None else rom_id)
        if key in self._playing:
            return
        self._playing.add(key)
        button.setEnabled(False)

        def work(token) -> int | Path | None:
            token.check()
            try:
                if game_id is None:
                    launch.play_copy(account.id, rom_id)
                else:
                    launch.play_game(account.id, game_id)
            except MissingRomError as error:
                return error.path
            except MissingEmulatorError as error:
                return error.console_id
            return None

        def finish():
            self._playing.discard(key)
            if isValid(button):
                button.setEnabled(True)

        def done(guard: int | Path | None):
            if isinstance(guard, int):
                failed(MissingEmulatorError(guard))
                return
            if isinstance(guard, Path):
                failed(MissingRomError(guard))
                return
            finish()
            self._shell.notify_changes(frozenset({"roms"}))
            self._now.tick(force=True, after_launch=True)

        def failed(error):
            finish()
            if isinstance(error, MissingEmulatorError):
                if self._confirm("Emulator required", f"{redactor.redact(str(error))}\nOpen emulator settings?"):
                    self._shell.configure_emulator(error.console_id)
            elif isinstance(error, MissingRomError):
                missing = next((copy for copy in entry.copies if copy.path == error.path), None)
                if missing is not None:
                    if self._confirm("ROM file missing", f"{redactor.redact(str(error))}\nRemove this entry from Library?"):
                        self._forget(missing.id)
                else:
                    self._warn("Unable to play", error)
            else:
                self._warn("Unable to play", error)

        self._shell.submit(work, done, failed, display=self._display)

    def _choose_cover(self, rom_id: int) -> None:
        display = self._display
        if display.account is None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose cover", "", "Images (*.png *.jpg *.jpeg *.bmp *.gif)")
        if not filename or display != self._display:
            return
        artwork = self._services.artwork
        self._shell.submit(lambda token: artwork.choose_cover(display.account.id, rom_id, Path(filename), token),
                           lambda _: self._shell.notify_changes(frozenset({"artwork"})),
                           lambda error: self._warn("Unable to choose cover", error), display=display)

    def _forget(self, rom_id: int) -> None:
        account = self._display.account
        if account is None:
            return
        roms = self._services.foundation.roms

        def work(token):
            token.check()
            return roms.forget_copy(account.id, rom_id)

        self._shell.submit(work, lambda _: self._shell.notify_changes(frozenset({"roms"})),
                           lambda error: self._warn("Unable to remove entry", error), display=self._display)

    def _confirm(self, title: str, message: str) -> bool:
        return QMessageBox.question(self, title, message, QMessageBox.StandardButton.Yes |
                                    QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def _warn(self, title: str, error: TrackerError) -> None:
        QMessageBox.warning(self, title, redactor.redact(str(error)))

    def _queue_art(self, target: QLabel, request: ArtRequest) -> None:
        self._artwork.append((ref(target), request))

    def _load_visible_art(self, _value: int = 0) -> None:
        if not self._live_visible():
            return
        pending, self._artwork = self._artwork, []
        for target_ref, request in pending:
            target = target_ref()
            if target is None or not isValid(target):
                continue
            if self._art_inflight < 8 and target.isVisible() and not target.visibleRegion().isEmpty():
                self._load_art(target_ref, request)
            else:
                self._artwork.append((target_ref, request))

    def _load_art(self, target_ref, request: ArtRequest) -> None:
        artwork = self._services.artwork
        display = self._display
        self._art_inflight += 1

        def done(image):
            if display != self._display:
                return
            self._art_inflight -= 1
            target = target_ref()
            if image is not None and target is not None and isValid(target):
                target.setPixmap(pixmap(image))

        try:
            self._shell.submit(lambda token: artwork.load(request, token), done,
                               lambda error: done(None), display=display)
        except TrackerError:
            done(None)


def create_home(services: Services, shell: ShellPort, explorer: "Explorer") -> HomePage:
    return HomePage(services, shell, explorer)
