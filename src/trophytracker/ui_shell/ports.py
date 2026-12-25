"""Public UI-thread contracts shared by the desktop pages."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypeVar

from PySide6.QtWidgets import QWidget

from ..domain import Account
from ..errors import TrackerError
from ..jobs import Cancellation, JobContext, JobHandle, JobSnapshot

if TYPE_CHECKING:
    from ..artwork import Artwork
    from ..foundation import Foundation
    from ..launch import Launch
    from ..library import Library
    from ..sync import Sync
    from ..transfer import Transfer

Destination = Literal["home", "library", "lists", "settings"]
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Display:
    account: Account | None
    generation: int

    def matches(self, other: Display) -> bool:
        return (self.generation == other.generation
                and (self.account.id if self.account else None)
                == (other.account.id if other.account else None))


@dataclass(frozen=True, slots=True)
class Services:
    foundation: Foundation
    library: Library
    sync: Sync
    artwork: Artwork
    launch: Launch
    transfer: Transfer


@dataclass(frozen=True, slots=True)
class GameRoute:
    game_id: int


@dataclass(frozen=True, slots=True)
class AchievementRoute:
    game_id: int
    achievement_id: int


class ShellPort(Protocol):
    def display(self) -> Display: ...
    def navigate(self, destination: Destination) -> None: ...
    def configure_emulator(self, console_id: int) -> None: ...
    def manage_rom_folders(self) -> None: ...
    def manage_accounts(self) -> None: ...
    def manage_sync(self) -> None: ...
    def scan_rom_folders(self, folder_ids: tuple[int, ...], display: Display) -> None: ...
    def open_detail(self, widget: QWidget) -> None: ...
    def open_game(self, route: GameRoute) -> None: ...
    def open_achievement(self, route: AchievementRoute) -> None: ...
    def back(self) -> None: ...
    def request_explorer(self, text: str = "") -> None: ...
    def notify_changes(self, areas: frozenset[str]) -> None: ...
    def submit(self, work: Callable[[Cancellation], T], success: Callable[[T], None],
               failure: Callable[[TrackerError], None], *,
               display: Display | None = None) -> Cancellation: ...
    def coordinate(self, name: str, work: Callable[[JobContext], T],
                   success: Callable[[T], None], failure: Callable[[TrackerError], None],
                   *, display: Display) -> JobHandle[T]: ...


class Page(QWidget):
    """Base widget with optional shell lifecycle hooks."""

    def set_display(self, display: Display) -> None:
        pass

    def refresh(self) -> None:
        pass

    def set_visible(self, visible: bool) -> None:
        pass

    def reset_root(self) -> None:
        pass

    def job_changed(self, snapshot: JobSnapshot) -> None:
        pass

    def data_changed(self, areas: frozenset[str]) -> None:
        pass
