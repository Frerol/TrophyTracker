"""Painted, virtualized adaptive cover grid for the Library page."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import math

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QHelpEvent, QKeyEvent, QMouseEvent,
    QPainter, QPainterPath, QPen, QPolygonF,
)
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QToolTip

from ..console_names import console_name
from ..domain import LibraryEntry
from .covers import CoverCache
from .formatting import (
    card_accessible_text, card_caption, card_tooltip, console_abbreviation, progress_caption,
)
from ..ui_shell.theme import COLORS

CARD_MIN_WIDTH = 200
CARD_GAP = 16
CARD_HEIGHT = 282
CARD_RADIUS = 12
COVER_BOX = 128
PLAY_WIDTH = 86
PLAY_HEIGHT = 40


def column_count(width: int) -> int:
    """Compute columns for the viewport width with 200 px cards and slack."""
    if width <= 0:
        return 2
    columns = max(2, (width - 1) // CARD_MIN_WIDTH)
    while columns > 2 and columns * CARD_MIN_WIDTH + (columns - 1) * CARD_GAP > width:
        columns -= 1
    return columns


def _wrap_two_lines(text: str, metrics: QFontMetrics, width: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    index = 0
    while index < len(words):
        word = words[index]
        candidate = f"{current} {word}".strip()
        if metrics.horizontalAdvance(candidate) <= width or not current:
            current = candidate
            index += 1
            continue
        lines.append(current)
        current = ""
        if len(lines) == 1:
            break
    if len(lines) < 2:
        remaining = " ".join([current, *words[index:]]).strip() if lines else current
        if not lines and remaining:
            lines.append(metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, width))
        elif lines:
            remaining = " ".join(words[index:]).strip()
            if remaining:
                lines.append(metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, width))
    else:
        remaining = " ".join([current, *words[index:]]).strip()
        if remaining:
            lines.append(metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, width))
    return lines[:2] or [""]


class CoverGrid(QAbstractScrollArea):
    """Virtualized painted cover cards with hit-tested Play actions."""

    cover_requested = Signal(object)
    activated = Signal(int)
    play_requested = Signal(int)
    context_requested = Signal(int, object)
    selection_changed = Signal(int)

    def __init__(self, covers: CoverCache, parent=None) -> None:
        super().__init__(parent)
        self.covers = covers
        self._entries: tuple[LibraryEntry, ...] = ()
        self._console_names: dict[int, str] = {}
        self._configured: frozenset[int] = frozenset()
        self._selected: int | None = None
        self._hover: int | None = None
        self._hover_play: int | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Library cover grid")
        self.setAccessibleDescription("No cards")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setSingleStep(72)
        self.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.viewport().setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        self.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def entries(self) -> tuple[LibraryEntry, ...]:
        return self._entries

    @property
    def columns(self) -> int:
        return column_count(self.viewport().width())

    @property
    def selected_index(self) -> int | None:
        return self._selected

    def console_name(self, console_id: int) -> str:
        return console_name(console_id, self._console_names.get(console_id))

    def set_data(self, entries: Sequence[LibraryEntry], console_names: Mapping[int, str],
                 configured_consoles: set[int] | frozenset[int], *,
                 preserve_scroll: bool = True) -> None:
        old_selection = self._selected_identity()
        old_scroll = self.verticalScrollBar().value()
        self._entries = tuple(entries)
        self._console_names = dict(console_names)
        self._configured = frozenset(configured_consoles)
        self._hover = None
        self._hover_play = None
        self._selected = self._find_identity(old_selection) if old_selection else None
        self._update_scrollbars()
        if preserve_scroll:
            self.verticalScrollBar().setValue(min(old_scroll, self.verticalScrollBar().maximum()))
        else:
            self.verticalScrollBar().setValue(0)
        self._sync_accessible()
        self.viewport().update()

    def _selected_identity(self) -> tuple[str, int] | None:
        if self._selected is None or self._selected >= len(self._entries):
            return None
        return self._identity(self._entries[self._selected])

    @staticmethod
    def _identity(entry: LibraryEntry) -> tuple[str, int]:
        if entry.game is not None:
            return ("game", entry.game.id)
        rom_id = entry.copies[0].id if entry.copies else 0
        return ("rom", rom_id)

    def _find_identity(self, identity: tuple[str, int]) -> int | None:
        for index, entry in enumerate(self._entries):
            if self._identity(entry) == identity:
                return index
        return None

    def select(self, index: int | None) -> None:
        if index is not None and not 0 <= index < len(self._entries):
            index = None
        if index == self._selected:
            return
        self._selected = index
        self._sync_accessible()
        self.viewport().update()
        if index is not None:
            self.selection_changed.emit(index)

    def _sync_accessible(self) -> None:
        if self._selected is None or self._selected >= len(self._entries):
            if self._entries:
                self.setAccessibleDescription(
                    f"{len(self._entries)} cards. First card: {self.accessible_text(0)}")
            else:
                self.setAccessibleDescription("No cards")
            return
        self.setAccessibleDescription(self.accessible_text(self._selected))

    def accessible_text(self, index: int) -> str:
        if not 0 <= index < len(self._entries):
            return ""
        entry = self._entries[index]
        return card_accessible_text(entry, self.console_name(entry.console_id),
                                    entry.console_id in self._configured)

    def tooltip_for(self, index: int) -> str:
        if not 0 <= index < len(self._entries):
            return ""
        entry = self._entries[index]
        return card_tooltip(entry, self.console_name(entry.console_id))

    def play_enabled(self, index: int) -> bool:
        if not 0 <= index < len(self._entries):
            return False
        return self._entries[index].console_id in self._configured

    def _content_metrics(self) -> tuple[int, int, int, int]:
        width = max(1, self.viewport().width())
        columns = column_count(width)
        card_width = max(1, (width - CARD_GAP * (columns - 1)) // columns)
        rows = math.ceil(len(self._entries) / columns) if self._entries else 0
        content_height = rows * CARD_HEIGHT + max(0, rows - 1) * CARD_GAP
        return columns, card_width, rows, content_height

    def _update_scrollbars(self) -> None:
        _, _, _, content_height = self._content_metrics()
        bar = self.verticalScrollBar()
        maximum = max(0, content_height - self.viewport().height())
        bar.setRange(0, maximum)
        bar.setPageStep(max(1, self.viewport().height()))

    def _scroll_changed(self, _: int) -> None:
        self.viewport().update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_scrollbars()
        self.viewport().update()

    def content_rect(self, index: int) -> QRect:
        if not 0 <= index < len(self._entries):
            return QRect()
        columns, card_width, _, _ = self._content_metrics()
        row, column = divmod(index, columns)
        return QRect(column * (card_width + CARD_GAP), row * (CARD_HEIGHT + CARD_GAP),
                     card_width, CARD_HEIGHT)

    def card_rect(self, index: int) -> QRect:
        rect = self.content_rect(index)
        if rect.isNull():
            return rect
        return rect.translated(0, -self.verticalScrollBar().value())

    def play_rect(self, index: int) -> QRect:
        card = self.card_rect(index)
        if card.isNull():
            return QRect()
        x = card.x() + (card.width() - PLAY_WIDTH) // 2
        y = card.y() + CARD_HEIGHT - 12 - PLAY_HEIGHT
        return QRect(x, y, PLAY_WIDTH, PLAY_HEIGHT)

    def index_at(self, position: QPoint) -> int | None:
        if not self._entries:
            return None
        columns, card_width, _, _ = self._content_metrics()
        x = position.x()
        y = position.y() + self.verticalScrollBar().value()
        if x < 0 or y < 0:
            return None
        column_stride = card_width + CARD_GAP
        row_stride = CARD_HEIGHT + CARD_GAP
        column = x // column_stride
        row = y // row_stride
        if column >= columns:
            return None
        if x - column * column_stride >= card_width:
            return None
        if y - row * row_stride >= CARD_HEIGHT:
            return None
        index = row * columns + int(column)
        return index if index < len(self._entries) else None

    def hit_kind(self, position: QPoint, index: int) -> str:
        if self.play_rect(index).contains(position):
            return "play"
        return "card"

    def scroll_to_index(self, index: int) -> None:
        rect = self.content_rect(index)
        if rect.isNull():
            return
        bar = self.verticalScrollBar()
        viewport_height = max(1, self.viewport().height())
        if rect.top() < bar.value():
            bar.setValue(rect.top())
        elif rect.bottom() + 1 > bar.value() + viewport_height:
            bar.setValue(rect.bottom() + 1 - viewport_height)

    def visible_indexes(self, margin: int = 0) -> tuple[int, ...]:
        if not self._entries:
            return ()
        columns, _, rows, _ = self._content_metrics()
        scroll = self.verticalScrollBar().value()
        height = max(1, self.viewport().height())
        first_row = max(0, (scroll - margin) // (CARD_HEIGHT + CARD_GAP))
        last_row = min(rows - 1, (scroll + height + margin) // (CARD_HEIGHT + CARD_GAP))
        result = []
        for row in range(first_row, last_row + 1):
            start = row * columns
            end = min(len(self._entries), start + columns)
            result.extend(range(start, end))
        return tuple(result)

    def paintEvent(self, event) -> None:
        painter = QPainter(self.viewport())
        try:
            painter.fillRect(self.viewport().rect(), QColor(COLORS["background"]))
            if not self._entries:
                return
            columns, card_width, _, _ = self._content_metrics()
            scroll = self.verticalScrollBar().value()
            viewport_rect = self.viewport().rect()
            pending: list[LibraryEntry] = []
            for index in self.visible_indexes():
                row, _ = divmod(index, columns)
                rect = QRect(
                    (index % columns) * (card_width + CARD_GAP),
                    row * (CARD_HEIGHT + CARD_GAP) - scroll,
                    card_width, CARD_HEIGHT,
                )
                if not rect.intersects(viewport_rect):
                    continue
                self._paint_card(painter, index, rect)
                entry = self._entries[index]
                if self.covers.mark_pending(entry):
                    pending.append(entry)
            for entry in pending:
                self.cover_requested.emit(entry)
        finally:
            painter.end()

    def _paint_card(self, painter: QPainter, index: int, rect: QRect) -> None:
        entry = self._entries[index]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), CARD_RADIUS, CARD_RADIUS)
        painter.fillPath(path, QColor(COLORS["panel"]))

        if self.hasFocus() and self._selected == index:
            border = COLORS["turquoise"]
        elif self._selected == index:
            border = COLORS["gold"]
        elif self._hover == index:
            border = COLORS["outline_raised"]
        else:
            border = None
        if border is not None:
            pen = QPen(QColor(border), 2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            inner = QRectF(rect).adjusted(1, 1, -1, -1)
            painter.drawRoundedRect(inner, CARD_RADIUS - 1, CARD_RADIUS - 1)

        margin = 12
        cover_rect = QRect(rect.x() + (rect.width() - COVER_BOX) // 2, rect.y() + 12,
                           COVER_BOX, COVER_BOX)
        cover = self.covers.get(entry)
        if cover is not None:
            cover_path = QPainterPath()
            cover_path.addRoundedRect(QRectF(cover_rect), 8, 8)
            painter.save()
            painter.setClipPath(cover_path)
            painter.drawImage(cover_rect, cover)
            painter.restore()
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["raised"]))
            painter.drawRoundedRect(QRectF(cover_rect), 8, 8)
            placeholder_font = QFont(self.font())
            placeholder_font.setPixelSize(20)
            placeholder_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(placeholder_font)
            painter.setPen(QColor(COLORS["secondary"]))
            painter.drawText(cover_rect, Qt.AlignmentFlag.AlignCenter,
                             console_abbreviation(entry.console_id, self.console_name(entry.console_id)))

        title_font = QFont(self.font())
        title_font.setPixelSize(14)
        title_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(COLORS["text"]))
        metrics = QFontMetrics(title_font)
        title_top = cover_rect.bottom() + 9
        line_height = metrics.lineSpacing()
        for line_index, line in enumerate(_wrap_two_lines(entry.title, metrics, rect.width() - margin * 2)):
            painter.drawText(
                QRect(rect.x() + margin, title_top + line_index * line_height,
                      rect.width() - margin * 2, line_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                line,
            )

        caption_font = QFont(self.font())
        caption_font.setPixelSize(12)
        painter.setFont(caption_font)
        painter.setPen(QColor(COLORS["secondary"]))
        caption_metrics = QFontMetrics(caption_font)
        caption_top = title_top + line_height * 2 + 1
        caption = caption_metrics.elidedText(
            card_caption(entry, self.console_name(entry.console_id)),
            Qt.TextElideMode.ElideRight, rect.width() - margin * 2,
        )
        painter.drawText(
            QRect(rect.x() + margin, caption_top, rect.width() - margin * 2,
                  caption_metrics.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, caption,
        )

        bar_top = caption_top + caption_metrics.height() + 5
        bar_width = max(1, rect.width() - margin * 2)
        _, fraction = progress_caption(entry)
        if fraction is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["track"]))
            painter.drawRoundedRect(QRectF(rect.x() + margin, bar_top, bar_width, 6), 3, 3)
            filled = int(round(bar_width * max(0.0, min(1.0, fraction))))
            if filled > 0:
                painter.setBrush(QColor(COLORS["gold"]))
                painter.drawRoundedRect(QRectF(rect.x() + margin, bar_top, filled, 6), 3, 3)

        play_enabled = entry.console_id in self._configured
        play_rect = self.play_rect(index)
        reason_top = play_rect.y() - 20
        if not play_enabled:
            reason_font = QFont(self.font())
            reason_font.setPixelSize(11)
            reason_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(reason_font)
            painter.setPen(QColor(COLORS["secondary"]))
            painter.drawText(
                QRect(rect.x() + margin, reason_top, rect.width() - margin * 2, 16),
                Qt.AlignmentFlag.AlignCenter, "No emulator",
            )

        play_hover = self._hover_play == index and play_enabled
        painter.setPen(QPen(QColor(COLORS["outline_raised"] if play_enabled else COLORS["divider"]), 2))
        if not play_enabled:
            painter.setBrush(QColor(COLORS["panel"]))
        elif play_hover:
            painter.setBrush(QColor(COLORS["hover"]))
        else:
            painter.setBrush(QColor(COLORS["raised"]))
        painter.drawRoundedRect(QRectF(play_rect).adjusted(1, 1, -1, -1), 8, 8)

        label_font = QFont(self.font())
        label_font.setPixelSize(11)
        label_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(label_font)
        painter.setPen(QColor(COLORS["text"] if play_enabled else COLORS["inactive_text"]))
        label_width = QFontMetrics(label_font).horizontalAdvance("Play")
        icon_x = play_rect.x() + (play_rect.width() - label_width - 17) // 2
        center_y = play_rect.y() + play_rect.height() // 2
        painter.drawText(QRect(icon_x + 17, play_rect.y(), label_width, play_rect.height()),
                         Qt.AlignmentFlag.AlignVCenter, "Play")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["gold"] if play_enabled else COLORS["inactive_text"]))
        painter.drawPolygon(QPolygonF([
            QPoint(icon_x, center_y - 6),
            QPoint(icon_x + 9, center_y),
            QPoint(icon_x, center_y + 6),
        ]))
        painter.restore()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        position = event.position().toPoint()
        index = self.index_at(position)
        if event.button() == Qt.MouseButton.RightButton:
            if index is not None:
                self.select(index)
                self.context_requested.emit(index, event.globalPosition().toPoint())
                event.accept()
                return
        elif event.button() == Qt.MouseButton.LeftButton and index is not None:
            self.select(index)
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            if self.hit_kind(position, index) == "play":
                if self.play_enabled(index):
                    self.play_requested.emit(index)
                event.accept()
                return
            if self._entries[index].game is not None:
                self.activated.emit(index)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            position = event.position().toPoint()
            index = self.index_at(position)
            if (index is not None and self._entries[index].game is None
                    and self.hit_kind(position, index) != "play"):
                self.select(index)
                self.activated.emit(index)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        position = event.position().toPoint()
        index = self.index_at(position)
        play = index if index is not None and self.play_rect(index).contains(position) else None
        if index != self._hover or play != self._hover_play:
            self._hover = index
            self._hover_play = play
            self.viewport().update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover is not None or self._hover_play is not None:
            self._hover = None
            self._hover_play = None
            self.viewport().update()
        super().leaveEvent(event)

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            help_event = event
            if isinstance(help_event, QHelpEvent):
                index = self.index_at(help_event.pos())
                if index is not None:
                    QToolTip.showText(help_event.globalPos(), self.tooltip_for(index),
                                      self.viewport())
                else:
                    QToolTip.hideText()
                return True
        if event.type() == QEvent.Type.Leave:
            if self._hover is not None or self._hover_play is not None:
                self._hover = None
                self._hover_play = None
                self.viewport().update()
        return super().viewportEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        if self._selected is None and self._entries:
            self.select(0)
        else:
            self.viewport().update()
        self._sync_accessible()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.viewport().update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._entries:
            super().keyPressEvent(event)
            return
        key = event.key()
        columns = self.columns
        current = self._selected if self._selected is not None else 0
        target = current
        if key == Qt.Key.Key_Left:
            target = max(0, current - 1)
        elif key == Qt.Key.Key_Right:
            target = min(len(self._entries) - 1, current + 1)
        elif key == Qt.Key.Key_Up:
            target = max(0, current - columns)
        elif key == Qt.Key.Key_Down:
            target = min(len(self._entries) - 1, current + columns)
        elif key == Qt.Key.Key_Home:
            target = 0
        elif key == Qt.Key.Key_End:
            target = len(self._entries) - 1
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.select(current)
            if key == Qt.Key.Key_Space:
                self.play_requested.emit(current)
            else:
                self.activated.emit(current)
            event.accept()
            return
        elif key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and
                                        event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.select(current)
            rect = self.card_rect(current)
            self.context_requested.emit(current, self.viewport().mapToGlobal(rect.center()))
            event.accept()
            return
        else:
            super().keyPressEvent(event)
            return
        self.select(target)
        self.scroll_to_index(target)
        event.accept()
