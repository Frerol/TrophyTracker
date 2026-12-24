"""Artwork service orchestration, local cover publication and decoded LRU cache."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
import hashlib
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any
from uuid import uuid4

import requests

from ..domain import CatalogFilter, Game
from ..errors import StorageError, ValidationError
from ..foundation import Foundation
from ..jobs import Cancellation
from ..roms import rom_title
from .cache import DiskCache, write_temp_file
from .coalesce import Coalescer
from .imaging import (MAX_IMAGE_PIXELS, ImageError, decode_square, encode_png,
                      validate_image)
from .libretro import LibretroArt
from .local import LocalArtwork
from .models import ArtRequest, ArtworkImage
from .network import (RA_PAYLOAD_LIMIT, RA_TIMEOUT, fetch_bytes,
                      retroachievements_url)

_log = logging.getLogger(__name__)

_DECODED_CACHE_LIMIT = 4 * 1024 * 1024
_FAILURE_RETRY_DELAY = 30.0


class _DecodedCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[ArtRequest, ArtworkImage] = OrderedDict()
        self._bytes = 0

    def get(self, request: ArtRequest) -> ArtworkImage | None:
        with self._lock:
            image = self._entries.get(request)
            if image is not None:
                self._entries.move_to_end(request)
            return image

    def put(self, request: ArtRequest, image: ArtworkImage) -> None:
        size = len(image.rgba)
        limit = _DECODED_CACHE_LIMIT
        with self._lock:
            old = self._entries.pop(request, None)
            if old is not None:
                self._bytes -= len(old.rgba)
            if size > limit:
                return
            self._entries[request] = image
            self._bytes += size
            while self._bytes > limit:
                _key, evicted = self._entries.popitem(last=False)
                self._bytes -= len(evicted.rgba)

    def remove_where(self, predicate: Callable[[ArtRequest], bool]) -> None:
        with self._lock:
            for key in [key for key in self._entries if predicate(key)]:
                removed = self._entries.pop(key)
                self._bytes -= len(removed.rgba)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0


def _safe_username(username: str) -> str | None:
    if (not username or username in {".", ".."} or "/" in username or
            "\\" in username or "\0" in username):
        return None
    return f"{username}.png"


class Artwork:
    """Loads, caches and selects artwork for catalog, library and activity UI."""

    def __init__(self, foundation: Foundation,
                 suggest: Callable[..., Game | None],
                 session_factory: Callable[[], requests.Session] = requests.Session) -> None:
        self._foundation = foundation
        self._suggest = suggest
        self._session_factory = session_factory
        self._sessions = threading.local()
        self._cache = DiskCache(foundation.paths)
        self._local = LocalArtwork(foundation.paths, self._cache, self._session)
        self._libretro = LibretroArt(self._cache, self._session)
        self._decoded = _DecodedCache()
        self._coalescer = Coalescer()
        self._lock = threading.Lock()
        self._failures: dict[ArtRequest, float] = {}
        self._console_lock = threading.Lock()
        self._console_names: dict[int, str] = {}

    def _session(self) -> Any:
        session = getattr(self._sessions, "value", None)
        if session is None:
            session = self._session_factory()
            self._sessions.value = session
        return session

    def load(self, request: ArtRequest, token: Cancellation) -> ArtworkImage | None:
        token.check()
        if request.kind not in {"game", "rom", "award", "avatar", "activity"}:
            raise ValidationError("Unknown artwork kind.")
        if (not isinstance(request.size, int) or isinstance(request.size, bool) or
                request.size <= 0 or request.size * request.size > MAX_IMAGE_PIXELS):
            raise ValidationError("Choose a valid artwork size.")
        cached = self._decoded.get(request)
        if cached is not None:
            return cached
        now = time.monotonic()
        with self._lock:
            until = self._failures.get(request)
            if until is not None:
                if now < until:
                    return None
                self._failures.pop(request, None)
        image = self._coalescer.run(
            request, token, lambda: self._load_uncached(request, token))
        if image is not None:
            self._decoded.put(request, image)
            with self._lock:
                self._failures.pop(request, None)
        else:
            with self._lock:
                self._failures[request] = time.monotonic() + _FAILURE_RETRY_DELAY
        return image

    def choose_cover(self, account_id: int, rom_id: int, source: Path,
                     token: Cancellation) -> None:
        token.check()
        copy = self._foundation.roms.copy(account_id, rom_id)
        if copy.game_id is not None:
            raise ValidationError("Covers can only be chosen for unmatched ROMs.")
        token.check()
        try:
            png_data = encode_png(Path(source))
        except ImageError as error:
            raise ValidationError(str(error)) from None
        token.check()
        target = self._foundation.paths.local_cover(rom_id)
        try:
            temporary = write_temp_file(target, png_data)
        except OSError:
            raise StorageError("Could not save the cover.") from None
        backup: Path | None = None
        replaced = False
        try:
            with self._foundation.database.transaction(write=True):
                token.check()
                current = self._foundation.roms.copy(account_id, rom_id)
                if current.game_id is not None:
                    raise ValidationError("Covers can only be chosen for unmatched ROMs.")
                if target.exists():
                    backup = target.with_name(f".{target.name}.{uuid4().hex}.bak")
                    os.replace(target, backup)
                os.replace(temporary, target)
                temporary = None
                replaced = True
                token.check()
        except BaseException:
            if replaced:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            if backup is not None and backup.exists():
                try:
                    os.replace(backup, target)
                except OSError:
                    _log.warning("Could not restore the previous cover.")
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        if backup is not None:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                _log.warning("Could not remove the temporary cover backup.")
        self.invalidate([rom_id])

    def invalidate(self, rom_ids: Iterable[int]) -> None:
        ids = {int(rom_id) for rom_id in rom_ids}

        def affected(request: ArtRequest) -> bool:
            return request.rom is not None and request.rom.id in ids

        self._decoded.remove_where(affected)
        with self._lock:
            for key in [key for key in self._failures if affected(key)]:
                self._failures.pop(key, None)

    def clear_decoded(self) -> None:
        self._decoded.clear()

    def _console_name(self, console_id: int, fallback: str | None) -> str | None:
        with self._console_lock:
            cached = self._console_names.get(console_id)
        if cached is not None:
            return cached
        try:
            consoles = self._foundation.catalog.consoles()
        except Exception:
            return fallback
        found: dict[int, str] = {}
        name = None
        for console in consoles:
            found[console.id] = console.name
            if console.id == console_id:
                name = console.name
        if found:
            with self._console_lock:
                for key, value in found.items():
                    self._console_names.setdefault(key, value)
        return name if name is not None else fallback

    def _load_uncached(self, request: ArtRequest,
                       token: Cancellation) -> ArtworkImage | None:
        if request.kind == "game":
            return self._matched(request, token)
        if request.kind == "rom":
            return self._rom(request, token)
        if request.kind == "award":
            return self._ra_fragment(request.fragment, request.size, "badge_images", token)
        if request.kind == "avatar":
            return self._avatar(request, token)
        if request.kind == "activity":
            fragment = request.fragment
            if fragment is None and request.game is not None:
                fragment = request.game.icon
            return self._ra_fragment(fragment, request.size, "activity_icons", token)
        return None

    def _matched(self, request: ArtRequest,
                 token: Cancellation) -> ArtworkImage | None:
        game = request.game
        if game is None and request.rom is not None and request.rom.game_id is not None:
            game = self._foundation.catalog.game(request.rom.game_id)
        if game is not None:
            return self._matched_entry(game, request, token)
        if request.fragment:
            image = self._ra_fragment(request.fragment, request.size, "images", token)
            if image is not None:
                return image
        if request.title:
            return self._libretro.cover(request.title, None, request.console_name,
                                         request.size, token)
        return None

    def _rom(self, request: ArtRequest,
             token: Cancellation) -> ArtworkImage | None:
        rom = request.rom
        if rom is None:
            if request.game is not None:
                return self._matched(request, token)
            return None
        game = request.game
        if game is None and rom.game_id is not None:
            game = self._foundation.catalog.game(rom.game_id)
        if game is not None:
            return self._matched_entry(game, request, token)
        image = self._local.chosen_cover(rom, request.size)
        if image is not None:
            return image
        image = self._local.adjacent_cover(rom, request.size, token)
        if image is not None:
            return image
        image = self._local.disc_cover(rom, request.size, token)
        if image is not None:
            return image
        derived = rom_title(rom.path)
        console_name = self._console_name(rom.console_id, request.console_name)
        image = self._libretro.cover(derived, rom.console_id, console_name,
                                      request.size, token)
        if image is not None:
            return image
        suggested = self._suggest_game(derived, rom.console_id)
        if suggested is not None:
            image = self._matched_game(suggested, request, token, request.console_name)
            if image is not None:
                return image
        return None

    def _matched_entry(self, game: Game, request: ArtRequest,
                       token: Cancellation) -> ArtworkImage | None:
        image = self._matched_game(game, request, token, request.console_name)
        if image is None and request.rom is not None:
            return self._local.adjacent_cover(request.rom, request.size, token)
        return image

    def _matched_game(self, game: Game, request: ArtRequest, token: Cancellation,
                      console_name_fallback: str | None = None) -> ArtworkImage | None:
        fragment = request.fragment if request.kind == "game" and request.game == game else None
        image = self._ra_fragment(fragment, request.size, "images", token)
        fallback = game.icon or (request.fragment if request.game == game else None)
        if image is None and fallback != fragment:
            image = self._ra_fragment(fallback, request.size, "images", token)
        if image is not None:
            return image
        console_name = self._console_name(game.console_id, console_name_fallback)
        return self._libretro.cover(game.title, game.console_id, console_name,
                                     request.size, token)

    def _ra_fragment(self, fragment: str | None, size: int, cache_name: str,
                     token: Cancellation) -> ArtworkImage | None:
        url = retroachievements_url(fragment)
        if url is None:
            return None
        filename = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ".img"
        cache_path = self._cache.path(cache_name, filename)
        cached = self._cache.read_valid_image(cache_path)
        if cached is not None:
            try:
                image = decode_square(cached, size)
            except ImageError:
                image = None
            if image is not None:
                self._cache.touch(cache_path)
                return image

        def compute() -> bytes | None:
            again = self._cache.read_valid_image(cache_path)
            if again is not None:
                return again
            result = fetch_bytes(self._session(), url, token, timeout=RA_TIMEOUT,
                                 max_bytes=RA_PAYLOAD_LIMIT)
            if result.status != 200 or result.data is None:
                return None
            try:
                validate_image(result.data)
            except ImageError:
                return None
            self._cache.store_bytes(cache_name, filename, result.data)
            return result.data

        data = self._coalescer.run(("ra", cache_name, filename), token, compute)
        if data is None:
            return None
        try:
            image = decode_square(data, size)
        except ImageError:
            return None
        if cache_path.exists():
            self._cache.touch(cache_path)
        return image

    def _avatar(self, request: ArtRequest,
                token: Cancellation) -> ArtworkImage | None:
        if not request.username or request.fragment is None:
            return None
        filename = _safe_username(request.username)
        if filename is None:
            return None
        url = retroachievements_url(request.fragment)
        if url is None:
            return None
        cache_path = self._cache.path("user_pics", filename)
        cached = self._cache.read_valid_image(cache_path)
        if cached is not None:
            try:
                image = decode_square(cached, request.size)
            except ImageError:
                image = None
            if image is not None:
                self._cache.touch(cache_path)
                return image

        def compute() -> bytes | None:
            again = self._cache.read_valid_image(cache_path)
            if again is not None:
                return again
            result = fetch_bytes(self._session(), url, token, timeout=RA_TIMEOUT,
                                 max_bytes=RA_PAYLOAD_LIMIT)
            if result.status != 200 or result.data is None:
                return None
            try:
                png = encode_png(result.data)
            except ImageError:
                return None
            self._cache.store_bytes("user_pics", filename, png)
            return png

        data = self._coalescer.run(("avatar", filename), token, compute)
        if data is None:
            return None
        try:
            image = decode_square(data, request.size)
        except ImageError:
            return None
        if cache_path.exists():
            self._cache.touch(cache_path)
        return image

    def _suggest_game(self, title: str, console_id: int) -> Game | None:
        try:
            rows = self._foundation.catalog.search(None, CatalogFilter(console_id=console_id))
        except Exception:
            return None
        candidates = tuple(row.game for row in rows)
        try:
            suggested = self._suggest(title, candidates, cutoff=0.45)
        except Exception:
            return None
        if suggested is not None and getattr(suggested, "console_id", console_id) == console_id:
            return suggested
        return None
