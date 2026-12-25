"""Virtual tables and the visible-row artwork queue."""
from __future__ import annotations

from collections import OrderedDict
from time import monotonic

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QHideEvent, QIcon, QImage, QKeyEvent, QMouseEvent, QPainter, QPixmap, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView,
)

from ..console_names import console_name
from ..artwork import ArtRequest, ArtworkImage
from ..domain import CatalogRow
from ..errors import TrackerError
from ..jobs import Cancellation
from ..ui_shell.ports import Display, GameRoute, Services, ShellPort
from ..ui_shell.theme import COLORS

EXPLORER_HEADERS = ("Title", "Console", "Type", "Median Time", "Installed", "Progress", "")
SORT = Qt.SortOrder
ROLE = Qt.ItemDataRole


def median_text(seconds: int | None) -> str:
    if seconds is None:
        return "Unknown"
    hours, minutes = divmod(seconds // 60, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m"


class Rows(QAbstractTableModel):
    def __init__(self, explorer: bool, parent: QTableView) -> None:
        super().__init__(parent)
        self.explorer = explorer
        self.rows: tuple[CatalogRow, ...] = ()
        self.consoles: dict[int, str] = {}
        self.positions: dict[int, int] = {}
        self.action = "Add to list or block"
        self.column = 0
        self.order = SORT.AscendingOrder

    def console(self, row: CatalogRow) -> str:
        return console_name(row.game.console_id, self.consoles.get(row.game.console_id))

    def replace(self, rows: tuple[CatalogRow, ...], consoles: dict[int, str]) -> None:
        self.beginResetModel()
        self.consoles = consoles
        if self.explorer:
            rows = tuple(sorted(rows, key=self._sort_key,
                                reverse=self.order == SORT.DescendingOrder))
        self.rows = rows
        self.positions = {row.game.id: i for i, row in enumerate(rows)}
        self.endResetModel()

    def _sort_key(self, row: CatalogRow) -> tuple:
        game = row.game
        progress = row.completion.percentage if row.completion else None
        value = (game.title.casefold(), self.console(row).casefold(), game.game_type.value,
                 game.median_seconds, row.installed, progress)[self.column]
        return (value is not None, value, game.title.casefold(), game.id)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else (len(EXPLORER_HEADERS) if self.explorer else 2)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = ROLE.DisplayRole) -> str | None:
        if self.explorer and orientation == Qt.Orientation.Horizontal and role == ROLE.DisplayRole:
            return EXPLORER_HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = ROLE.DisplayRole) -> str | None:
        if not index.isValid() or role not in (ROLE.DisplayRole, ROLE.ToolTipRole, ROLE.AccessibleTextRole):
            return None
        row = self.rows[index.row()]
        game = row.game
        console = self.console(row)
        if self.explorer:
            progress = f"{row.completion.percentage:.0f}%" if row.completion else "Progress unavailable"
            values = (game.title, console, game.game_type.value, median_text(game.median_seconds),
                      "Yes" if row.installed else "No", progress, self.action)
        else:
            values = (f"{game.title} ({console})", self.action)
        return values[index.column()]


class RowPainter(QStyledItemDelegate):
    def __init__(self, table: GameTable) -> None:
        super().__init__(table)
        self.table = table

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        table = self.table
        row = table.rows.rows[index.row()]
        column = index.column()
        if column == 0:
            adjusted = QStyleOptionViewItem(option)
            self.initStyleOption(adjusted, index)
            pixmap = table.covers.get(row.game.id)
            if pixmap is None and table.rows.explorer:
                pixmap = table.placeholder
            if pixmap is not None or not table.rows.explorer:
                adjusted.icon = QIcon(pixmap if pixmap is not None else table.placeholder)
                adjusted.decorationSize = table.placeholder.size()
                adjusted.features |= QStyleOptionViewItem.ViewItemFeature.HasDecoration
            self._draw(painter, adjusted)
            return
        is_action = column == table.rows.columnCount() - 1
        completion = row.completion if table.rows.explorer and column == 5 else None
        if not is_action and completion is None:
            super().paint(painter, option, index)
            return

        adjusted = QStyleOptionViewItem(option)
        self.initStyleOption(adjusted, index)
        adjusted.text = ""
        self._draw(painter, adjusted)
        painter.save()
        if is_action:
            rect = table.action_rect(option.rect)
            painter.setBrush(QColor(COLORS["raised"]))
            painter.setPen(QColor(COLORS["outline_raised"]))
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(QColor(COLORS["text"]))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "+" if table.rows.explorer else "−")
        else:
            rect = option.rect.adjusted(6, 0, -6, 0)
            track = QRect(rect.x(), rect.center().y() + 8, rect.width(), 6)
            painter.fillRect(track, QColor(COLORS["track"]))
            fill = QRect(track)
            fill.setWidth(round(track.width() * min(100, max(0, completion.percentage)) / 100))
            painter.fillRect(fill, QColor(COLORS["gold"]))
            painter.setPen(QColor(COLORS["text"]))
            painter.drawText(rect.adjusted(0, 0, 0, -10), Qt.AlignmentFlag.AlignCenter,
                             f"{completion.percentage:.0f}%")
        painter.restore()

    def _draw(self, painter: QPainter, option: QStyleOptionViewItem) -> None:
        self.table.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, self.table)


class GameTable(QTableView):
    action_requested = Signal(int)

    def __init__(self, explorer: bool, services: Services, shell: ShellPort) -> None:
        super().__init__()
        self._artwork = services.artwork
        self._shell = shell
        self._display = Display(None, -1)
        self.rows = Rows(explorer, self)
        self.setModel(self.rows)
        self.setItemDelegate(RowPainter(self))
        self.setAccessibleName("Catalog results" if explorer else "Games in selected list")
        self.setAccessibleDescription(
            "Use arrow keys to select a game. Press Enter to view achievements or Space for list actions."
        )
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setDefaultSectionSize(48 if explorer else 76)
        header = self.horizontalHeader()
        header.setVisible(explorer)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        if explorer:
            header.setMinimumHeight(36)
            for column, width in enumerate((118, 92, 104, 70, 148, 48), 1):
                self.setColumnWidth(column, width)
            header.setSectionsClickable(True)
            header.setSortIndicatorShown(True)
            header.setSortIndicator(0, SORT.AscendingOrder)
            header.sectionClicked.connect(self._sort)
        else:
            self.setColumnWidth(1, 48)
        self._size = 32 if explorer else 64
        self.placeholder = QPixmap(self._size, self._size)
        self.placeholder.fill(QColor(COLORS["track"]) if explorer else Qt.GlobalColor.transparent)
        self.covers: OrderedDict[int, QPixmap] = OrderedDict()
        self._failed: OrderedDict[int, float] = OrderedDict()
        self._pending: dict[int, Cancellation] = {}
        self._epoch = 0
        self._art_timer = QTimer(self, singleShot=True, interval=0)
        self._art_timer.timeout.connect(self._load_visible)
        self.verticalScrollBar().valueChanged.connect(self.schedule_art)
        if explorer:
            self.doubleClicked.connect(self._open_row)
        else:
            self.clicked.connect(self._open_row)

    def open_selected(self) -> None:
        self._open_row(self.currentIndex().siblingAtColumn(0))

    def _open_row(self, index: QModelIndex) -> None:
        if index.isValid() and index.column() < self.rows.columnCount() - 1:
            self._shell.open_game(GameRoute(self.rows.rows[index.row()].game.id))

    def action_rect(self, rect: QRect) -> QRect:
        size = 36 if self.rows.explorer else 40
        return QRect(rect.center().x() - size // 2, rect.center().y() - size // 2, size, size)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        point = event.position().toPoint()
        index = self.indexAt(point)
        super().mouseReleaseEvent(event)
        if (event.button() == Qt.MouseButton.LeftButton and index.isValid()
                and index.column() == self.rows.columnCount() - 1
                and self.action_rect(self.visualRect(index)).contains(point)):
            self.action_requested.emit(self.rows.rows[index.row()].game.id)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        index = self.currentIndex()
        if index.isValid():
            if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
                self._open_row(index.siblingAtColumn(0))
                return
            if event.key() == Qt.Key.Key_Space:
                self.action_requested.emit(self.rows.rows[index.row()].game.id)
                return
        super().keyPressEvent(event)

    def replace(self, rows: tuple[CatalogRow, ...], consoles: dict[int, str], *, retain: bool = True) -> None:
        index = self.currentIndex()
        game_id = self.rows.rows[index.row()].game.id if retain and index.isValid() else None
        scroll = self.verticalScrollBar().value() if retain else 0
        self.rows.replace(rows, consoles)
        position = self.rows.positions.get(game_id)
        if position is not None:
            self.setCurrentIndex(self.rows.index(position, index.column()))
        self.verticalScrollBar().setValue(scroll)
        self.schedule_art()

    def _sort(self, column: int) -> None:
        if column >= len(EXPLORER_HEADERS) - 1:
            self.horizontalHeader().setSortIndicator(self.rows.column, self.rows.order)
            return
        order = SORT.DescendingOrder if self.rows.column == column and self.rows.order == SORT.AscendingOrder else SORT.AscendingOrder
        self.rows.column, self.rows.order = column, order
        self.horizontalHeader().setSortIndicator(column, order)
        self.replace(self.rows.rows, self.rows.consoles)

    def set_display(self, display: Display) -> None:
        self._display = display
        self.clear_art()

    def clear_art(self) -> None:
        self._epoch += 1
        for token in self._pending.values():
            token.cancel()
        self._pending.clear()
        self.covers.clear()
        self._failed.clear()
        self.viewport().update()
        self.schedule_art()

    def schedule_art(self) -> None:
        self._art_timer.start(0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_art_timer"):
            self.schedule_art()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.schedule_art()

    def hideEvent(self, event: QHideEvent) -> None:
        self._art_timer.stop()
        for token in self._pending.values():
            token.cancel()
        self._pending.clear()
        super().hideEvent(event)

    def _load_visible(self) -> None:
        if not self.isVisible() or not self.rows.rows:
            return
        first = self.rowAt(0)
        if first < 0:
            return
        last = self.rowAt(self.viewport().height() - 1)
        visible = self.rows.rows[first:last + 1 if last >= 0 else len(self.rows.rows)]
        visible_ids = {row.game.id for row in visible}
        for game_id in tuple(self._pending):
            if game_id not in visible_ids:
                self._pending.pop(game_id).cancel()
        now = monotonic()
        retry_at = None
        for row in visible:
            game_id = row.game.id
            if game_id in self.covers:
                self.covers.move_to_end(game_id)
            elif self._failed.get(game_id, 0) > now:
                deadline = self._failed[game_id]
                retry_at = deadline if retry_at is None else min(deadline, retry_at)
            elif game_id not in self._pending and len(self._pending) < 4:
                self._load(row)
        if retry_at is not None:
            self._art_timer.start(max(1, int((retry_at - now) * 1000) + 1))

    def _load(self, row: CatalogRow) -> None:
        game_id = row.game.id
        epoch = self._epoch
        artwork = self._artwork
        request = ArtRequest("game", self._size, game=row.game, console_name=self.rows.console(row))

        def work(token: Cancellation) -> ArtworkImage | None:
            token.check()
            return artwork.load(request, token)

        def complete(image: ArtworkImage | None) -> None:
            if self._epoch != epoch or self._pending.get(game_id) is not token:
                return
            self._pending.pop(game_id)
            if image is None:
                self._failed[game_id] = monotonic() + 30
                self._failed.move_to_end(game_id)
            else:
                pixels = QImage(image.rgba, image.width, image.height, image.width * 4,
                                QImage.Format.Format_RGBA8888)
                self.covers[game_id] = QPixmap.fromImage(
                    pixels.scaled(self._size, self._size, Qt.AspectRatioMode.KeepAspectRatio)
                )
                self._failed.pop(game_id, None)
                capacity = (4 * 1024 * 1024) // (4 * self._size ** 2)
                if len(self.covers) > capacity:
                    self.covers.popitem(last=False)
                self.viewport().update()
            self.schedule_art()

        def failed(_: TrackerError) -> None:
            complete(None)

        token = self._shell.submit(work, complete, failed, display=self._display)
        self._pending[game_id] = token
