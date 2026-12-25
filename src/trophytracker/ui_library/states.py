"""What a Library card can offer: play, or the next step for a problem."""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from enum import StrEnum
import os
from pathlib import Path
import unicodedata

from ..domain import LibraryEntry, LibraryStatus, RomFolder


class LibraryFilter(StrEnum):
    ALL = "all"
    IN_PROGRESS = "in_progress"
    MASTERED = "mastered"
    NO_ACHIEVEMENTS = "no_achievements"
    PROBLEMS = "problems"

    @property
    def stored_status(self) -> LibraryStatus:
        """The part of this filter that the ROM repository can answer."""
        return {LibraryFilter.IN_PROGRESS: LibraryStatus.IN_PROGRESS,
                LibraryFilter.MASTERED: LibraryStatus.MASTERED}.get(self, LibraryStatus.ALL)


class CardState(StrEnum):
    READY = "ready"
    NO_ACHIEVEMENTS = "no_achievements"
    UNRECOGNIZED = "unrecognized"
    FOLDER_UNAVAILABLE = "folder_unavailable"

    @property
    def problem(self) -> bool:
        return self in {CardState.UNRECOGNIZED, CardState.FOLDER_UNAVAILABLE}


EntryKey = tuple[str, int]


def entry_key(entry: LibraryEntry) -> EntryKey:
    if entry.game is not None:
        return "game", entry.game.id
    return "rom", entry.copies[0].id if entry.copies else 0


def title_key(title: str) -> str:
    """Compare titles without accents, punctuation, spacing or case."""
    plain = unicodedata.normalize("NFKD", title.casefold())
    return "".join(character for character in plain if character.isalnum())


def title_keys(titles: Iterable[str]) -> frozenset[str]:
    """Index catalog titles, including each name of a combined title."""
    names = (part for title in titles for part in (title, *title.split("|")))
    return frozenset(key for name in names if (key := title_key(name)))


def _available(folder: Path) -> bool:
    # A disconnected drive often leaves an empty mount folder behind.
    try:
        with os.scandir(folder) as items:
            return next(items, None) is not None
    except OSError:
        return False


def unavailable_copies(entries: Iterable[LibraryEntry],
                       folders: Iterable[RomFolder]) -> dict[int, Path]:
    """Map each copy in an unreachable folder to that folder."""
    roots = sorted({folder.path for folder in folders}, key=lambda path: -len(str(path)))
    prefixes = [(os.path.join(os.path.normcase(str(root)), ""), root) for root in roots]
    checked: dict[Path, bool] = {}
    result: dict[int, Path] = {}
    for entry in entries:
        for copy in entry.copies:
            key = os.path.normcase(str(copy.path))
            folder = next((root for prefix, root in prefixes if key.startswith(prefix)), copy.path.parent)
            if folder not in checked:
                checked[folder] = _available(folder)
            if not checked[folder]:
                result[copy.id] = folder
    return result


def card_state(entry: LibraryEntry, unavailable: Collection[int], missing_hash_consoles: Collection[int],
               titles: Mapping[int, frozenset[str]]) -> CardState:
    if entry.copies and all(copy.id in unavailable for copy in entry.copies):
        return CardState.FOLDER_UNAVAILABLE
    if entry.game is not None:
        return CardState.READY
    hashed = any(copy.digest for copy in entry.copies)
    if (not hashed or entry.console_id in missing_hash_consoles
            or title_key(entry.title) in titles.get(entry.console_id, frozenset())):
        return CardState.UNRECOGNIZED
    return CardState.NO_ACHIEVEMENTS


def in_filter(state: CardState, chosen: LibraryFilter) -> bool:
    if chosen is LibraryFilter.PROBLEMS:
        return state.problem
    if chosen is LibraryFilter.NO_ACHIEVEMENTS:
        return state is CardState.NO_ACHIEVEMENTS
    return True
