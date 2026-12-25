"""Visible-row badge requests backed by the bounded artwork service."""
from collections import OrderedDict
import re

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import QTableWidget

from ..artwork import ArtRequest, ArtworkImage
from ..errors import Cancelled
from ..jobs import Cancellation
from ..ui_shell.ports import Display, Services, ShellPort
from ..ui_shell.theme import COLORS

BADGE_SIZE = 52


def badge_request(badge: str | None, size: int) -> ArtRequest | None:
    if badge and re.fullmatch(r"[0-9]{1,20}", badge):
        return ArtRequest("award", size, fragment=f"/Badge/{badge}.png")
    return None


def pixmap(image: ArtworkImage) -> QPixmap:
    return QPixmap.fromImage(QImage(image.rgba, image.width, image.height, QImage.Format.Format_RGBA8888))


def greyscale(image: ArtworkImage) -> ArtworkImage:
    """Convert RGBA pixels locally to luminance while preserving alpha."""
    data = bytearray(image.rgba)
    for offset in range(0, len(data), 4):
        red, green, blue = data[offset], data[offset + 1], data[offset + 2]
        level = (299 * red + 587 * green + 114 * blue + 500) // 1000
        data[offset] = data[offset + 1] = data[offset + 2] = level
    return ArtworkImage(image.width, image.height, bytes(data))


class _LoadedBadge:
    """A loaded colour badge with its locally derived grey icon kept beside it."""

    def __init__(self, image: ArtworkImage | None, fallback: QIcon) -> None:
        self._image = image
        self._colour = fallback if image is None else QIcon(pixmap(image))
        self._grey: QIcon | None = None

    def icon(self, grey: bool) -> QIcon:
        if not grey:
            return self._colour
        if self._grey is None:
            self._grey = (self._colour if self._image is None
                          else QIcon(pixmap(greyscale(self._image))))
        return self._grey


class BadgeTable(QTableWidget):
    opened = Signal(int)

    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__(0, 4)
        self.services = services
        self.shell = shell
        self.display = Display(None, -1)
        self.requests: tuple[ArtRequest | None, ...] = ()
        self._locked: tuple[bool, ...] = ()
        self._icons: OrderedDict[ArtRequest, _LoadedBadge] = OrderedDict()
        self._pending: dict[ArtRequest, Cancellation] = {}
        self._painted: set[int] = set()
        blank = QPixmap(BADGE_SIZE, BADGE_SIZE)
        blank.fill(QColor(COLORS["track"]))
        self.fallback = QIcon(blank)
        self.timer = QTimer(self, interval=0, singleShot=True)
        self.timer.timeout.connect(self._visible_badges)
        self.verticalScrollBar().valueChanged.connect(self.schedule)
        self.clicked.connect(lambda index: self.opened.emit(index.row()))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentRow() >= 0:
            self.opened.emit(self.currentRow())
            event.accept()
            return
        super().keyPressEvent(event)

    def schedule(self) -> None:
        self.timer.start()

    def replace_badges(self, requests: tuple[ArtRequest | None, ...],
                       locked: tuple[bool, ...] | None = None) -> None:
        flags = (False,) * len(requests) if locked is None else tuple(locked)
        if len(flags) != len(requests):
            raise ValueError("Badge states must match badge requests.")
        for row in self._painted:
            item = self.item(row, 0)
            if item is not None:
                item.setIcon(self.fallback)
        self._painted.clear()
        self.requests = requests
        self._locked = flags
        self.schedule()

    def stop(self) -> None:
        self.timer.stop()
        for token in self._pending.values():
            token.cancel()
        self._pending.clear()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "timer"):
            self.schedule()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.schedule()

    def _visible_badges(self) -> None:
        if not self.isVisible():
            return
        first = self.rowAt(0)
        last = self.rowAt(self.viewport().height() - 1)
        visible = set(range(first, last + 1 if last >= 0 else len(self.requests))) if first >= 0 else set()
        requests = {self.requests[row] for row in visible if self.requests[row] is not None}
        for request in self._pending.keys() - requests:
            self._pending.pop(request).cancel()
        for row in self._painted - visible:
            item = self.item(row, 0)
            if item is not None:
                item.setIcon(self.fallback)
        self._painted.intersection_update(visible)
        for row in sorted(visible):
            item = self.item(row, 0)
            if item is None:
                continue
            request = self.requests[row]
            if request is None:
                item.setIcon(self.fallback)
                self._painted.add(row)
                continue
            loaded = self._icons.get(request)
            if loaded is not None:
                self._icons.move_to_end(request)
                item.setIcon(loaded.icon(self._locked[row]))
                self._painted.add(row)
            elif request not in self._pending and len(self._pending) < 4:
                self._load(request)

    def _load(self, request: ArtRequest) -> None:
        artwork = self.services.artwork

        def complete(image: ArtworkImage | None) -> None:
            if self._pending.get(request) is not token:
                return
            self._pending.pop(request)
            self._icons[request] = _LoadedBadge(image, self.fallback)
            while len(self._icons) > 64:
                self._icons.popitem(last=False)
            self.schedule()

        try:
            token = self.shell.submit(lambda cancel: artwork.load(request, cancel),
                                      complete, lambda error: complete(None), display=self.display)
        except Cancelled:
            return
        self._pending[request] = token
