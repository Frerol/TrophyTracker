"""Filesystem locations without startup side effects."""
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


CACHE_NAMES = frozenset({
    "images", "badge_images", "activity_icons", "user_pics", "rom_covers",
    "thumbnail_catalog", "thumbnail_covers", "local_covers", "trophytracker-disc-hash",
})


@dataclass(frozen=True, slots=True)
class AppPaths:
    root: Path

    @property
    def database(self) -> Path:
        return self.root / "database" / "retrocheevos.db"

    @property
    def backups(self) -> Path:
        return self.database.parent / "backups"

    @property
    def exports(self) -> Path:
        return self.database.parent / "exports"

    @property
    def log(self) -> Path:
        return self.root / "logs" / "retrocheevos.log"

    @property
    def crash_log(self) -> Path:
        return self.log.with_name("crash.log")

    def cache(self, name: str) -> Path:
        if name not in CACHE_NAMES:
            raise ValueError("Unknown cache name.")
        return self.root / "cache" / name

    def local_cover(self, rom_id: int) -> Path:
        return self.cache("local_covers") / f"{rom_id}.png"


def resolve_paths(*, packaged: bool | None = None, source_root: Path | None = None,
                  environ: Mapping[str, str] | None = None,
                  home: Path | None = None) -> AppPaths:
    if packaged is None:
        packaged = bool(getattr(sys, "frozen", False))
    if not packaged:
        return AppPaths(source_root if source_root is not None
                        else Path(__file__).resolve().parents[2])
    env = os.environ if environ is None else environ
    base = env.get("LOCALAPPDATA") or env.get("XDG_DATA_HOME")
    if base:
        return AppPaths(Path(base) / "Retrocheevos")
    return AppPaths((home if home is not None else Path.home()) / ".retrocheevos")
