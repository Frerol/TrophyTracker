"""Home live views: requested followed-user activity and scheduled game checks."""
from dataclasses import replace
from datetime import UTC, datetime
from queue import Empty, SimpleQueue
from time import monotonic
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QHBoxLayout, QTabWidget, QVBoxLayout, QWidget

from ..artwork import ArtRequest
from ..diagnostics import redactor
from ..domain import Game
from ..errors import AuthenticationError, RateLimitError, TrackerError
from ..jobs import Cancellation
from ..launch.cores import core_display_name
from ..launch.discovery import emulator_display_name
from ..sync import ActivityCard, ActivityResult, NowPlayingResult
from ..ui_shell.components import Button, ElidedLabel, IconTile, Message, Panel, label, progress_bar, wrapped
from ..ui_shell.console_icons import console_tile
from ..ui_shell.times import as_utc, exact_time, relative_time
from .widgets import image_slot
from ..ui_shell.ports import Display, Services, ShellPort


_ACTIVITY_PREVIEW = 3


class ActivityPanel(Panel):

    def __init__(self, services: Services, shell: ShellPort,
                 art: Callable) -> None:
        super().__init__()
        self._sync = services.sync
        self._shell = shell
        self._art = art
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(5)
        header = QHBoxLayout()
        self._title = label("Recent Activity", "heading")
        header.addWidget(self._title, 1)
        self.refresh = Button("Refresh", variant="quiet", compact=True)
        self.refresh.setProperty("role", "textAction")
        self.refresh.setAccessibleName("Refresh followed-user activity")
        self.refresh.clicked.connect(self._request)
        header.addWidget(self.refresh)
        layout.addLayout(header)
        self._updated_at = label("")
        layout.addWidget(self._updated_at)
        self._rows = QVBoxLayout()
        self._rows.setContentsMargins(0, 4, 0, 0)
        self._rows.setSpacing(5)
        self._message = Message(icon="↻", tone="gold", inset=True)
        self._rows.addWidget(self._message)
        self._rows.addStretch()
        layout.addLayout(self._rows, 1)
        self._show_all = Button("", variant="quiet", compact=True)
        self._show_all.setProperty("role", "textAction")
        self._show_all.clicked.connect(self._expand)
        layout.addWidget(self._show_all, alignment=Qt.AlignmentFlag.AlignLeft)
        self.reset(shell.display())

    def reset(self, display: Display) -> None:
        self._display = display
        self._previous: ActivityResult | None = None
        self._queue: SimpleQueue[ActivityCard] | None = None
        self._pending = False
        self._last_updated: datetime | None = None
        self._expanded = False
        self.refresh.setEnabled(display.account is not None)
        self._show_updated()
        self._remove_cards()
        if display.account is None:
            self._message.set_message("No account selected", "Choose an account to see followed-user activity.")
        else:
            self._message.set_message("Followed-user activity", "Choose Refresh to check recent activity.")

    def _show_updated(self) -> None:
        moment = self._last_updated
        self._updated_at.setText("Followed users · " + (
            f"Updated {relative_time(moment, datetime.now(UTC))}" if moment else "Never updated"))
        exact = f"Updated {exact_time(moment)}" if moment else ""
        error = redactor.redact(self._previous.error or "") if self._previous else ""
        self._updated_at.setToolTip("\n".join(filter(None, (exact, error))))
        self._updated_at.setAccessibleDescription(exact)

    def _expand(self) -> None:
        self._expanded = not self._expanded
        self._show_cards(self._previous.cards if self._previous else ())

    def _show_cards(self, cards: tuple[ActivityCard, ...]) -> None:
        self._remove_cards()
        for card in cards if self._expanded else cards[:_ACTIVITY_PREVIEW]:
            self._add_card(card)
        self._show_all.setText("Show less" if self._expanded else f"Show all ({len(cards)})")
        self._show_all.setAccessibleName("Show less followed-user activity" if self._expanded
                                         else f"Show all {len(cards)} followed users")
        self._show_all.setVisible(len(cards) > _ACTIVITY_PREVIEW)

    def drain(self) -> None:
        """Publish cards from the active request without scheduling a fetch."""
        self._show_updated()
        if self._queue is not None:
            while True:
                try:
                    card = self._queue.get_nowait()
                except Empty:
                    break
                self._message.hide()
                if self._rows.count() - 2 < _ACTIVITY_PREVIEW:
                    self._add_card(card)

    def _request(self) -> None:
        account = self._display.account
        if account is None or self._pending:
            return
        previous = self._previous
        queue = SimpleQueue() if previous is None or not previous.cards else None
        self._queue = queue
        self._pending = True
        self.refresh.setEnabled(False)
        if queue is not None:
            self._message.set_message("Refreshing activity", "Checking followed users on RetroAchievements.")
        sync = self._sync

        def work(token: Cancellation) -> ActivityResult:
            return sync.activity(account.id, token, previous=previous,
                                 publish=queue.put if queue is not None else None)

        display = self._display

        def done(result: ActivityResult) -> None:
            if not display.matches(self._display):
                return
            self._pending = False
            self._queue = None
            self.refresh.setEnabled(True)
            if result.partial and previous is not None:
                cached = {card.username.casefold(): card for card in previous.cards}
                cards = []
                for card in result.cards:
                    old = cached.get(card.username.casefold())
                    if (old and (old.game_id, old.console_name) == (card.game_id, card.console_name)
                            and (card.earned is None or card.total is None)
                            and old.earned is not None and old.total is not None):
                        card = replace(card, earned=old.earned, total=old.total)
                    cards.append(card)
                result = replace(result, cards=tuple(cards))
            cards = tuple(sorted(result.cards, key=lambda card: (
                as_utc(card.last_seen).timestamp() if card.last_seen else float("-inf")
            ), reverse=True))
            self._previous = replace(result, cards=cards)
            if not result.failed:
                self._last_updated = result.checked_at
            self._show_updated()
            self._show_cards(cards)
            if result.rate_limited:
                self._message.set_message("RetroAchievements rate limit",
                                          redactor.redact(result.error or "Try again later."))
            elif result.failed or result.partial:
                title = "Unable to refresh activity" if result.failed else "Activity partially updated"
                body = "Previously loaded activity is still available." if cards else ""
                body = " ".join(filter(None, (body, redactor.redact(result.error or ""))))
                self._message.set_message(title, body)
            elif not cards:
                self._message.set_message("No followed-user activity", "Choose Refresh to check again.")
            else:
                self._message.hide()

        def failed(error: TrackerError) -> None:
            done(ActivityResult(previous.cards if previous else (), datetime.now(UTC),
                                False, True, 0, str(error), isinstance(error, RateLimitError)))

        try:
            self._shell.submit(work, done, failed, display=display)
        except TrackerError as error:
            failed(error)

    def _remove_cards(self) -> None:
        while self._rows.count() > 2:
            widget = self._rows.takeAt(1).widget()
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self._show_all.hide()

    def _add_card(self, card: ActivityCard) -> None:
        panel = QWidget()
        body = QHBoxLayout(panel)
        body.setContentsMargins(0, 4, 0, 4)
        body.setSpacing(9)
        avatar = image_slot(36, card.username[:1].upper())
        body.addWidget(avatar, alignment=Qt.AlignmentFlag.AlignTop)
        if card.avatar:
            self._art(avatar, ArtRequest("avatar", 36, fragment=card.avatar, username=card.username))
        column = QVBoxLayout()
        column.setSpacing(1)
        heading = QHBoxLayout()
        heading.addWidget(ElidedLabel(card.username, "strong"), 1)
        if card.last_seen:
            seen = label(relative_time(card.last_seen, datetime.now(UTC)), "caption")
            seen.setToolTip(exact_time(card.last_seen))
            seen.setAccessibleDescription(exact_time(card.last_seen))
            heading.addWidget(seen)
        column.addLayout(heading)
        if card.game_title:
            column.addWidget(ElidedLabel(" · ".join(filter(None, (card.game_title, card.console_name))), "secondary"))
        details = []
        if card.game_id is not None and card.earned is not None and card.total is not None:
            details.append(f"{card.earned}/{card.total} achievements")
        if card.game_id is not None and card.played_seconds is not None and card.played_seconds > 0:
            hours, minutes = divmod(card.played_seconds // 60, 60)
            details.append(f"Played {hours}h{minutes:02d}m")
        if details:
            column.addWidget(wrapped(" · ".join(details), "caption"))
        column.addWidget(ElidedLabel(card.presence or "No recent activity",
                                     "presence" if card.presence else "secondary"))
        body.addLayout(column, 1)
        self._rows.insertWidget(self._rows.count() - 1, panel)


_COVER = 90


class NowPlayingPanel(Panel):
    def __init__(self, services: Services, shell: ShellPort, available: Callable[[], bool],
                 updated: Callable[[], None], art: Callable) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._available = available
        self._updated = updated
        self._art = art
        self._cover_game: Game | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        self._live = label("●", "presence")
        self._live.setAccessibleName("Running now")
        header.addWidget(self._live)
        header.addWidget(label("Now Playing", "heading"))
        self._session = label("")
        header.addWidget(self._session)
        header.addStretch()
        self._refresh = Button("Refresh progress", variant="quiet", compact=True)
        self._refresh.setProperty("role", "textAction")
        self._refresh.clicked.connect(lambda: self.tick(force=True))
        header.addWidget(self._refresh)
        layout.addLayout(header)
        self._hero = QHBoxLayout()
        self._hero.setSpacing(12)
        self._cover = IconTile("♪", _COVER)
        self._hero.addWidget(self._cover, alignment=Qt.AlignmentFlag.AlignTop)
        identity = QVBoxLayout()
        identity.setSpacing(4)
        self._title = wrapped("", "gameTitle")
        self._system = wrapped("")
        self._presence = wrapped("", "inset")
        for widget in (self._title, self._system, self._presence):
            identity.addWidget(widget)
        identity.addStretch()
        self._hero.addLayout(identity, 1)
        layout.addLayout(self._hero)
        self._counts = label("")
        self._progress = progress_bar("Now Playing progress")
        self._points = wrapped("")
        self._notice = wrapped("", "presence")
        self._status = wrapped("", "caption")
        self._status.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._tabs = QTabWidget()
        self._tabs.setAccessibleName("Now Playing achievements")
        self._tabs.setFixedHeight(168)
        self._lists = (QListWidget(), QListWidget())
        for name, view in zip(("Locked", "Unlocked"), self._lists):
            view.setAccessibleName(f"{name} achievements")
            view.setWordWrap(True)
            self._tabs.addTab(view, name)

        summary = QHBoxLayout()
        summary.setSpacing(14)
        self._progress.setMinimumWidth(56)
        summary.addWidget(self._progress, 1)
        summary.addWidget(self._counts)
        self._details = Button("View achievements", variant="primary")
        self._details.setCheckable(True)
        self._details.toggled.connect(self._toggle_details)
        summary.addWidget(self._details)
        layout.addLayout(summary)
        for widget in (self._points, self._notice, self._tabs, self._status):
            layout.addWidget(widget)
        self._message = Message(icon="!", tone="gold", inset=True)
        layout.addWidget(self._message)
        layout.addStretch()
        self.reset(shell.display())

    def _toggle_details(self, expanded: bool) -> None:
        self._details.setText("Hide achievements" if expanded else "View achievements")
        self._tabs.setVisible(expanded and not self._details.isHidden())
        self._points.setVisible(expanded and not self._details.isHidden())

    def reset(self, display: Display) -> None:
        self._display = display
        self._previous: NowPlayingResult | None = None
        self._pending = False
        self._queued = False
        self._due = 0.0
        self._details.setChecked(False)
        self._tabs.setCurrentIndex(0)
        for view in self._lists:
            view.clear()
        self._render(None)

    def tick(self, *, force: bool = False, after_launch: bool = False) -> None:
        account = self._display.account
        if account is None or not self._available():
            if after_launch and account is not None:
                self._due = 0.0
            return
        if self._pending:
            self._queued |= after_launch
            return
        if not force and monotonic() < self._due:
            return
        previous = self._previous
        self._pending = True
        self._refresh.setEnabled(False)
        sync, launch = self._services.sync, self._services.launch
        display = self._display

        def work(token: Cancellation) -> tuple[NowPlayingResult, Game | None, datetime | None, str]:
            token.check()
            local = launch.session(account.id)
            result = sync.now_playing(account.id, token, local=local, previous=previous)
            game = self._services.foundation.catalog.game(result.game_id) if result.game_id is not None else None
            started = (local.started_at if result.source == "local" and local is not None
                       and local.game_id == result.game_id else None)
            return result, game, started, self._describe_system(game, local=started is not None)

        def done(payload: tuple[NowPlayingResult, Game | None, datetime | None, str]) -> None:
            if not display.matches(self._display):
                return
            result, game, started, system = payload
            self._pending = False
            self._previous = result
            self._due = monotonic() + result.retry_seconds
            self._render(result, game, started, system)
            if result.achievements and result.retry_seconds == 60:
                self._updated()
            if self._queued:
                self._queued = False
                self._due = 0.0
                self.tick()

        def failed(error: TrackerError) -> None:
            retry = min(900, (previous.retry_seconds if previous else 60) * 2)
            if isinstance(error, RateLimitError):
                retry = max(retry, error.retry_seconds)
            base = previous or NowPlayingResult("inactive", None, None, None, (), datetime.now(UTC))
            message = redactor.redact(str(error))
            if not isinstance(error, (RateLimitError, AuthenticationError)):
                message += f" Retrying in {retry // 60} minutes."
            done((replace(base, retry_seconds=retry, notice=message, new_unlocks=()),
                  self._cover_game, self._started, self._system.text()))

        try:
            self._shell.submit(work, done, failed, display=self._display)
        except TrackerError as error:
            failed(error)

    def _describe_system(self, game: Game | None, *, local: bool) -> str:
        if game is None:
            return ""
        foundation = self._services.foundation
        parts = [foundation.catalog.console_name(game.console_id)]
        config = next((item for item in foundation.emulators.all()
                       if item.console_id == game.console_id), None) if local else None
        if config is not None:
            emulator = emulator_display_name(config.executable, config.flatpak_id)
            parts.append(f"{emulator} ({core_display_name(config.core)})" if config.core else emulator)
        return " · ".join(parts)

    def _render(self, result: NowPlayingResult | None, game: Game | None = None,
                started: datetime | None = None, system: str = "") -> None:
        self._started = started
        self._refresh.setEnabled(self._display.account is not None and not self._pending)
        self._status.clear()
        self._message.hide()
        title = "Select an account to track achievements"
        active = result is not None and result.source != "inactive"
        if self._display.account:
            title = "Check current game" if result is None else "No active game detected"
        if active:
            title = result.title or "Unknown game"
        self._title.setText(title)
        if game != self._cover_game:
            self._cover_game = game
            self._hero.takeAt(0)
            self._cover.hide()
            self._cover.deleteLater()
            self._cover = console_tile(game.console_id, "", _COVER) if game is not None else IconTile("♪", _COVER)
            self._hero.insertWidget(0, self._cover, alignment=Qt.AlignmentFlag.AlignTop)
            if game is not None:
                self._art(self._cover, ArtRequest("game", _COVER, game=game))
        self._cover.setVisible(active)
        self._live.setVisible(active and result.source == "local")
        duration = "· Recent RA activity" if active and result.source == "remote" else ""
        if active and started is not None:
            minutes = max(0, int((as_utc(result.checked_at) - as_utc(started)).total_seconds() // 60))
            hours, minutes = divmod(minutes, 60)
            duration = f"· session {hours} h {minutes:02} min" if hours else f"· session {minutes} min"
        self._session.setText(duration)
        self._session.setVisible(bool(duration))
        self._system.setText(system if active else "")
        self._system.setVisible(bool(self._system.text()))
        self._presence.setText((result.presence or "") if active else "")
        self._presence.setVisible(bool(self._presence.text()))
        self._notice.setText("New unlocks: " + ", ".join(result.new_unlocks[:3])
                             if active and result.new_unlocks else "")
        self._notice.setVisible(bool(self._notice.text()))
        if result is not None:
            checked = result.checked_at.astimezone().strftime("%H:%M:%S")
            status = result.notice or f"Last checked {checked} · Auto-refreshes every minute"
            if result.retry_seconds > 60:
                self._message.set_message("Refresh failed", f"Saved progress is still available. {status}")
            else:
                self._status.setText(status)
        self._status.setVisible(bool(self._status.text()))
        achievements = result.achievements if active else ()
        for widget in (self._counts, self._progress, self._details):
            widget.setVisible(bool(achievements))
        self._toggle_details(self._details.isChecked())
        self._tabs.setVisible(bool(achievements) and self._details.isChecked())
        self._points.setVisible(bool(achievements) and self._details.isChecked())
        if not achievements:
            return
        earned = sorted((item for item in achievements if item.earned_at is not None),
                        key=lambda item: as_utc(item.earned_at), reverse=True)
        locked = [item for item in achievements if item.earned_at is None]
        counts = (f"{len(earned)}/{len(achievements)} achievements · "
                  f"{100 * len(earned) / len(achievements):.1f}% unlocked")
        short = f"{len(earned)}/{len(achievements)}"
        if started is not None:
            recent = sum(as_utc(item.earned_at) >= as_utc(started) for item in earned)
            short += f" · {recent} this session"
        self._counts.setText(short)
        self._counts.setToolTip(counts)
        self._counts.setAccessibleName(counts)
        self._progress.setRange(0, len(achievements))
        self._progress.setValue(len(earned))
        self._progress.setAccessibleName(f"Combined, {counts}")
        hardcore = [item for item in earned if item.hardcore]
        self._points.setText(f"{sum(item.definition.points for item in earned)}/"
                             f"{sum(item.definition.points for item in achievements)} points · "
                             f"{len(hardcore)} hardcore unlocked · "
                             f"{sum(item.definition.points for item in hardcore)} hardcore points")
        for index, (entries, view, name) in enumerate(zip(
                (locked, earned), self._lists, ("Locked", "Unlocked"))):
            scrollbar = view.verticalScrollBar()
            position = scrollbar.value()
            view.clear()
            for item in entries:
                suffix = " · Hardcore" if item.earned_at is not None and item.hardcore else ""
                row = QListWidgetItem(f"{item.definition.title} · {item.definition.points} points{suffix}")
                row.setToolTip(item.definition.description)
                view.addItem(row)
            view.doItemsLayout()
            scrollbar.setValue(position)
            self._tabs.setTabText(index, f"{name} ({len(entries)})")
