"""Local ROM artwork lookup, disc identifiers, Dolphin and GameTDB covers."""
from __future__ import annotations

from collections.abc import Callable
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any

from ..domain import RomCopy
from ..jobs import Cancellation
from ..roms import rom_title
from .cache import DiskCache
from .imaging import ImageError, decode_square
from .models import ArtworkImage
from .network import COVER_PAYLOAD_LIMIT, COVER_TIMEOUT, fetch_bytes

_log = logging.getLogger(__name__)

_WII_MAGIC = b"\x5d\x1c\x9e\xa3"
_GAMECUBE_MAGIC = b"\xc2\x33\x9f\x3d"
_RVZ_MAGIC = b"RVZ\x01"
_WIA_MAGIC = b"WIA\x01"

_GAMETDB_REGIONS = {
    "E": "US", "P": "EN", "J": "JA", "K": "KO", "W": "ZH",
    "D": "DE", "F": "FR", "I": "IT", "S": "ES", "H": "NL",
    "U": "AU",
}
_LOCAL_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
_LOCAL_IMAGE_VARIANTS = ("", "-image", "-thumb", "-cover")
_ALL_404_DELAY = 24 * 60 * 60
_TRANSIENT_DELAY = 60.0


def _valid_identifier(raw: bytes) -> str | None:
    if len(raw) != 6:
        return None
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    if all(("A" <= character <= "Z") or ("0" <= character <= "9") for character in text):
        return text
    return None


def read_disc_id(path: Path, console_id: int) -> str | None:
    """Read a validated Wii/GameCube disc ID from a supported image header."""
    if console_id not in (16, 19):
        return None
    suffix = path.suffix.lower()
    if suffix in {".rvz", ".wia"}:
        try:
            with path.open("rb") as handle:
                header = handle.read(0x60)
        except OSError:
            return None
        if len(header) < 0x5E:
            return None
        expected_magic = _RVZ_MAGIC if suffix == ".rvz" else _WIA_MAGIC
        if header[:4] != expected_magic:
            return None
        disc_type = int.from_bytes(header[0x48:0x4C], "big")
        expected_type = 1 if console_id == 16 else 2
        if disc_type != expected_type:
            return None
        return _valid_identifier(header[0x58:0x5E])
    if suffix in {".iso", ".gcm"}:
        try:
            with path.open("rb") as handle:
                header = handle.read(0x20)
        except OSError:
            return None
        if len(header) < 0x20:
            return None
        if console_id == 19:
            if header[0x18:0x1C] != _WII_MAGIC:
                return None
        elif header[0x1C:0x20] != _GAMECUBE_MAGIC:
            return None
        return _valid_identifier(header[:6])
    return None


def gametdb_regions(disc_id: str) -> tuple[str, ...]:
    """Return the ordered GameTDB region attempts for ``disc_id``."""
    first = _GAMETDB_REGIONS.get(disc_id[3].upper(), "EN") if len(disc_id) >= 4 else "EN"
    regions = [first]
    for region in ("EN", "US"):
        if region not in regions:
            regions.append(region)
    return tuple(regions)


def dolphin_cover_paths(disc_id: str) -> tuple[Path, ...]:
    """Return Dolphin cache cover candidates for ``disc_id``."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    cache_root = Path(xdg) if xdg else Path.home() / ".cache"
    home = Path.home()
    candidates = (
        cache_root / "dolphin-emu" / "GameCovers" / f"{disc_id}.png",
        home / ".var" / "app" / "org.DolphinEmu.dolphin-emu" / "cache" /
        "dolphin-emu" / "GameCovers" / f"{disc_id}.png",
    )
    result: list[Path] = []
    for candidate in candidates:
        if candidate not in result:
            result.append(candidate)
    return tuple(result)


class LocalArtwork:
    """Unmatched-ROM sources excluding Libretro, title suggestion and placeholders."""

    def __init__(self, paths: Any, cache: DiskCache,
                 session_for_thread: Callable[[], Any]) -> None:
        self._paths = paths
        self._cache = cache
        self._session = session_for_thread
        self._lock = threading.Lock()
        self._gametdb_until: dict[str, float] = {}

    def _image_from_path(self, path: Path, size: int) -> ArtworkImage | None:
        try:
            data = path.read_bytes()
        except OSError:
            return None
        try:
            return decode_square(data, size)
        except ImageError:
            return None

    def chosen_cover(self, rom: RomCopy, size: int) -> ArtworkImage | None:
        return self._image_from_path(self._paths.local_cover(rom.id), size)

    def adjacent_cover(self, rom: RomCopy, size: int,
                       token: Cancellation) -> ArtworkImage | None:
        path = rom.path
        stems: list[str] = []
        for stem in (path.stem, rom_title(path)):
            if stem and stem not in stems:
                stems.append(stem)
        base = path.parent
        directories = (base, base / "covers", base / "images", base / "media" / "images")
        for stem in stems:
            for directory in directories:
                for variant in _LOCAL_IMAGE_VARIANTS:
                    for extension in _LOCAL_IMAGE_EXTENSIONS:
                        token.check()
                        candidate = directory / f"{stem}{variant}{extension}"
                        if not candidate.is_file():
                            continue
                        image = self._image_from_path(candidate, size)
                        if image is not None:
                            return image
        return None

    def dolphin_cover(self, disc_id: str, size: int) -> ArtworkImage | None:
        for path in dolphin_cover_paths(disc_id):
            if path.is_file():
                image = self._image_from_path(path, size)
                if image is not None:
                    return image
        return None

    def _state_delay(self, disc_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._gametdb_until.get(disc_id)
            if until is not None and now < until:
                return True
            if until is not None:
                self._gametdb_until.pop(disc_id, None)
        return False

    def _set_delay(self, disc_id: str, delay: float) -> None:
        with self._lock:
            self._gametdb_until[disc_id] = time.monotonic() + delay

    def _clear_delay(self, disc_id: str) -> None:
        with self._lock:
            self._gametdb_until.pop(disc_id, None)

    def gametdb_cover(self, disc_id: str, size: int,
                      token: Cancellation) -> ArtworkImage | None:
        cache_filename = f"{disc_id}.png"
        cached_path = self._cache.path("rom_covers", cache_filename)
        cached = self._cache.read_valid_image(cached_path)
        if cached is not None:
            try:
                image = decode_square(cached, size)
            except ImageError:
                image = None
            if image is not None:
                self._cache.touch(cached_path)
                return image
        if self._state_delay(disc_id):
            return None
        session = self._session()
        saw_transient = False
        all_not_found = True
        for region in gametdb_regions(disc_id):
            token.check()
            url = f"https://art.gametdb.com/wii/cover/{region}/{disc_id}.png"
            result = fetch_bytes(session, url, token, timeout=COVER_TIMEOUT,
                                 max_bytes=COVER_PAYLOAD_LIMIT)
            if result.status == 404:
                continue
            if result.status != 200 or result.data is None:
                saw_transient = True
                all_not_found = False
                break
            all_not_found = False
            try:
                image = decode_square(result.data, size)
            except ImageError:
                saw_transient = True
                break
            self._cache.store_bytes("rom_covers", cache_filename, result.data)
            self._clear_delay(disc_id)
            return image
        if all_not_found:
            self._set_delay(disc_id, _ALL_404_DELAY)
        elif saw_transient:
            self._set_delay(disc_id, _TRANSIENT_DELAY)
        return None

    def disc_cover(self, rom: RomCopy, size: int,
                   token: Cancellation) -> ArtworkImage | None:
        if rom.console_id not in (16, 19):
            return None
        disc_id = read_disc_id(rom.path, rom.console_id)
        if disc_id is None:
            return None
        image = self.dolphin_cover(disc_id, size)
        if image is not None:
            return image
        return self.gametdb_cover(disc_id, size, token)
