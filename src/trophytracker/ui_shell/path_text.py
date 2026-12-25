"""Show home-relative paths while keeping full paths for storage and access."""
from pathlib import Path

from PySide6.QtWidgets import QLabel

from .components import ElidedLabel


def display_path(path: Path, home: Path | None) -> str:
    if home is not None and path.is_relative_to(home):
        return str(Path("~") / path.relative_to(home))
    return str(path)


def entered_path(value: str, home: Path | None) -> Path:
    path = Path(value)
    if home is not None and path.parts[:1] == ("~",):
        return home.joinpath(*path.parts[1:])
    return path


def path_label(path: Path, home: Path | None, suffix: str = "") -> QLabel:
    widget = ElidedLabel(display_path(path, home) + suffix, "secondary", middle=True)
    widget.setToolTip(str(path))
    widget.setAccessibleName(str(path) + suffix)
    return widget
