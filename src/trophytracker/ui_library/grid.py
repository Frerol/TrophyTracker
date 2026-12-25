"""Painted, virtualized adaptive cover grid for the Library page."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import math

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QHelpEvent, QKeyEvent, QMouseEvent,
    QImage, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QToolTip

from ..console_names import console_name
from ..domain import LibraryEntry
from .covers import CoverCache
from .formatting import (
    card_accessible_text, card_status, card_tooltip, console_abbreviation, progress_caption,
)
from .states import CardState, EntryKey, entry_key
from ..ui_shell.theme import COLORS, COVER_TONES

CARD_MIN_WIDTH = 200
CARD_GAP = 16
CARD_HEIGHT = 250
CARD_RADIUS = 12
CARD_MARGIN = 14
COVER_HEIGHT = 110
COVER_BOX = 96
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
    help_requested = Signal(int)
    context_requested = Signal(int, object)
    selection_changed = Signal(int)

    def __init__(self, covers: CoverCache, parent=None) -> None:
        super().__init__(parent)
        self.covers = covers
        self._entries: tuple[LibraryEntry, ...] = ()
        self._console_names: dict[int, str] = {}
        self._configured: frozenset[int] = frozenset()
        self._states: dict[EntryKey, CardState] = {}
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
                 states: Mapping[EntryKey, CardState] | None = None,
                 preserve_scroll: bool = True) -> None:
        old_selection = self._selected_identity()
        old_scroll = self.verticalScrollBar().value()
        self._entries = tuple(entries)
        self._console_names = dict(console_names)
        self._configured = frozenset(configured_consoles)
        self._states = dict(states or {})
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

    def _selected_identity(self) -> EntryKey | None:
        if self._selected is None or self._selected >= len(self._entries):
            return None
        return entry_key(self._entries[self._selected])

    def _find_identity(self, identity: EntryKey) -> int | None:
        for index, entry in enumerate(self._entries):
            if entry_key(entry) == identity:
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
                                    entry.console_id in self._configured, self.state(index))

    def tooltip_for(self, index: int) -> str:
        if not 0 <= index < len(self._entries):
            return ""
        entry = self._entries[index]
        return card_tooltip(entry, self.console_name(entry.console_id), self.state(index))

    def state(self, index: int) -> CardState:
        return self._states.get(entry_key(self._entries[index]), CardState.READY)

    def play_enabled(self, index: int) -> bool:
        if not 0 <= index < len(self._entries):
            return False
        return not self.state(index).problem and self._entries[index].console_id in self._configured

    def action_text(self, index: int) -> str:
        """The label of the card's only button."""
        if self.state(index).problem:
            return "How to fix"
        return "Play" if self.play_enabled(index) else "Set up emulator"

    def _run_action(self, index: int) -> None:
        (self.play_requested if self.play_enabled(index) else self.help_requested).emit(index)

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
        return QRect(card.x() + CARD_MARGIN, card.y() + CARD_HEIGHT - CARD_MARGIN - PLAY_HEIGHT,
                     card.width() - CARD_MARGIN * 2, PLAY_HEIGHT)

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

    def _font(self, size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(size)
        font.setWeight(weight)
        return font

    def _paint_cover(self, painter: QPainter, entry: LibraryEntry, state: CardState, area: QRect) -> None:
        cover = self.covers.get(entry)
        if cover is None:
            initials = "".join(character for character in entry.title if character.isalnum())[:2]
            muted = state is CardState.FOLDER_UNAVAILABLE
            tone = COVER_TONES[sum(map(ord, entry.title)) % len(COVER_TONES)]
            painter.fillRect(area, QColor(COLORS["divider"] if muted else tone))
            painter.setFont(self._font(32, QFont.Weight.Bold))
            painter.setPen(QColor(COLORS["secondary"] if muted else COLORS["on_gold"]))
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter,
                             initials.title() or console_abbreviation(
                                 entry.console_id, self.console_name(entry.console_id)))
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if state is CardState.FOLDER_UNAVAILABLE:
            cover = cover.convertToFormat(QImage.Format.Format_Grayscale8)
        # A square cover would lose half of itself in this wide area, so it is
        # shown whole over a blurred copy of its own colours.
        blurred = cover.scaled(6, 6, Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        painter.drawImage(QRectF(area), blurred, QRectF(1, 1, 4, 4))
        painter.fillRect(area, QColor(20, 18, 28, 120))
        box = QRect(0, 0, COVER_BOX, COVER_BOX)
        box.moveCenter(area.center())
        painter.save()
        rounded = QPainterPath()
        rounded.addRoundedRect(QRectF(box), 8, 8)
        painter.setClipPath(rounded, Qt.ClipOperation.IntersectClip)
        painter.drawImage(box, cover)
        painter.restore()

    def _paint_card(self, painter: QPainter, index: int, rect: QRect) -> None:
        entry = self._entries[index]
        state = self.state(index)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), CARD_RADIUS, CARD_RADIUS)
        painter.fillPath(path, QColor(COLORS["panel"]))
        painter.save()
        painter.setClipPath(path)
        self._paint_cover(painter, entry, state, QRect(rect.x(), rect.y(), rect.width(), COVER_HEIGHT))
        painter.restore()

        left = rect.x() + CARD_MARGIN
        width = max(1, rect.width() - CARD_MARGIN * 2)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        font = self._font(14, QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["text"]))
        top = rect.y() + COVER_HEIGHT + 10
        for line in _wrap_two_lines(entry.title, metrics, width):
            painter.drawText(QRect(left, top, width, metrics.lineSpacing()), align, line)
            top += metrics.lineSpacing()

        font = self._font(12)
        metrics = QFontMetrics(font)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["secondary"]))
        console = f"{console_abbreviation(entry.console_id, self.console_name(entry.console_id))} · "
        painter.drawText(QRect(left, top, width, metrics.height()), align, console)
        used = metrics.horizontalAdvance(console)
        if state.problem:
            painter.setPen(QColor(COLORS["gold"]))
        painter.drawText(QRect(left + used, top, max(1, width - used), metrics.height()), align,
                         metrics.elidedText(card_status(entry, state), Qt.TextElideMode.ElideRight,
                                            max(1, width - used)))

        button = self.play_rect(index)
        _, fraction = progress_caption(entry)
        if fraction is not None and not state.problem:
            bar = QRectF(left, button.y() - 16, width, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["track"]))
            painter.drawRoundedRect(bar, 3, 3)
            if fraction > 0:
                bar.setWidth(max(6.0, width * min(1.0, fraction)))
                painter.setBrush(QColor(COLORS["gold"]))
                painter.drawRoundedRect(bar, 3, 3)

        play = self.play_enabled(index)
        hovered = self._hover_play == index
        tone = ("gold_hover" if hovered else "gold") if play else ("hover" if hovered else "raised")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS[tone]))
        painter.drawRoundedRect(QRectF(button), 8, 8)
        painter.setFont(self._font(14, QFont.Weight.DemiBold))
        painter.setPen(QColor(COLORS["on_gold" if play else "text"]))
        painter.drawText(button, Qt.AlignmentFlag.AlignCenter, self.action_text(index))

        border = None
        if self._selected == index:
            border = "turquoise" if self.hasFocus() else "gold"
        elif self._hover == index:
            border = "outline_raised"
        if border is not None:
            painter.setPen(QPen(QColor(COLORS[border]), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), CARD_RADIUS - 1, CARD_RADIUS - 1)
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
                self._run_action(index)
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
                self._run_action(current)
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
