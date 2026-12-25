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
        return self.root / "database" / "trophytracker.db"

    @property
    def backups(self) -> Path:
        return self.database.parent / "backups"

    @property
    def exports(self) -> Path:
        return self.database.parent / "exports"

    @property
    def log(self) -> Path:
        return self.root / "logs" / "trophytracker.log"

    @property
    def crash_log(self) -> Path:
        return self.log.with_name("crash.log")

    def cache(self, name: str) -> Path:
        if name not in CACHE_NAMES:
            raise ValueError("Unknown cache name.")
        return self.root / "cache" / name

    def local_cover(self, rom_id: int) -> Path:
        return self.cache("local_covers") / f"{rom_id}.png"


def checkout_root() -> Path:
    """Return the root of the source checkout containing this package."""
    return Path(__file__).resolve().parents[2]


def resolve_paths(*, packaged: bool | None = None, source_root: Path | None = None,
                  environ: Mapping[str, str] | None = None,
                  home: Path | None = None) -> AppPaths:
    if packaged is None:
        packaged = bool(getattr(sys, "frozen", False))
    if not packaged:
        project = source_root if source_root is not None else checkout_root()
        return AppPaths(project / ".local-data")
    env = os.environ if environ is None else environ
    if sys.platform == "win32":
        local = env.get("LOCALAPPDATA")
        if local:
            return AppPaths(Path(local) / "TrophyTracker")
        fallback = Path("AppData") / "Local"
    else:
        xdg = Path(env.get("XDG_DATA_HOME") or "")
        if xdg.is_absolute():
            return AppPaths(xdg / "TrophyTracker")
        fallback = Path(".local") / "share"
    user_home = home if home is not None else Path.home()
    return AppPaths(user_home / fallback / "TrophyTracker")
