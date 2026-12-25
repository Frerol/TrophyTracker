"""Home composition, profile synchronization and Continue Playing."""
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import ref

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout, QFileDialog, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar,
    QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ..console_names import console_name
from ..artwork import ArtRequest
from ..diagnostics import redactor
from ..domain import LibraryEntry, ProfileStats, RomCopy
from ..errors import BusyError, RateLimitError, TrackerError
from ..jobs import JobSnapshot
from ..launch import MissingEmulatorError, MissingRomError
from ..ui_shell.components import Button, ModeProgress, Panel, label, search_field, status_pill
from ..ui_shell.console_labels import console_abbreviation
from ..ui_shell.ports import Display, GameRoute, Page, Services, ShellPort
from ..ui_shell.theme import CARD_GAP, PAGE_MARGINS
from .awards import AwardsPage
from .live import ActivityPanel, NowPlayingPanel
from .widgets import ElidedLabel, as_utc, counted, image_slot, pixmap, scroll_area, wrapped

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


def _copy_time(copy: RomCopy) -> float:
    return as_utc(copy.last_launch).timestamp() if copy.last_launch else float("-inf")


def _freshness(timestamp: datetime | None, now: datetime) -> str:
    if timestamp is None:
        return "Never synced"
    seconds = (now - as_utc(timestamp)).total_seconds()
    if seconds < 60:
        return "Last synced just now"
    if seconds < 3600:
        return f"Last synced {int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"Last synced {int(seconds // 3600)} h ago"
    return f"Last synced on {timestamp.date().isoformat()}"


class _ProfileMetric(Panel):
    def __init__(self, name: str, link: Button | None = None) -> None:
        super().__init__()
        self._name = name
        layout = QVBoxLayout(self)
        layout.addWidget(label(name, "caption"))
        self._value = label("", "metric")
        self._missing = label("Not synced yet")
        layout.addWidget(self._value)
        layout.addWidget(self._missing)
        if link is not None:
            layout.addWidget(link, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()

    def set_value(self, value: int | None) -> None:
        text = f"{value:,}" if value is not None else "—"
        self._value.setText(text)
        self._missing.setVisible(value is None)
        description = f"{self._name}, {text if value is not None else 'unavailable, not synced yet'}"
        self.setAccessibleName(description)
        self.setAccessibleDescription(description)


class HomePage(Page):
    def __init__(self, services: Services, shell: ShellPort, explorer: "Explorer") -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._explorer = explorer
        self._display = shell.display()
        self._visible = False
        self._just_activated = False
        self._expanded = False
        self._data = None
        self._version = 0
        self._opportunistic = False
        self._manual_job = None
        self._automatic_job = None
        self._sync_error = ""
        self._sync_limited = False
        self._artwork = []
        self._art_inflight = 0
        self._playing = set()
        self._rows_key = None

        self.setProperty("role", "page")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(CARD_GAP)
        header = QHBoxLayout()
        title = QVBoxLayout()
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
        search = QHBoxLayout()
        self._search = search_field("Search catalog")
        self._search.textChanged.connect(self._search_changed)
        self._search.returnPressed.connect(self._submit_query)
        search.addWidget(self._search, 1)
        self._explore = Button("Explore catalog", variant="chip")
        self._explore.clicked.connect(lambda: self.open_explorer())
        search.addWidget(self._explore)
        lists = Button("Your lists", variant="chip")
        lists.setCheckable(False)
        lists.clicked.connect(self._open_lists)
        search.addWidget(lists)
        self._back = Button("Back to Home", variant="ghost")
        self._back.clicked.connect(self.reset_root)
        search.addWidget(self._back)
        layout.addLayout(search)

        content = QWidget()
        dashboard = QVBoxLayout(content)
        dashboard.setContentsMargins(0, 0, 0, 0)
        dashboard.setSpacing(CARD_GAP)
        metrics = QHBoxLayout()
        metrics.setSpacing(CARD_GAP)
        leaderboard = Button("Leaderboard", variant="ghost", compact=True)
        leaderboard.setStyleSheet("padding-left: 0;")
        leaderboard.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://retroachievements.org/ranking/beaten-games")))
        self._metrics = (
            _ProfileMetric("Points"),
            _ProfileMetric("True points"),
            _ProfileMetric("Beaten games", leaderboard),
            _ProfileMetric("Mastered games"),
        )
        for metric in self._metrics:
            metrics.addWidget(metric, 1)
        dashboard.addLayout(metrics)

        self._pair = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._pair.setSpacing(CARD_GAP)
        continuing = Panel()
        continuing.setFixedHeight(360)
        column = QVBoxLayout(continuing)
        column.addWidget(label("Continue Playing", "heading"))
        self._continue_body = QWidget()
        self._continue_rows = QVBoxLayout(self._continue_body)
        self._continue_rows.setContentsMargins(0, 0, 0, 0)
        self._continue = scroll_area(self._continue_body)
        self._continue.setAccessibleName("Continue Playing")
        self._continue.verticalScrollBar().valueChanged.connect(self._load_visible_art)
        column.addWidget(self._continue, 1)
        self._activity = ActivityPanel(services, shell, self._queue_art)
        self._pair.addWidget(continuing, 2)
        self._pair.addWidget(self._activity, 1)
        dashboard.addLayout(self._pair)
        self._now = NowPlayingPanel(services, shell, self._live_visible, self._read_home)
        dashboard.addWidget(self._now)
        awards = Panel()
        award_column = QVBoxLayout(awards)
        award_column.addWidget(label("Badges and event awards", "heading"))
        self._award_summary = wrapped("")
        self._unread = status_pill("", "gold")
        award_column.addWidget(self._award_summary)
        award_column.addWidget(self._unread, alignment=Qt.AlignmentFlag.AlignLeft)
        self._award_button = Button("View awards")
        self._award_button.clicked.connect(self._open_awards)
        award_column.addWidget(self._award_button, alignment=Qt.AlignmentFlag.AlignLeft)
        dashboard.addWidget(awards)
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
        wide = event.size().width() - PAGE_MARGINS[0] - PAGE_MARGINS[2] >= 880
        self._pair.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)

    def set_display(self, display: Display) -> None:
        if display == self._display:
            return
        self._display = display
        self._version += 1
        self._opportunistic = False
        self._data = None
        self._rows_key = None
        self._sync_error = ""
        self._sync_limited = False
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
        self._just_activated = visible and not self._visible
        self._visible = visible
        self._explorer.set_visible(visible and self._expanded)
        if visible:
            self._timer.start()
            self._header()
            if self._live_visible():
                self._activity.tick()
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
        elif self._live_visible():
            self._activity.tick(force=not self._just_activated)
        self._just_activated = False

    def job_changed(self, snapshot: JobSnapshot) -> None:
        self._explorer.job_changed(snapshot)
        self._header()

    def data_changed(self, areas: frozenset[str]) -> None:
        self._explorer.data_changed(areas)
        if areas & {"accounts", "catalog", "progress", "events", "roms", "emulators", "lists", "artwork"}:
            if "artwork" in areas:
                self._rows_key = None
            self._read_home()

    def _open_lists(self) -> None:
        self._shell.navigate("lists")

    def _show_explorer(self, expanded: bool) -> None:
        self._expanded = expanded
        self.setProperty("catalogExpanded", expanded)
        self._dashboard.setVisible(not expanded)
        self._explorer.setVisible(expanded)
        self._explorer.set_visible(expanded and self._visible)
        self._back.setVisible(expanded)
        self._explore.setChecked(expanded)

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
        self._just_activated = False
        self._header()
        if self._live_visible():
            self._activity.tick()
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
        elif self._sync_error and not manual:
            text = self._sync_error if self._sync_limited else "Unable to sync. Showing cached data."
        self._feedback.setText(text)
        self._feedback.setToolTip(self._sync_error)
        self._feedback.setVisible(bool(text))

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
            self._sync_limited = False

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
            self._sync_limited = False
            self._header()
            self._read_home()
            self._shell.notify_changes(frozenset({"progress", "roms", "events"}))
            if force and self._live_visible():
                self._activity.tick(force=True)
                self._now.tick(force=True)

        def failed(error):
            if force:
                self._manual_job = None
            else:
                self._automatic_job = None
            self._sync_limited = isinstance(error, RateLimitError)
            if force or self._sync_limited:
                self._sync_error = str(error)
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
            return _HomeData(profile, entries, consoles, configured, len(awards) - events, events, len(unread))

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
        values = (profile.points, profile.true_points, profile.games_beaten, profile.games_mastered) if profile else (None,) * 4
        for metric, value in zip(self._metrics, values):
            metric.set_value(value)
        self._metrics[-1].setToolTip(f"Average completion: {profile.average:.1f}%" if profile else "")
        self._award_summary.setText(
            f"{counted(data.badges, 'badge')} · {counted(data.awards, 'event award')}"
            if data and (data.badges or data.awards) else "Sync the profile to load awards.")
        self._set_unread(data.unread if data else 0)
        key = (data.entries, data.consoles, data.configured) if data else None
        if key is not None and key == self._rows_key:
            return
        self._rows_key = key
        scrollbar = self._continue.verticalScrollBar()
        position = scrollbar.value()
        while self._continue_rows.count():
            widget = self._continue_rows.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if data and data.entries:
            for entry in data.entries:
                self._continue_rows.addWidget(self._continue_row(entry, data))
        else:
            message = "Loading your library…" if data is None else "Play a game from Library to see it here."
            if self._display.account is None:
                message = "Choose an account in the sidebar to see your library."
            self._continue_rows.addWidget(wrapped(message))
        self._continue_rows.addStretch()
        self._continue_rows.activate()
        scrollbar.setValue(position)

    def _set_unread(self, unread: int) -> None:
        self._unread.setText(counted(unread, "unread event"))
        self._unread.setVisible(bool(unread))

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
        row = _ContinueGameRow(self._shell, route) if route else Panel()
        layout = QHBoxLayout(row)
        abbreviation = console_abbreviation(entry.console_id, console)
        cover = image_slot(56, abbreviation)
        cover.setToolTip(console)
        layout.addWidget(cover)
        request = ArtRequest("rom", 56, game=entry.game, rom=copy,
                             console_name=console, title=entry.title)
        self._queue_art(cover, request)
        details = QVBoxLayout()
        details.addWidget(ElidedLabel(entry.title))
        details.addWidget(wrapped(console))
        progress = entry.completion
        if progress and progress.unlocked is not None and progress.total is not None:
            bar = ModeProgress("Combined", progress.unlocked, progress.total)
            details.addWidget(bar)
            summary = f"{progress.unlocked}/{progress.total} achievements"
        elif progress:
            summary = f"{progress.percentage:.0f}% complete"
            details.addWidget(wrapped(summary))
            bar = QProgressBar()
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setValue(round(progress.percentage))
            bar.setAccessibleName(summary)
            details.addWidget(bar)
        else:
            summary = "Progress unavailable" if entry.game else "No catalog match · Progress unavailable"
            details.addWidget(wrapped(summary))
        configured = entry.console_id in data.configured
        reason = "" if configured else "Configure an emulator in Settings."
        if reason:
            details.addWidget(wrapped(reason))
        row.setAccessibleName(" · ".join(filter(None, (entry.title, console, summary, reason))))
        layout.addLayout(details, 1)
        play = Button("Play", compact=True)
        play.setAccessibleName(f"Play {entry.title}")
        play.setEnabled(configured)
        play.clicked.connect(lambda: self._play(entry, play))
        layout.addWidget(play)
        if route:
            view = Button("Achievements", compact=True)
            view.clicked.connect(lambda: self._shell.open_game(route))
            layout.addWidget(view)
        else:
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
