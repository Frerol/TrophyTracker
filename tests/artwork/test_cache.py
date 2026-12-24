from __future__ import annotations

import os
from unittest import mock

from trophytracker.artwork import ArtRequest, ArtworkImage
from trophytracker.artwork.cache import DiskCache
from trophytracker.artwork.service import (_DECODED_CACHE_LIMIT, _DecodedCache)

from tests.support import FoundationTest


class CacheTests(FoundationTest):
    def test_artwork_disk_cache_lru_limit_keeps_local_covers(self) -> None:
        """README artwork cache answer, DATA-23, DATA-37."""
        cache = DiskCache(self.paths)
        images = self.paths.cache("images")
        thumbnails = self.paths.cache("thumbnail_covers")
        local = self.paths.cache("local_covers")
        for directory in (images, thumbnails, local):
            directory.mkdir(parents=True, exist_ok=True)
        old = images / "old.img"
        newer = thumbnails / "newer.img"
        cover = local / "1.png"
        old.write_bytes(b"a" * 10)
        newer.write_bytes(b"b" * 10)
        cover.write_bytes(b"c" * 10)
        os.utime(old, (100, 100))
        os.utime(newer, (200, 200))
        os.utime(cover, (50, 50))
        with mock.patch("trophytracker.artwork.cache._DISK_CACHE_LIMIT", 20):
            cache.store_bytes("images", "new.img", b"d" * 10)
        self.assertFalse(old.exists())
        self.assertTrue(newer.exists())
        self.assertTrue(cover.exists())
        self.assertTrue((images / "new.img").exists())

        # Touching a cache entry marks it as recently used for eviction.
        other = images / "other.img"
        other.write_bytes(b"e" * 10)
        os.utime(other, (300, 300))
        os.utime(newer, (100, 100))
        cache.touch(other)
        with mock.patch("trophytracker.artwork.cache._DISK_CACHE_LIMIT", 20):
            cache.store_bytes("images", "latest.img", b"f" * 10)
        self.assertFalse(newer.exists())
        self.assertTrue(other.exists())
        self.assertTrue(cover.exists())

    def test_decoded_thumbnail_cache_is_bounded_and_clearable(self) -> None:
        """LIB-38."""
        self.assertEqual(_DECODED_CACHE_LIMIT, 4 * 1024 * 1024)
        self.assertEqual(_DECODED_CACHE_LIMIT, 64 * 128 * 128 * 4)
        cache = _DecodedCache()
        first = ArtRequest("award", 1, fragment="a")
        second = ArtRequest("award", 1, fragment="b")
        third = ArtRequest("award", 1, fragment="c")
        image = ArtworkImage(5, 5, b"x" * 100)
        with mock.patch("trophytracker.artwork.service._DECODED_CACHE_LIMIT", 250):
            cache.put(first, image)
            cache.put(second, image)
            self.assertIs(cache.get(first), image)
            cache.put(third, image)
            self.assertIsNone(cache.get(second))
            self.assertIs(cache.get(first), image)
            self.assertIs(cache.get(third), image)
            cache.remove_where(lambda request: request is first)
            self.assertIsNone(cache.get(first))
            cache.clear()
            self.assertIsNone(cache.get(third))
