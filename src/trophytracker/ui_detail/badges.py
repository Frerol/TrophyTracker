"""Visible-row badge requests backed by the bounded artwork service."""
from collections import OrderedDict
import re

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPixmap
from PySide6.QtWidgets import QTableWidget

from ..artwork import ArtRequest, ArtworkImage
from ..jobs import Cancellation
from ..ui_shell.ports import Display, Services, ShellPort
from ..ui_shell.theme import COLORS


def badge_request(badge: str | None, size: int) -> ArtRequest | None:
    if badge and re.fullmatch(r"[0-9]{1,20}", badge):
        return ArtRequest("award", size, fragment=f"/Badge/{badge}.png")
    return None


def pixmap(image: ArtworkImage) -> QPixmap:
    return QPixmap.fromImage(QImage(image.rgba, image.width, image.height, QImage.Format.Format_RGBA8888))


class BadgeTable(QTableWidget):
    def __init__(self, services: Services, shell: ShellPort) -> None:
        super().__init__(0, 4)
        self.services = services
        self.shell = shell
        self.display = Display(None, -1)
        self.requests: tuple[ArtRequest | None, ...] = ()
        self._icons: OrderedDict[ArtRequest, QIcon] = OrderedDict()
        self._pending: dict[ArtRequest, Cancellation] = {}
        self._painted: set[int] = set()
        blank = QPixmap(36, 36)
        blank.fill(QColor(COLORS["track"]))
        self.fallback = QIcon(blank)
        self.timer = QTimer(self, interval=0, singleShot=True)
        self.timer.timeout.connect(self._visible_badges)
        self.verticalScrollBar().valueChanged.connect(self.schedule)

    def schedule(self) -> None:
        self.timer.start()

    def replace_badges(self, requests: tuple[ArtRequest | None, ...]) -> None:
        self._painted.clear()
        self.requests = requests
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
        requests = {self.requests[row] for row in visible}
        for request in self._pending.keys() - requests:
            self._pending.pop(request).cancel()
        for row in self._painted - visible:
            self.item(row, 0).setIcon(self.fallback)
        self._painted.intersection_update(visible)
        for row in sorted(visible):
            request = self.requests[row]
            if request in self._icons:
                self._icons.move_to_end(request)
                self.item(row, 0).setIcon(self._icons[request])
                self._painted.add(row)
            elif request is not None and request not in self._pending and len(self._pending) < 4:
                self._load(request)

    def _load(self, request: ArtRequest) -> None:
        artwork = self.services.artwork

        def complete(image: ArtworkImage | None) -> None:
            if self._pending.get(request) is not token:
                return
            self._pending.pop(request)
            self._icons[request] = QIcon(pixmap(image)) if image is not None else self.fallback
            while len(self._icons) > 64:
                self._icons.popitem(last=False)
            self.schedule()

        token = self.shell.submit(lambda cancel: artwork.load(request, cancel),
                                  complete, lambda error: complete(None), display=self.display)
        self._pending[request] = token
