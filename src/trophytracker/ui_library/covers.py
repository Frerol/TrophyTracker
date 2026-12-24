"""Decoded 128 px library cover cache with an LRU pixel budget."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
import time

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage

from ..artwork import ArtworkImage
from ..domain import LibraryEntry

COVER_SIZE = 128
CACHE_LIMIT_BYTES = 4 * 1024 * 1024
COVER_BYTES = COVER_SIZE * COVER_SIZE * 4
MAX_CACHED_COVERS = CACHE_LIMIT_BYTES // COVER_BYTES
MAX_PENDING_COVERS = 32
FAILURE_RETRY_SECONDS = 30.0

CoverKey = tuple[object, ...]


def cover_key(entry: LibraryEntry) -> CoverKey:
    """Build a stable cache key that changes when matching or copy details change."""
    game = entry.game
    return (
        entry.title,
        entry.console_id,
        game.id if game is not None else None,
        game.icon if game is not None else None,
        game.title if game is not None else None,
        tuple((copy.id, copy.game_id, copy.manual, copy.digest, str(copy.path))
              for copy in entry.copies),
    )


def _rom_ids(entry: LibraryEntry) -> frozenset[int]:
    return frozenset(copy.id for copy in entry.copies)


def _square_image(image: QImage, size: int = COVER_SIZE) -> QImage | None:
    if image.isNull():
        return None
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    if converted.width() <= 0 or converted.height() <= 0:
        return None
    scaled = converted.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                              Qt.TransformationMode.SmoothTransformation)
    if scaled.width() != size or scaled.height() != size:
        left = max(0, (scaled.width() - size) // 2)
        top = max(0, (scaled.height() - size) // 2)
        scaled = scaled.copy(QRect(left, top, size, size))
    return scaled.copy()


def image_from_artwork(image: ArtworkImage, size: int = COVER_SIZE) -> QImage | None:
    """Convert immutable RGBA bytes from the artwork service to a UI-thread QImage."""
    if (image.width <= 0 or image.height <= 0 or
            len(image.rgba) != image.width * image.height * 4):
        return None
    result = QImage(image.rgba, image.width, image.height, image.width * 4,
                    QImage.Format.Format_RGBA8888).copy()
    return _square_image(result, size)


class CoverCache:
    """Bounded LRU cache of decoded square cover bitmaps."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._images: OrderedDict[CoverKey, QImage] = OrderedDict()
        self._rom_ids: dict[CoverKey, frozenset[int]] = {}
        self._failures: dict[CoverKey, float] = {}
        self._pending: set[CoverKey] = set()
        self._bytes = 0

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @clock.setter
    def clock(self, value: Callable[[], float]) -> None:
        self._clock = value

    @property
    def count(self) -> int:
        return len(self._images)

    @property
    def bytes_used(self) -> int:
        return self._bytes

    @property
    def limit(self) -> int:
        return CACHE_LIMIT_BYTES

    def get(self, entry: LibraryEntry) -> QImage | None:
        key = cover_key(entry)
        image = self._images.get(key)
        if image is not None:
            self._images.move_to_end(key)
        return image

    def put(self, entry: LibraryEntry, image: QImage) -> bool:
        square = _square_image(image)
        if square is None:
            return False
        key = cover_key(entry)
        self._remove_key(key)
        self._images[key] = square
        self._rom_ids[key] = _rom_ids(entry)
        self._bytes += COVER_BYTES
        self._failures.pop(key, None)
        self._pending.discard(key)
        while self._bytes > CACHE_LIMIT_BYTES and self._images:
            old_key, _ = self._images.popitem(last=False)
            self._rom_ids.pop(old_key, None)
            self._bytes -= COVER_BYTES
        return True

    def _remove_key(self, key: CoverKey) -> None:
        if self._images.pop(key, None) is not None:
            self._bytes -= COVER_BYTES
        self._rom_ids.pop(key, None)
        self._failures.pop(key, None)
        self._pending.discard(key)

    def is_pending(self, entry: LibraryEntry) -> bool:
        return cover_key(entry) in self._pending

    def mark_pending(self, entry: LibraryEntry) -> bool:
        key = cover_key(entry)
        if len(self._pending) >= MAX_PENDING_COVERS or key in self._pending or key in self._images:
            return False
        if self._failure_active(key):
            return False
        self._pending.add(key)
        return True

    def finish_pending(self, entry: LibraryEntry) -> None:
        self._pending.discard(cover_key(entry))

    def is_failed(self, entry: LibraryEntry) -> bool:
        return self._failure_active(cover_key(entry))

    def _failure_active(self, key: CoverKey) -> bool:
        until = self._failures.get(key)
        if until is None:
            return False
        if self._clock() < until:
            return True
        self._failures.pop(key, None)
        return False

    def mark_failed(self, entry: LibraryEntry) -> None:
        key = cover_key(entry)
        self._pending.discard(key)
        self._failures[key] = self._clock() + FAILURE_RETRY_SECONDS

    def needs_load(self, entry: LibraryEntry) -> bool:
        key = cover_key(entry)
        if key in self._images or key in self._pending:
            return False
        return not self._failure_active(key)

    def invalidate_rom_ids(self, rom_ids: Iterable[int]) -> None:
        wanted = {int(rom_id) for rom_id in rom_ids}
        if not wanted:
            return
        for key, ids in list(self._rom_ids.items()):
            if ids & wanted:
                self._remove_key(key)
        for key in list(self._failures):
            key_ids = _rom_ids_from_key(key)
            if key_ids & wanted:
                self._failures.pop(key, None)
        for key in list(self._pending):
            if _rom_ids_from_key(key) & wanted:
                self._pending.discard(key)

    def clear(self) -> None:
        self._images.clear()
        self._rom_ids.clear()
        self._failures.clear()
        self._pending.clear()
        self._bytes = 0


def _rom_ids_from_key(key: CoverKey) -> frozenset[int]:
    if len(key) < 6:
        return frozenset()
    copies = key[5]
    if not isinstance(copies, tuple):
        return frozenset()
    result = set()
    for item in copies:
        if isinstance(item, tuple) and item and isinstance(item[0], int):
            result.add(item[0])
    return frozenset(result)
