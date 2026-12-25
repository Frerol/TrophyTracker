"""Awards and event notifications for the current display."""
from collections import OrderedDict
from dataclasses import dataclass, replace

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QListView, QListWidget, QListWidgetItem, QStyle, QStyleOptionViewItem, QStyledItemDelegate, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..artwork import ArtRequest, ArtworkImage
from ..domain import AchievementOfTheWeek, Award, CatalogRow, Notification
from ..errors import TrackerError
from ..jobs import Cancellation
from ..ui_shell.components import Button, label
from ..ui_shell.ports import Display, GameRoute, Page, Services, ShellPort
from ..ui_shell.theme import COLORS, PAGE_MARGINS
from .widgets import counted, pixmap
from ..ui_shell.components import wrapped


@dataclass(frozen=True, slots=True)
class _Snapshot:
    awards: tuple[Award, ...]
    events: tuple[CatalogRow, ...]
    notices: tuple[Notification, ...]
    weekly: AchievementOfTheWeek | None = None


class _ArtDelegate(QStyledItemDelegate):
    def __init__(self, view: QListWidget, page: "AwardsPage", grid: bool) -> None:
        super().__init__(view)
        self._page = page
        self._grid = grid

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        request = index.data(Qt.ItemDataRole.UserRole + 1)
        image = self._page.image(request)
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        size = 64 if self._grid else 40
        x = rect.center().x() - size // 2 if self._grid else rect.x() + 8
        target = QRect(x, rect.y() + (4 if self._grid else 8), size, size)
        if image is None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["raised"]))
            painter.drawRoundedRect(target, 8, 8)
        else:
            painter.drawPixmap(target, image)
        if self._grid:
            painter.setPen(QColor(COLORS["text"]))
            painter.drawText(rect.adjusted(4, 70, -4, -2),
                             Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                             index.data())
        else:
            unread = index.data(Qt.ItemDataRole.UserRole + 2)
            font = QFont(option.font)
            font.setBold(bool(unread))
            painter.setFont(font)
            painter.setPen(QColor(COLORS["gold"] if unread else COLORS["text"]))
            title = painter.fontMetrics().elidedText(
                index.data(), Qt.TextElideMode.ElideRight, max(0, rect.width() - 64))
            painter.drawText(rect.adjusted(56, 5, -8, -30), Qt.AlignmentFlag.AlignVCenter, title)
            painter.setFont(option.font)
            painter.setPen(QColor(COLORS["secondary"]))
            painter.drawText(rect.adjusted(56, 28, -8, -5), Qt.AlignmentFlag.AlignVCenter,
                             index.data(Qt.ItemDataRole.UserRole + 3))
            if option.state & QStyle.StateFlag.State_HasFocus:
                painter.setPen(QColor(COLORS["turquoise"]))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
        painter.restore()


class _EventList(QListWidget):
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if (item := self.currentItem()) is not None:
                self.itemClicked.emit(item)
            event.accept()
            return
        super().keyPressEvent(event)


class AwardsPage(Page):
    events_read = Signal()

    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._services = services
        self._shell = shell
        self._display = shell.display()
        self._visible = False
        self._snapshot = None
        self._read_version = 0
        self._images: OrderedDict[ArtRequest, QPixmap] = OrderedDict()
        self._failed: set[ArtRequest] = set()
        self._requests: dict[ArtRequest, Cancellation | None] = {}
        self.setProperty("role", "page")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*PAGE_MARGINS)
        back = Button("Back to Home", variant="ghost")
        back.setToolTip("Back to Home (Alt+Left)")
        back.clicked.connect(shell.back)
        layout.addWidget(back, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(label("Awards", "title"))
        self._account = wrapped("")
        self._status = wrapped("")
        layout.addWidget(self._account)
        layout.addWidget(self._status)
        self._tabs = QTabWidget()
        self._tabs.setAccessibleName("Award and event categories")
        layout.addWidget(self._tabs, 1)
        self._views = []
        self._empty = []
        for index, name in enumerate(("Badges", "Event awards", "Events")):
            container = QWidget()
            column = QVBoxLayout(container)
            if index == 2:
                self._weekly_heading = label("Achievement of the Week", "heading")
                self._weekly = wrapped("")
                column.addWidget(self._weekly_heading)
                column.addWidget(self._weekly)
                self._notice = wrapped("", "heading")
                self._mark = Button("Mark all read")
                self._mark.clicked.connect(self._mark_read)
                column.addWidget(self._notice)
                column.addWidget(self._mark, alignment=Qt.AlignmentFlag.AlignLeft)
                self._participation = label("Events with progress", "heading")
                column.addWidget(self._participation)
            empty = wrapped("")
            column.addWidget(empty)
            view = _EventList() if index == 2 else QListWidget()
            view.setAccessibleName("Events with progress" if index == 2 else name)
            view.setItemDelegate(_ArtDelegate(view, self, index != 2))
            view.setUniformItemSizes(True)
            if index != 2:
                view.setViewMode(QListView.ViewMode.IconMode)
                view.setMovement(QListView.Movement.Static)
                view.setResizeMode(QListView.ResizeMode.Adjust)
                view.setSelectionMode(QListView.SelectionMode.NoSelection)
                view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                view.setWordWrap(True)
            else:
                view.setCursor(Qt.CursorShape.PointingHandCursor)
                view.itemClicked.connect(self._open_event)
            column.addWidget(view, 1)
            if index == 2:
                self._all_heading = label("All events", "heading")
                self._all_events = _EventList()
                self._all_events.setAccessibleName("All events")
                self._all_events.setCursor(Qt.CursorShape.PointingHandCursor)
                self._all_events.setUniformItemSizes(True)
                self._all_events.itemClicked.connect(self._open_event)
                column.addWidget(self._all_heading)
                column.addWidget(self._all_events, 2)
            self._views.append(view)
            self._empty.append(empty)
            self._tabs.addTab(container, name)
        self._render(None)

    def set_display(self, display: Display) -> None:
        if display != self._display:
            self._read_version += 1
            self._cancel_images()
            self._images.clear()
            self._failed.clear()
            self._display = display
            self._snapshot = None
            self._render(None)

    def set_visible(self, visible: bool) -> None:
        self._visible = visible
        if not visible:
            self._read_version += 1
            self._cancel_images()
            self._images.clear()
            self._failed.clear()

    def _cancel_images(self) -> None:
        for token in self._requests.values():
            if token is not None:
                token.cancel()
        self._requests.clear()

    def refresh(self) -> None:
        account = self._display.account
        if account is None:
            return
        foundation = self._services.foundation
        self._read_version += 1
        version = self._read_version
        if self._snapshot is None:
            self._status.setText("Loading awards…")

        def read(token):
            token.check()
            with foundation.database.transaction():
                return _Snapshot(foundation.progress.awards(account.id),
                                 foundation.catalog.events(account.id),
                                 foundation.progress.notices(account.id, kind="event", unread_only=True),
                                 foundation.progress.achievement_of_the_week())

        def done(snapshot):
            if version == self._read_version:
                self._snapshot = snapshot
                self._status.clear()
                self._render(snapshot)

        def failed(error):
            if version == self._read_version:
                self._status.setText("Unable to load awards.")
                self._status.setToolTip(str(error))

        self._shell.submit(read, done, failed, display=self._display)

    def data_changed(self, areas: frozenset[str]) -> None:
        if areas & {"events", "progress", "catalog"}:
            self.refresh()

    def _render(self, snapshot: _Snapshot | None) -> None:
        account = self._display.account
        self._account.setText(account.username if account else "Choose an account to view awards.")
        data = snapshot or _Snapshot((), (), ())
        badges = tuple(item for item in data.awards if not item.event)
        events = tuple(item for item in data.awards if item.event)
        unread = {item.game_id: item.message for item in data.notices}
        participation = tuple(entry for entry in data.events if entry.completion is not None)
        for index, (name, entries, empty) in enumerate((
            ("Badges", badges, "No badges yet." if events else "Sync profile to load awards."),
            ("Event awards", events, "No event awards yet."),
            ("Events", participation, "No event participation recorded."),
        )):
            self._tabs.setTabText(index, f"{name} ({len(data.events) if index == 2 else len(entries)})")
            view = self._views[index]
            position = view.verticalScrollBar().value()
            view.clear()
            self._empty[index].setText(empty if account and snapshot else "")
            self._empty[index].setVisible(not entries and bool(account and snapshot))
            view.setVisible(bool(entries))
            for entry in entries:
                if isinstance(entry, Award):
                    item = QListWidgetItem(entry.name)
                    item.setSizeHint(QSize(132, 112))
                    view.setGridSize(QSize(132, 112))
                    request = ArtRequest("award", 64, fragment=entry.icon) if entry.icon else None
                    item.setToolTip(entry.name)
                else:
                    game = entry.game
                    new = game.id in unread
                    item = QListWidgetItem(f"NEW · {game.title}" if new else game.title)
                    item.setSizeHint(QSize(132, 56))
                    progress = entry.completion
                    caption = "Progress unknown"
                    if progress and progress.unlocked is not None and progress.total is not None:
                        caption = f"{progress.unlocked}/{progress.total} achievements · {progress.percentage:.1f}%"
                    item.setData(Qt.ItemDataRole.UserRole, game.id)
                    item.setData(Qt.ItemDataRole.UserRole + 2, new)
                    item.setData(Qt.ItemDataRole.UserRole + 3, caption)
                    item.setToolTip(f"View progress for {game.title}")
                    request = ArtRequest("game", 40, game=game)
                item.setData(Qt.ItemDataRole.AccessibleTextRole,
                             f"{item.text()}, {caption}" if index == 2 else item.text())
                item.setData(Qt.ItemDataRole.UserRole + 1, request)
                view.addItem(item)
            view.doItemsLayout()
            view.verticalScrollBar().setValue(position)
        self._render_event_sections(data, bool(account and snapshot), unread)
        count = len(data.notices)
        names = ", ".join(item.message for item in data.notices[:3])
        extra = f" and {count - 3} more" if count > 3 else ""
        self._notice.setText(f"{counted(count, 'unread event')} · {names}{extra}")
        self._notice.setVisible(bool(count))
        self._mark.setVisible(bool(count))
        self._mark.setEnabled(True)

    def _render_event_sections(self, data: _Snapshot, loaded: bool, unread: dict[int, str]) -> None:
        weekly = data.weekly
        self._weekly_heading.setVisible(loaded)
        self._weekly.setVisible(loaded)
        self._participation.setVisible(loaded)
        self._all_heading.setVisible(loaded)
        self._all_events.setVisible(bool(data.events))
        if weekly is None:
            self._weekly.setText("Achievement of the Week unavailable.")
        else:
            game = " · ".join(filter(None, (weekly.game, weekly.console)))
            date = f"Starts {weekly.starts_at:%Y-%m-%d} UTC" if weekly.starts_at else None
            self._weekly.setText(" · ".join(filter(None, (weekly.achievement, game, date))))
        if loaded and not data.events:
            self._empty[2].setText("Use Sync Catalog and Profile in Settings to load events.")
        position = self._all_events.verticalScrollBar().value()
        self._all_events.clear()
        for entry in sorted(data.events, key=lambda row: (row.game.title.casefold(), row.game.id)):
            game = entry.game
            item = QListWidgetItem(game.title)
            item.setData(Qt.ItemDataRole.UserRole, game.id)
            if game.id in unread:
                font = item.font()
                font.setBold(True)
                item.setFont(font)
                item.setForeground(QColor(COLORS["gold"]))
                item.setData(Qt.ItemDataRole.AccessibleTextRole, f"New event, {game.title}")
            self._all_events.addItem(item)
        self._all_events.verticalScrollBar().setValue(position)

    def _mark_read(self) -> None:
        account = self._display.account
        if account is None:
            return
        progress = self._services.foundation.progress
        self._mark.setEnabled(False)

        def work(token):
            token.check()
            progress.mark_read(account.id, kind="event")

        def done(_result):
            if self._snapshot is not None:
                self._snapshot = replace(self._snapshot, notices=())
                self._render(self._snapshot)
            self.events_read.emit()
            self._shell.notify_changes(frozenset({"events"}))

        def failed(error):
            self._mark.setEnabled(True)
            self._status.setText("Unable to mark events read.")
            self._status.setToolTip(str(error))

        self._shell.submit(work, done, failed, display=self._display)

    def _open_event(self, item: QListWidgetItem) -> None:
        game_id = item.data(Qt.ItemDataRole.UserRole)
        self._shell.open_game(GameRoute(game_id))

    def image(self, request: ArtRequest | None) -> QPixmap | None:
        if request is None or request in self._failed:
            return None
        if request in self._images:
            self._images.move_to_end(request)
            return self._images[request]
        if not self._visible or request in self._requests:
            return None
        artwork = self._services.artwork
        self._requests[request] = None

        def done(image: ArtworkImage | None):
            if request not in self._requests:
                return
            self._requests.pop(request)
            if image is None:
                self._failed.add(request)
            else:
                self._images[request] = pixmap(image)
                if len(self._images) > 128:
                    self._images.popitem(last=False)
            self._views[self._tabs.currentIndex()].viewport().update()

        try:
            token = self._shell.submit(lambda token: artwork.load(request, token), done,
                                       lambda error: done(None), display=self._display)
        except TrackerError:
            self._requests.pop(request, None)
        else:
            if request in self._requests:
                self._requests[request] = token
        return None


def create_awards(services: Services, shell: ShellPort) -> Page:
    return AwardsPage(services, shell)
