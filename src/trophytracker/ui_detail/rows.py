"""Paint one achievement as a card from the cells of its table row."""
from PySide6.QtCore import QModelIndex, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ..ui_shell.theme import COLORS
from .badges import BADGE_SIZE

ROW_HEIGHT = 92
_GAP = 10
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
UNLOCKED_ROLE = Qt.ItemDataRole.UserRole + 1


def two_lines(text: str, metrics: QFontMetrics, width: int) -> list[str]:
    """Wrap a description to at most two lines, eliding the rest."""
    first, words = "", text.split()
    while words and (not first or metrics.horizontalAdvance(f"{first} {words[0]}") <= width):
        first = f"{first} {words.pop(0)}".strip()
    lines = [metrics.elidedText(first, Qt.TextElideMode.ElideRight, width)]
    if words:
        lines.append(metrics.elidedText(" ".join(words), Qt.TextElideMode.ElideRight, width))
    return lines


class AchievementDelegate(QStyledItemDelegate):
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        title, description, points, state = (index.siblingAtColumn(column).data() or "" for column in range(4))
        unlocked = bool(index.data(UNLOCKED_ROLE))
        card = option.rect.adjusted(0, 0, -4, -_GAP)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = selected and option.widget is not None and option.widget.hasFocus()
        painter.setBrush(QColor(COLORS["raised" if hovered else "panel"]))
        painter.setPen(QPen(QColor(COLORS["turquoise" if focused else "outline_raised"]), 2)
                       if selected else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(card).adjusted(1, 1, -1, -1), 12, 12)

        badge = QRect(card.x() + 16, card.y() + (card.height() - BADGE_SIZE) // 2, BADGE_SIZE, BADGE_SIZE)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if isinstance(icon, QIcon):
            rounded = QPainterPath()
            rounded.addRoundedRect(QRectF(badge), 8, 8)
            painter.save()
            painter.setClipPath(rounded, Qt.ClipOperation.IntersectClip)
            icon.paint(painter, badge)
            painter.restore()

        strong, small, tag = QFont(option.font), QFont(option.font), QFont(option.font)
        strong.setPixelSize(14)
        strong.setWeight(QFont.Weight.DemiBold)
        small.setPixelSize(13)
        tag.setPixelSize(12)
        tag.setWeight(QFont.Weight.DemiBold)
        strong_metrics, small_metrics, tag_metrics = map(QFontMetrics, (strong, small, tag))

        points_text = f"{points} pts" if points.isdecimal() else points
        points_width = strong_metrics.horizontalAdvance(points_text)
        right = card.right() - 18
        painter.setFont(strong)
        painter.setPen(QColor(COLORS["gold" if points.isdecimal() else "secondary"]))
        painter.drawText(QRect(right - points_width, card.y(), points_width + 1, card.height()), _LEFT, points_text)

        left = badge.right() + 17
        width = max(1, right - points_width - 16 - left)
        lines = two_lines(description, small_metrics, width)
        height = 24 + len(lines) * small_metrics.lineSpacing()
        top = card.y() + (card.height() - height) // 2
        tag_width = tag_metrics.horizontalAdvance(state) + 20
        title_width = min(strong_metrics.horizontalAdvance(title) + 1, max(1, width - tag_width - 10))
        painter.setPen(QColor(COLORS["text"]))
        painter.drawText(QRect(left, top, title_width, 22), _LEFT,
                         strong_metrics.elidedText(title, Qt.TextElideMode.ElideRight, title_width))
        pill = QRectF(left + title_width + 10, top, tag_width, 22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["turquoise_soft" if unlocked else "raised"]))
        painter.drawRoundedRect(pill, 11, 11)
        painter.setFont(tag)
        painter.setPen(QColor(COLORS["turquoise" if unlocked else "secondary"]))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, state)
        painter.setFont(small)
        painter.setPen(QColor(COLORS["secondary"]))
        for number, line in enumerate(lines):
            painter.drawText(QRect(left, top + 24 + number * small_metrics.lineSpacing(), width,
                                   small_metrics.lineSpacing()), _LEFT, line)
        painter.restore()
