"""Title suggestions for manual selection and artwork lookup."""

from collections.abc import Iterable
from difflib import SequenceMatcher
import re

from ..domain import Game


def _normalize(title: str) -> str:
    title = re.sub(r"~[^~]*~", " ", title).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in title).split())


def suggest_title(title: str, candidates: Iterable[Game], *,
                  cutoff: float = 0.60) -> Game | None:
    query = _normalize(title)
    if not query:
        return None
    contained: list[tuple[int, int, Game]] = []
    fuzzy: list[tuple[float, int, Game]] = []
    exact: list[Game] = []
    for game in candidates:
        name = _normalize(game.title)
        if not name:
            continue
        if name == query:
            exact.append(game)
        elif f" {name} " in f" {query} " or f" {query} " in f" {name} ":
            contained.append((len(name), game.id, game))
        else:
            score = SequenceMatcher(None, query, name, autojunk=False).ratio()
            if score >= cutoff:
                fuzzy.append((-score, game.id, game))
    if exact:
        return min(exact, key=lambda game: game.id)
    if contained:
        return min(contained, key=lambda item: item[:2])[2]
    if fuzzy:
        return min(fuzzy, key=lambda item: item[:2])[2]
    return None
