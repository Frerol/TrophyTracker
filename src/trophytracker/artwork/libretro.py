"""Libretro thumbnail indexes, platform and title matching, cover downloads."""
from __future__ import annotations

from collections.abc import Callable
from difflib import SequenceMatcher
import hashlib
import json
import re
from threading import Lock
import time
import unicodedata
from typing import Any
from urllib.parse import quote

from ..jobs import Cancellation
from .cache import DiskCache
from .imaging import ImageError, decode_square
from .models import ArtworkImage
from .network import (COVER_PAYLOAD_LIMIT, COVER_TIMEOUT, INDEX_PAYLOAD_LIMIT,
                      INDEX_TIMEOUT, fetch_bytes)

_INDEX_MAX_AGE = 7 * 24 * 60 * 60
_INDEX_RETRY_DELAY = 60.0
_REPOS_URL = "https://api.github.com/orgs/libretro-thumbnails/repos"
_REPOS_FILE = "repos.json"

_PLATFORM_ALIASES: dict[int, tuple[str, ...]] = {
    1: ("Sega - Mega Drive - Genesis",),
    8: ("NEC - PC Engine - TurboGrafx 16",),
    9: ("Sega - Mega-CD - Sega CD",),
    11: ("Sega - Master System - Mark III",),
    23: ("Magnavox - Odyssey2",),
    26: ("DOS",),
    27: ("MAME", "FBNeo - Arcade Games"),
    30: ("Commodore - 64",),
    37: ("Amstrad - CPC",),
    43: ("The 3DO Company - 3DO", "3DO"),
    47: ("NEC - PC-88",),
    48: ("NEC - PC-98",),
    52: ("Sharp - X68000",),
    57: ("Fairchild - Channel F",),
    60: ("Nintendo - Game and Watch",),
    66: ("Thomson - MOTO",),
    81: ("Nintendo - Family Computer Disk System",),
}

_ROMAN_SEQUELS = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5,
    "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
}
_ARTICLES = frozenset({"a", "an", "the"})
_BRACKETED = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}|【[^【】]*】|〈[^〈〉]*〉|《[^《》]*》")
_APOSTROPHES = re.compile(r"['\u2018\u2019`\u02bc]")


class _IndexFailure(Exception):
    pass


def _strip_latin_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    result: list[str] = []
    previous_base_latin = False
    for character in decomposed:
        category = unicodedata.category(character)
        if category.startswith("M"):
            if previous_base_latin:
                continue
            result.append(character)
            continue
        result.append(character)
        if character.isalpha():
            try:
                name = unicodedata.name(character)
            except ValueError:
                name = ""
            previous_base_latin = "LATIN" in name
        else:
            previous_base_latin = False
    return unicodedata.normalize("NFC", "".join(result))


def _is_latin_letter(character: str) -> bool:
    if not character.isalpha():
        return False
    try:
        return "LATIN" in unicodedata.name(character)
    except ValueError:
        return False


def normalize_title(title: str) -> str:
    """Normalize a Libretro title for comparison."""
    text = unicodedata.normalize("NFKC", title)
    previous = None
    while previous != text:
        previous = text
        text = _BRACKETED.sub(" ", text)
    text = _strip_latin_accents(text).casefold()
    text = _APOSTROPHES.sub("", text)
    filtered: list[str] = []
    for character in text:
        category = unicodedata.category(character)
        if category[0] in {"L", "N", "M"} or character.isspace():
            filtered.append(character)
        else:
            filtered.append(" ")
    text = "".join(filtered)
    separated: list[str] = []
    previous_character = ""
    for character in text:
        if previous_character:
            if ((_is_latin_letter(previous_character) and character.isdecimal()) or
                    (previous_character.isdecimal() and _is_latin_letter(character))):
                separated.append(" ")
        separated.append(character)
        previous_character = character
    tokens = [token for token in "".join(separated).split()
              if token not in _ARTICLES]
    return " ".join(tokens)


def sequel_numbers(normalized: str) -> frozenset[int]:
    """Return Arabic and standalone Roman sequel numbers I through X."""
    numbers: set[int] = set()
    for token in normalized.split():
        if token.isascii() and token.isdigit():
            numbers.add(int(token))
        elif token in _ROMAN_SEQUELS:
            numbers.add(_ROMAN_SEQUELS[token])
    return frozenset(numbers)


def _closest_filename(names: list[str], title: str) -> str:
    target = title.casefold()

    def score(name: str) -> tuple[float, str]:
        stem = name[:-4] if name.lower().endswith(".png") else name
        ratio = SequenceMatcher(None, target, stem.casefold()).ratio()
        return (-ratio, name.casefold())

    return min(names, key=score)


def select_title(names: tuple[str, ...] | list[str], title: str) -> str | None:
    """Select a Libretro Named_Boxarts filename for ``title``."""
    if not names or not title:
        return None
    available = set(names)
    exact = f"{title}.png"
    if exact in available:
        return exact
    target_norm = normalize_title(title)
    if not target_norm:
        return None
    groups: dict[str, list[str]] = {}
    for name in names:
        stem = name[:-4] if name.lower().endswith(".png") else name
        normalized = normalize_title(stem)
        if normalized:
            groups.setdefault(normalized, []).append(name)
    if target_norm in groups:
        return _closest_filename(groups[target_norm], title)
    target_sequels = sequel_numbers(target_norm)
    scored: list[tuple[float, str, str]] = []
    for normalized, group in groups.items():
        if sequel_numbers(normalized) != target_sequels:
            continue
        ratio = SequenceMatcher(None, target_norm, normalized).ratio()
        scored.append((ratio, normalized, _closest_filename(group, title)))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    eligible = [item for item in scored if item[0] >= 0.92]
    if not eligible:
        return None
    best = eligible[0]
    if len(eligible) > 1 and best[0] - eligible[1][0] < 0.03 - 1e-12:
        return None
    return best[2]


def normalize_platform(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    characters: list[str] = []
    for character in text:
        category = unicodedata.category(character)
        if category[0] in {"L", "N"}:
            characters.append(character)
        else:
            characters.append(" ")
    return " ".join("".join(characters).split())


def _system_portion(name: str) -> str:
    if " - " in name:
        return normalize_platform(name.split(" - ", 1)[1])
    return normalize_platform(name)


def select_repository(repositories: list[dict[str, str]], console_id: int | None,
                      console_name: str | None) -> dict[str, str] | None:
    """Select the Libretro thumbnail repository for a console."""
    targets: list[str] = []
    if console_id is not None:
        targets.extend(_PLATFORM_ALIASES.get(console_id, ()))
    if console_name:
        targets.append(console_name)
    comparisons: list[str] = []
    for target in targets:
        normalized = normalize_platform(target)
        if normalized and normalized not in comparisons:
            comparisons.append(normalized)
    if not comparisons:
        return None
    for candidate in comparisons:
        for repository in repositories:
            name = repository["name"]
            if normalize_platform(name) == candidate or _system_portion(name) == candidate:
                return repository
    return None


def _quote_path(value: str) -> str:
    return "/".join(quote(part, safe="") for part in value.split("/"))


def _tree_filename(repository: str, branch: str) -> str:
    digest = hashlib.sha256(f"{repository}\0{branch}".encode("utf-8")).hexdigest()[:32]
    return f"tree-{digest}.json"


class LibretroArt:
    """Cached Libretro repository/tree indexes and box-art downloads."""

    def __init__(self, cache: DiskCache,
                 session_for_thread: Callable[[], Any]) -> None:
        self._cache = cache
        self._session = session_for_thread
        self._lock = Lock()
        self._repo_fail_until = 0.0
        self._tree_fail_until: dict[tuple[str, str], float] = {}
        self._cover_fail_until: dict[str, float] = {}

    def _read_repositories_file(self) -> tuple[list[dict[str, str]] | None, float | None]:
        raw = self._cache.read_json("thumbnail_catalog", _REPOS_FILE)
        if not isinstance(raw, dict):
            return None, None
        fetched_at = raw.get("fetched_at")
        entries = raw.get("repositories")
        if not isinstance(fetched_at, (int, float)) or not isinstance(entries, list):
            return None, None
        repositories: list[dict[str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                return None, None
            name = entry.get("name")
            if not isinstance(name, str) or not name:
                return None, None
            branch = entry.get("default_branch")
            if not isinstance(branch, str) or not branch:
                branch = "master"
            repositories.append({"name": name, "default_branch": branch})
        path = self._cache.path("thumbnail_catalog", _REPOS_FILE)
        self._cache.touch(path)
        return repositories, float(fetched_at)

    def _fetch_repositories(self, session: Any, token: Cancellation) -> list[dict[str, str]]:
        repositories: list[dict[str, str]] = []
        seen: set[str] = set()
        for page in range(1, 11):
            token.check()
            url = f"{_REPOS_URL}?per_page=100&page={page}"
            result = fetch_bytes(session, url, token, timeout=INDEX_TIMEOUT,
                                 max_bytes=INDEX_PAYLOAD_LIMIT)
            if result.status != 200 or result.data is None:
                raise _IndexFailure()
            try:
                payload = json.loads(result.data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise _IndexFailure() from None
            if not isinstance(payload, list):
                raise _IndexFailure()
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name")
                if not isinstance(name, str) or not name or name in seen:
                    continue
                branch = entry.get("default_branch")
                if not isinstance(branch, str) or not branch:
                    branch = "master"
                seen.add(name)
                repositories.append({"name": name, "default_branch": branch})
            if len(payload) < 100:
                break
        return repositories

    def repositories(self, session: Any, token: Cancellation) -> list[dict[str, str]] | None:
        cached, fetched_at = self._read_repositories_file()
        now_wall = time.time()
        if cached is not None and fetched_at is not None and now_wall - fetched_at < _INDEX_MAX_AGE:
            return cached
        with self._lock:
            fail_until = self._repo_fail_until
        if time.monotonic() < fail_until:
            return cached
        try:
            fetched = self._fetch_repositories(session, token)
        except _IndexFailure:
            with self._lock:
                self._repo_fail_until = time.monotonic() + _INDEX_RETRY_DELAY
            return cached
        self._cache.store_json("thumbnail_catalog", _REPOS_FILE, {
            "fetched_at": time.time(),
            "repositories": fetched,
        })
        with self._lock:
            self._repo_fail_until = 0.0
        return fetched

    def _read_tree_file(self, filename: str, repository: str,
                        branch: str) -> tuple[list[str] | None, float | None]:
        raw = self._cache.read_json("thumbnail_catalog", filename)
        if not isinstance(raw, dict):
            return None, None
        fetched_at = raw.get("fetched_at")
        names = raw.get("names")
        if (not isinstance(fetched_at, (int, float)) or
                raw.get("repository") != repository or raw.get("branch") != branch or
                not isinstance(names, list)):
            return None, None
        if not all(isinstance(name, str) and name.lower().endswith(".png") and
                   "/" not in name for name in names):
            return None, None
        path = self._cache.path("thumbnail_catalog", filename)
        self._cache.touch(path)
        return list(names), float(fetched_at)

    def _fetch_tree_payload(self, session: Any, url: str,
                            token: Cancellation) -> dict[str, Any]:
        token.check()
        result = fetch_bytes(session, url, token, timeout=INDEX_TIMEOUT,
                             max_bytes=INDEX_PAYLOAD_LIMIT)
        if result.status != 200 or result.data is None:
            raise _IndexFailure()
        try:
            payload = json.loads(result.data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _IndexFailure() from None
        if not isinstance(payload, dict) or payload.get("truncated"):
            raise _IndexFailure()
        if not isinstance(payload.get("tree"), list):
            raise _IndexFailure()
        return payload

    @staticmethod
    def _boxart_names(tree: list[Any], *, require_prefix: bool) -> list[str]:
        prefix = "Named_Boxarts/"
        names: list[str] = []
        for entry in tree:
            if not isinstance(entry, dict) or entry.get("type") != "blob":
                continue
            path = entry.get("path")
            if not isinstance(path, str):
                continue
            if path.startswith(prefix):
                name = path[len(prefix):]
            elif require_prefix:
                continue
            else:
                name = path
            if not name or "/" in name or not name.lower().endswith(".png"):
                continue
            names.append(name)
        return names

    def _fetch_tree(self, session: Any, repository: str,
                    branch: str, token: Cancellation) -> list[str]:
        token.check()
        repository_segment = quote(repository, safe="")
        branch_segment = _quote_path(branch)
        base = (f"https://api.github.com/repos/libretro-thumbnails/"
                f"{repository_segment}/git/trees")
        payload = self._fetch_tree_payload(session, f"{base}/{branch_segment}", token)
        tree = payload["tree"]
        names = self._boxart_names(tree, require_prefix=True)
        if names:
            return names
        subtree_sha = None
        for entry in tree:
            if (isinstance(entry, dict) and entry.get("type") == "tree" and
                    entry.get("path") == "Named_Boxarts" and
                    isinstance(entry.get("sha"), str) and entry.get("sha")):
                subtree_sha = entry["sha"]
                break
        if subtree_sha is None:
            return []
        subtree = self._fetch_tree_payload(
            session, f"{base}/{quote(subtree_sha, safe='')}", token)
        return self._boxart_names(subtree["tree"], require_prefix=False)

    def tree(self, session: Any, repository: str, branch: str,
             token: Cancellation) -> list[str] | None:
        filename = _tree_filename(repository, branch)
        cached, fetched_at = self._read_tree_file(filename, repository, branch)
        now_wall = time.time()
        if cached is not None and fetched_at is not None and now_wall - fetched_at < _INDEX_MAX_AGE:
            return cached
        key = (repository, branch)
        with self._lock:
            fail_until = self._tree_fail_until.get(key, 0.0)
        if time.monotonic() < fail_until:
            return cached
        try:
            names = self._fetch_tree(session, repository, branch, token)
        except _IndexFailure:
            with self._lock:
                self._tree_fail_until[key] = time.monotonic() + _INDEX_RETRY_DELAY
            return cached
        self._cache.store_json("thumbnail_catalog", filename, {
            "fetched_at": time.time(),
            "repository": repository,
            "branch": branch,
            "names": names,
        })
        with self._lock:
            self._tree_fail_until.pop(key, None)
        return names

    def _cover_delayed(self, url: str) -> bool:
        with self._lock:
            until = self._cover_fail_until.get(url)
            if until is not None and time.monotonic() < until:
                return True
            if until is not None:
                self._cover_fail_until.pop(url, None)
        return False

    def _delay_cover(self, url: str) -> None:
        with self._lock:
            self._cover_fail_until[url] = time.monotonic() + _INDEX_RETRY_DELAY

    def cover(self, title: str | None, console_id: int | None, console_name: str | None,
              size: int, token: Cancellation) -> ArtworkImage | None:
        if not title:
            return None
        session = self._session()
        repositories = self.repositories(session, token)
        if not repositories:
            return None
        repository = select_repository(repositories, console_id, console_name)
        if repository is None:
            return None
        name = repository["name"]
        branch = repository.get("default_branch") or "master"
        names = self.tree(session, name, branch, token)
        if not names:
            return None
        filename = select_title(names, title)
        if filename is None:
            return None
        encoded_repository = quote(name, safe="")
        encoded_branch = _quote_path(branch)
        encoded_filename = quote(filename, safe="")
        url = (f"https://raw.githubusercontent.com/libretro-thumbnails/"
               f"{encoded_repository}/{encoded_branch}/Named_Boxarts/{encoded_filename}")
        cache_filename = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ".img"
        cached_path = self._cache.path("thumbnail_covers", cache_filename)
        cached = self._cache.read_valid_image(cached_path)
        if cached is not None:
            try:
                image = decode_square(cached, size)
            except ImageError:
                image = None
            if image is not None:
                self._cache.touch(cached_path)
                return image
        if self._cover_delayed(url):
            return None
        result = fetch_bytes(session, url, token, timeout=COVER_TIMEOUT,
                             max_bytes=COVER_PAYLOAD_LIMIT)
        if result.status == 200 and result.data is not None:
            try:
                image = decode_square(result.data, size)
            except ImageError:
                image = None
            if image is not None:
                self._cache.store_bytes("thumbnail_covers", cache_filename, result.data)
                with self._lock:
                    self._cover_fail_until.pop(url, None)
                return image
        self._delay_cover(url)
        return None
