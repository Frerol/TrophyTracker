"""Offline console artwork selected by RetroAchievements console ID."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .components import IconTile
from .console_labels import console_abbreviation

_FILES = {
    1: "mega-drive.svg",
    2: "nintendo-64.svg",
    3: "super-nintendo.svg",
    4: "game-boy.svg",
    5: "game-boy-advance.svg",
    7: "nes.svg",
    8: "pc-engine.svg",
    12: "playstation.svg",
    16: "gamecube.svg",
    18: "nintendo-ds.svg",
    19: "wii.svg",
    20: "wii-u.svg",
    21: "playstation-2.svg",
    29: "msx.svg",
    30: "commodore-64.svg",
    39: "sega-saturn.svg",
    40: "dreamcast.svg",
    59: "zx-spectrum.svg",
    62: "nintendo-3ds.svg",
    82: "playstation-3.svg",
}
_renderers: dict[int, QSvgRenderer] = {}


def load_console_icons(assets: Path) -> None:
    """Prepare the bundled artwork with the rest of the startup theme assets."""
    _renderers.clear()
    for console_id, filename in _FILES.items():
        renderer = QSvgRenderer(str(assets / "consoles" / filename))
        if renderer.isValid():
            _renderers[console_id] = renderer


def console_tile(console_id: int, name: str, size: int = 64) -> IconTile:
    tile = IconTile(console_abbreviation(console_id, name), size)
    renderer = _renderers.get(console_id)
    if renderer is not None:
        scale = tile.devicePixelRatioF()
        width = round((size - 6) * scale)
        image = QPixmap(width, width)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        renderer.render(painter)
        painter.end()
        image.setDevicePixelRatio(scale)
        tile.setPixmap(image)
    return tile
