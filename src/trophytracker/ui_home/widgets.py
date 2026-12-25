"""Small shared widgets for the Home and Awards views."""
from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QScrollArea, QWidget

from ..artwork import ArtworkImage
from ..ui_shell.components import IconTile


def scroll_area(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    area.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    area.verticalScrollBar().setProperty("compact", True)
    return area


def pixmap(image: ArtworkImage) -> QPixmap:
    data = QImage(image.rgba, image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(data)


def image_slot(size: int, fallback: str = "") -> QLabel:
    return IconTile(fallback, size)


def as_utc(date: datetime) -> datetime:
    return date.replace(tzinfo=UTC) if date.utcoffset() is None else date.astimezone(UTC)


def counted(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count:,} {singular if count == 1 else plural or singular + 's'}"
