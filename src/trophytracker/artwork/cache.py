"""Artwork cache storage, atomic publication and LRU eviction."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

from ..paths import AppPaths
from .imaging import ImageError, validate_image

_log = logging.getLogger(__name__)

# Downloaded artwork and indexes, excluding user-chosen local covers.
_DISK_CACHE_LIMIT = 512 * 1024 * 1024
_CACHE_DIRECTORIES = (
    "images", "badge_images", "activity_icons", "user_pics", "rom_covers",
    "thumbnail_catalog", "thumbnail_covers",
)


def _safe_name(name: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
        raise ValueError("Invalid cache filename.")
    return name


def write_temp_file(target: Path, data: bytes) -> Path:
    """Write complete data to a temporary file beside ``target``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp",
                                        dir=target.parent)
    temp = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
        return temp
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write(target: Path, data: bytes) -> None:
    """Publish a complete file atomically over ``target``."""
    temp = write_temp_file(target, data)
    try:
        os.replace(temp, target)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class DiskCache:
    """Persistent artwork files shared between workers and the UI."""

    def __init__(self, paths: AppPaths) -> None:
        self._paths = paths
        self._lock = threading.RLock()

    def path(self, cache_name: str, filename: str) -> Path:
        return self._paths.cache(cache_name) / _safe_name(filename)

    def read_bytes(self, path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except OSError:
            return None

    def read_valid_image(self, path: Path) -> bytes | None:
        data = self.read_bytes(path)
        if data is None:
            return None
        try:
            validate_image(data)
        except ImageError:
            return None
        return data

    def touch(self, path: Path) -> None:
        try:
            os.utime(path, None)
        except OSError:
            pass

    def store_bytes(self, cache_name: str, filename: str, data: bytes) -> Path | None:
        target = self.path(cache_name, filename)
        try:
            with self._lock:
                atomic_write(target, data)
                self._evict_locked(protect=target)
            return target
        except (OSError, ValueError):
            _log.warning("Could not write the artwork cache.")
            return None

    def store_json(self, cache_name: str, filename: str, value: Any) -> Path | None:
        try:
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            return None
        return self.store_bytes(cache_name, filename, data)

    def read_json(self, cache_name: str, filename: str) -> Any | None:
        path = self.path(cache_name, filename)
        data = self.read_bytes(path)
        if data is None:
            return None
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None

    def _evict_locked(self, *, protect: Path | None = None) -> None:
        limit = _DISK_CACHE_LIMIT
        entries: list[tuple[int, Path, int]] = []
        total = 0
        for name in _CACHE_DIRECTORIES:
            root = self._paths.cache(name)
            if not root.is_dir():
                continue
            try:
                for directory, _dirs, files in os.walk(root, followlinks=False):
                    for filename in files:
                        path = Path(directory) / filename
                        try:
                            stat = path.stat()
                        except OSError:
                            continue
                        if not path.is_file():
                            continue
                        entries.append((stat.st_mtime_ns, path, stat.st_size))
                        total += stat.st_size
            except OSError:
                continue
        if total <= limit:
            return
        entries.sort(key=lambda item: (item[0], str(item[1])))
        protected = os.path.abspath(protect) if protect is not None else None
        for _mtime, path, size in entries:
            if total <= limit:
                break
            if protected is not None and os.path.abspath(path) == protected:
                continue
            try:
                path.unlink()
            except OSError:
                continue
            total -= size
