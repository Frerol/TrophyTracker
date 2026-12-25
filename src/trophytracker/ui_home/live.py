"""Home's two independently scheduled live views."""
from dataclasses import replace
from datetime import UTC, datetime
from queue import Empty, SimpleQueue
from time import monotonic
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QHBoxLayout, QProgressBar, QTabWidget, QVBoxLayout, QWidget

from ..artwork import ArtRequest
from ..sync import ActivityCard, ActivityResult, NowPlayingResult
from ..ui_shell.components import Button, Panel, label
from ..ui_shell.ports import Display, Services, ShellPort
from ..ui_shell.theme import COLORS
from .widgets import as_utc, image_slot, scroll_area, wrapped


class ActivityPanel(Panel):
    def __init__(self, services: Services, shell: ShellPort,
                 art: Callable) -> None:
        super().__init__()
        self._sync = services.sync
        self._shell = shell
        self._art = art
        self.setFixedHeight(360)
        layout = QVBoxLayout(self)
        self._title = label("Recent Activity", "heading")
        layout.addWidget(self._title)
        layout.addWidget(wrapped("Followed users · Last available RetroAchievements activity"))
        content = QWidget()
        self._rows = QVBoxLayout(content)
        self._rows.setContentsMargins(0, 0, 0, 0)
        self._message = wrapped("")
        self._rows.addWidget(self._message)
        self._rows.addStretch()
        self._area = scroll_area(content)
        layout.addWidget(self._area)
        self.reset(shell.display())

    def reset(self, display: Display) -> None:
        self._display = display
        self._previous: ActivityResult | None = None
        self._queue: SimpleQueue[ActivityCard] | None = None
        self._pending = False
        self._due = 0.0
        self._title.setText("Recent Activity")
        self._remove_cards()
        self._message.setText("Choose an account to see followed-user activity."
                              if display.account is None else "Loading activity…")
        self._message.show()

    def tick(self, *, force: bool = False, fetch: bool = True) -> None:
        if self._queue is not None:
            while True:
                try:
                    card = self._queue.get_nowait()
                except Empty:
                    break
                self._message.hide()
                self._add_card(card)
        account = self._display.account
        if not fetch or account is None or self._pending or (not force and monotonic() < self._due):
            return
        previous = self._previous
        queue = SimpleQueue() if previous is None or not previous.cards else None
        self._queue = queue
        self._pending = True
        sync = self._sync

        def work(token):
            return sync.activity(account.id, token, previous=previous,
                                 publish=queue.put if queue is not None else None)

        display = self._display

        def done(result: ActivityResult):
            if display != self._display:
                return
            self._pending = False
            self._queue = None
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
            self._due = monotonic() + result.retry_seconds
            qualifier = " · Unable to refresh" if result.failed else (
                " · Partially updated" if result.partial else "")
            self._title.setText("Recent Activity" + qualifier)
            self._title.setToolTip(result.error or "")
            if not result.failed or self._rows.count() == 2:
                position = self._area.verticalScrollBar().value()
                self._remove_cards()
                for card in cards:
                    self._add_card(card)
                self._area.verticalScrollBar().setValue(position)
            message = "Unable to refresh activity." if result.failed else "No followed-user activity."
            if result.rate_limited and result.error:
                message = result.error
            self._message.setText(message)
            self._message.setVisible(result.rate_limited or self._rows.count() == 2)

        def failed(error):
            retry = min(1500, (previous.retry_seconds if previous else 180) * 2)
            done(ActivityResult(previous.cards if previous else (), datetime.now(UTC),
                                False, True, retry, str(error)))

        try:
            self._shell.submit(work, done, failed, display=self._display)
        except TrackerError as error:
            failed(error)

    def _remove_cards(self) -> None:
        while self._rows.count() > 2:
            widget = self._rows.takeAt(1).widget()
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()

    def _add_card(self, card: ActivityCard) -> None:
        panel = Panel()
        body = QVBoxLayout(panel)
        identity = QHBoxLayout()
        avatar = image_slot(32)
        identity.addWidget(avatar)
        username = wrapped(card.username, "heading")
        username.setStyleSheet("font-weight: bold;")
        identity.addWidget(username, 1)
        if card.avatar:
            self._art(avatar, ArtRequest("avatar", 32, fragment=card.avatar, username=card.username))
        body.addLayout(identity)
        if card.last_seen:
            body.addWidget(label(as_utc(card.last_seen).strftime("%Y-%m-%d %H:%M")))
        if card.game_title:
            game = QHBoxLayout()
            icon = image_slot(28)
            game.addWidget(icon)
            game.addWidget(wrapped(" · ".join(filter(None, (card.game_title, card.console_name)))), 1)
            body.addLayout(game)
            if card.game_icon:
                self._art(icon, ArtRequest("activity", 28, fragment=card.game_icon))
        details = []
        if card.game_id is not None and card.earned is not None and card.total is not None:
            details.append(f"{card.earned}/{card.total} achievements")
        if card.game_id is not None and card.played_seconds is not None and card.played_seconds > 0:
            hours, minutes = divmod(card.played_seconds // 60, 60)
            details.append(f"Played {hours}h{minutes:02d}m")
        if details:
            body.addWidget(wrapped(" · ".join(details)))
        presence = wrapped(card.presence or "No recent activity")
        if card.presence:
            presence.setStyleSheet(f"color: {COLORS['turquoise']};")
        body.addWidget(presence)
        self._rows.insertWidget(self._rows.count() - 1, panel)


class NowPlayingPanel(Panel):
    def __init__(self, services: Services, shell: ShellPort, available: Callable[[], bool],
                 updated: Callable[[], None]) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._available = available
        self._updated = updated
        layout = QVBoxLayout(self)
        layout.addWidget(label("Now Playing", "heading"))
        header = QHBoxLayout()
        self._title = wrapped("", "heading")
        header.addWidget(self._title, 1)
        self._refresh = Button("Refresh progress", compact=True)
        self._refresh.clicked.connect(lambda: self.tick(force=True))
        header.addWidget(self._refresh)
        layout.addLayout(header)
        self._presence = wrapped("")
        self._counts = wrapped("")
        self._progress = QProgressBar()
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(8)
        self._points = wrapped("")
        self._notice = wrapped("", "heading")
        self._notice.setStyleSheet(f"color: {COLORS['gold']};")
        self._status = wrapped("")
        self._tabs = QTabWidget()
        self._tabs.setAccessibleName("Now Playing achievements")
        self._tabs.setFixedHeight(168)
        self._lists = (QListWidget(), QListWidget())
        for name, view in zip(("Locked", "Unlocked"), self._lists):
            view.setAccessibleName(f"{name} achievements")
            view.setWordWrap(True)
            self._tabs.addTab(view, name)
        for widget in (self._presence, self._counts, self._progress, self._points, self._notice, self._tabs, self._status):
            layout.addWidget(widget)
        self.reset(shell.display())

    def reset(self, display: Display) -> None:
        self._display = display
        self._previous: NowPlayingResult | None = None
        self._pending = False
        self._queued = False
        self._due = 0.0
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

        def work(token):
            token.check()
            return sync.now_playing(account.id, token, local=launch.session(account.id), previous=previous)

        def done(result: NowPlayingResult):
            if display != self._display:
                return
            self._pending = False
            self._previous = result
            self._due = monotonic() + result.retry_seconds
            self._render(result)
            if result.achievements and result.retry_seconds == 60:
                self._updated()
            if self._queued:
                self._queued = False
                self._due = 0.0
                self.tick()

        def failed(error):
            retry = min(900, (previous.retry_seconds if previous else 60) * 2)
            base = previous or NowPlayingResult("inactive", None, None, None, (), datetime.now(UTC))
            done(replace(base, retry_seconds=retry, notice=f"{error} Retrying in {retry // 60} minutes.",
                         new_unlocks=()))

        try:
            self._shell.submit(work, done, failed, display=self._display)
        except TrackerError as error:
            failed(error)

    def _render(self, result: NowPlayingResult | None) -> None:
        self._refresh.setEnabled(self._display.account is not None and not self._pending)
        self._status.clear()
        title = "Select an account to track achievements"
        active = result is not None and result.source != "inactive"
        if self._display.account:
            title = "Check current game" if result is None else "No active game detected"
        if active:
            prefix = "Playing" if result.source == "local" else "Recent RA activity"
            title = f"{prefix}: {result.title or 'Unknown game'}"
        self._title.setText(title)
        self._presence.setText((result.presence or "") if active else "")
        self._presence.setVisible(bool(self._presence.text()))
        self._notice.setText("New unlocks: " + ", ".join(result.new_unlocks[:3])
                             if active and result.new_unlocks else "")
        self._notice.setVisible(bool(self._notice.text()))
        if result is not None:
            checked = result.checked_at.astimezone().strftime("%H:%M:%S")
            status = result.notice or f"Last checked {checked} · Automatically refreshes every minute"
            if result.retry_seconds > 60:
                status = f"Refresh failed. {status}"
            self._status.setText(status)
        achievements = result.achievements if active else ()
        for widget in (self._counts, self._progress, self._points, self._tabs):
            widget.setVisible(bool(achievements))
        if not achievements:
            return
        earned = sorted((item for item in achievements if item.earned_at is not None),
                        key=lambda item: as_utc(item.earned_at), reverse=True)
        locked = [item for item in achievements if item.earned_at is None]
        counts = (f"{len(earned)}/{len(achievements)} achievements · "
                  f"{100 * len(earned) / len(achievements):.1f}% unlocked")
        self._counts.setText(counts)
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
