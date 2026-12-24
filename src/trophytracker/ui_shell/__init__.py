"""Shared GUI contracts and desktop entry point."""
from collections.abc import Sequence

from .ports import AchievementRoute, Display, GameRoute, Page, Services, ShellPort
from .components import Button, FlowLayout, MetricCard, ModeProgress, Panel, label, search_field, status_pill
from .theme import COLORS, apply_theme
from .settings import create_settings

__all__ = [
    "AchievementRoute", "Display", "GameRoute", "Page", "Services", "ShellPort",
    "Button", "FlowLayout", "MetricCard", "ModeProgress", "Panel", "label",
    "search_field", "status_pill", "COLORS", "apply_theme", "create_settings", "run",
]


def run(argv: Sequence[str] | None = None) -> int:
    from .application import run as run_application

    return run_application(argv)
