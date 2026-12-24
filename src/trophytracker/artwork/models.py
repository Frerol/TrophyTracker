"""Immutable records exchanged with the artwork service."""
from dataclasses import dataclass
from typing import Literal

from ..domain import Game, RomCopy

ArtKind = Literal["game", "rom", "award", "avatar", "activity"]


@dataclass(frozen=True, slots=True)
class ArtRequest:
    kind: ArtKind
    size: int
    game: Game | None = None
    rom: RomCopy | None = None
    console_name: str | None = None
    title: str | None = None
    fragment: str | None = None
    username: str | None = None


@dataclass(frozen=True, slots=True)
class ArtworkImage:
    width: int
    height: int
    rgba: bytes
