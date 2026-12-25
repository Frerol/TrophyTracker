"""Bounded HTTP retrieval and RetroAchievements image URL handling."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ..jobs import Cancellation

RA_BASE = "https://i.retroachievements.org"
RA_TIMEOUT = 10.0
COVER_TIMEOUT = (3.0, 8.0)
INDEX_TIMEOUT = (3.0, 8.0)
COVER_PAYLOAD_LIMIT = 5 * 1024 * 1024
INDEX_PAYLOAD_LIMIT = 16 * 1024 * 1024
RA_PAYLOAD_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class FetchResult:
    data: bytes | None
    status: int | None


def _close(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def fetch_bytes(session: Any, url: str, token: Cancellation, *, timeout: Any,
                max_bytes: int | None,
                rate_limited: Callable[[str | None, str | None], None] | None = None) -> FetchResult:
    """Perform one bounded GET request without exposing transport details."""
    token.check()
    response = None
    try:
        try:
            response = session.get(url, timeout=timeout, stream=True)
        except TypeError:
            token.check()
            response = session.get(url, timeout=timeout)
        status = getattr(response, "status_code", None)
        if not isinstance(status, int):
            status = None
        if status == 429 and rate_limited is not None:
            headers = getattr(response, "headers", {})
            rate_limited(headers.get("Retry-After"), headers.get("Date"))
        if status != 200:
            token.check()
            return FetchResult(None, status)
        parts: list[bytes] = []
        total = 0
        iterator = getattr(response, "iter_content", None)
        if callable(iterator):
            try:
                chunks = iterator(chunk_size=65536)
            except TypeError:
                chunks = iterator(65536)
            if isinstance(chunks, (bytes, bytearray, memoryview)):
                chunks = (bytes(chunks),)
            for chunk in chunks:
                token.check()
                if not chunk:
                    continue
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    token.check()
                    return FetchResult(None, None)
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    token.check()
                    return FetchResult(None, None)
                parts.append(bytes(chunk))
        else:
            content = getattr(response, "content", b"")
            if isinstance(content, str):
                content = content.encode("utf-8")
            if not isinstance(content, (bytes, bytearray, memoryview)):
                token.check()
                return FetchResult(None, None)
            total = len(content)
            if max_bytes is not None and total > max_bytes:
                token.check()
                return FetchResult(None, None)
            parts.append(bytes(content))
        token.check()
        return FetchResult(b"".join(parts), 200)
    except Exception:
        token.check()
        return FetchResult(None, None)
    finally:
        if response is not None:
            _close(response)


def retroachievements_url(fragment: str | None) -> str | None:
    """Resolve a RetroAchievements image fragment to an HTTPS image URL."""
    if fragment is None:
        return None
    value = fragment.strip()
    if not value:
        return None
    if value.startswith(("http://", "https://")):
        parts = urlsplit(value)
        if parts.hostname != "i.retroachievements.org" or parts.username or parts.password:
            return None
        if parts.port not in (None, 80, 443):
            return None
        return urlunsplit(("https", "i.retroachievements.org", parts.path or "/",
                           parts.query, ""))
    return RA_BASE + "/" + value.lstrip("/")
