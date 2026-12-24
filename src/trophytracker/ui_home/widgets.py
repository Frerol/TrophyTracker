"""Small shared widgets for the Home and Awards views."""
from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap, QResizeEvent
from PySide6.QtWidgets import QLabel, QScrollArea, QSizePolicy, QWidget

from ..artwork import ArtworkImage
from ..ui_shell.components import label
from ..ui_shell.theme import COLORS


def scroll_area(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


def wrapped(text: str, role: str = "secondary") -> QLabel:
    widget = label(text, role)
    widget.setWordWrap(True)
    return widget


class ElidedLabel(QLabel):
    def __init__(self, text: str) -> None:
        super().__init__()
        self._full = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)
        self.setToolTip(text)
        self.setAccessibleName(text)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, self.width()))


def pixmap(image: ArtworkImage) -> QPixmap:
    data = QImage(image.rgba, image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(data)


def image_slot(size: int, fallback: str = "") -> QLabel:
    slot = label(fallback, "caption")
    slot.setFixedSize(size, size)
    slot.setAlignment(Qt.AlignmentFlag.AlignCenter)
    slot.setStyleSheet(f"background: {COLORS['raised']}; border-radius: 8px;")
    return slot


def as_utc(date: datetime) -> datetime:
    return date.replace(tzinfo=UTC) if date.utcoffset() is None else date.astimezone(UTC)


def counted(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count:,} {singular if count == 1 else plural or singular + 's'}"
