from __future__ import annotations

import hashlib
import time
import unittest
from unittest import mock

from trophytracker.artwork import ArtRequest
from trophytracker.artwork.imaging import decode_square
from trophytracker.artwork.libretro import (_PLATFORM_ALIASES,
                                            _tree_filename,
                                            normalize_title,
                                            select_repository,
                                            select_title,
                                            sequel_numbers)
from trophytracker.artwork.network import (COVER_PAYLOAD_LIMIT,
                                           COVER_TIMEOUT,
                                           INDEX_PAYLOAD_LIMIT,
                                           INDEX_TIMEOUT, RA_TIMEOUT)

from tests.artwork.helpers import (ArtworkCase, FakeResponse, image_bytes,
                                   json_bytes, oversized_png)


class LibretroSelectionTests(unittest.TestCase):
    def test_title_normalization_rules(self) -> None:
        """LIB-36."""
        self.assertEqual(
            normalize_title("The Legend of Zelda: A Link to the Past (USA)"),
            "legend of zelda link to past")
        self.assertEqual(normalize_title("Pokémon Red Version"), "pokemon red version")
        self.assertEqual(normalize_title("Ｍｅｇａ Man 2"), "mega man 2")
        self.assertEqual(normalize_title("Mega-Man_2"), "mega man 2")
        self.assertEqual(normalize_title("Don't Stop"), "dont stop")
        self.assertEqual(normalize_title("An Apple"), "apple")
        self.assertEqual(normalize_title("Alpha Beta [Japan] {Rev 1}"), "alpha beta")
        self.assertNotEqual(normalize_title("ゲーム"), "")

    def test_sequel_numbers_arabic_and_roman(self) -> None:
        """LIB-36."""
        self.assertEqual(sequel_numbers("beacon ii"), frozenset({2}))
        self.assertEqual(sequel_numbers("beacon 2"), frozenset({2}))
        self.assertEqual(sequel_numbers("beacon iii x"), frozenset({3, 10}))
        self.assertEqual(sequel_numbers("beacon"), frozenset())

    def test_title_exact_normalized_equality_and_tie_break(self) -> None:
        """LIB-36."""
        self.assertEqual(
            select_title(["Beacon II.png", "Beacon 2.png"], "Beacon II"),
            "Beacon II.png")
        self.assertEqual(
            select_title(["Pokemon Red Version.png"],
                         "The Pokémon: Red Version (USA)"),
            "Pokemon Red Version.png")
        names = ["Beacon II (Japan).png", "Beacon II (USA).png", "Other.png"]
        self.assertEqual(select_title(names, "Beacon II"), "Beacon II (USA).png")

    def test_title_fuzzy_threshold_lead_and_sequel_acceptance(self) -> None:
        """LIB-36, acceptance."""
        self.assertEqual(
            select_title(["Chrono Triggr.png"], "Chrono Trigger"),
            "Chrono Triggr.png")
        self.assertEqual(
            select_title(["Chrono Triggr.png", "Chrono Triggar.png"], "Chrono Trigger"),
            "Chrono Triggr.png")
        self.assertIsNone(
            select_title(["Chrono Triggers.png", "Chrono Triggerr.png"], "Chrono Trigger"))
        self.assertIsNone(
            select_title(["Chrono Xylophone.png"], "Chrono Trigger"))
        # Acceptance: Beacon II must not fuzzy-match Beacon III.
        self.assertIsNone(select_title(["Beacon III.png"], "Beacon II"))

    def test_platform_alias_table_and_exact_selection(self) -> None:
        """LIB-35."""
        self.assertEqual(set(_PLATFORM_ALIASES),
                         {1, 8, 9, 11, 23, 26, 27, 30, 37, 43, 47, 48, 52, 57, 60, 66, 81})
        for console_id, aliases in _PLATFORM_ALIASES.items():
            repo_name = aliases[0]
            repositories = [{"name": repo_name, "default_branch": "master"}]
            selected = select_repository(repositories, console_id, None)
            self.assertIsNotNone(selected, msg=str(console_id))
            self.assertEqual(selected["name"], repo_name)
        three_do = [{"name": "The 3DO Company - 3DO", "default_branch": "master"}]
        self.assertEqual(select_repository(three_do, 43, None)["name"],
                         "The 3DO Company - 3DO")
        arcade = [{"name": "FBNeo - Arcade Games", "default_branch": "master"}]
        self.assertEqual(select_repository(arcade, 27, None)["name"],
                         "FBNeo - Arcade Games")
        gba = [{"name": "Nintendo - Game Boy Advance", "default_branch": "master"}]
        self.assertEqual(select_repository(gba, None, "game boy advance")["name"],
                         "Nintendo - Game Boy Advance")
        self.assertEqual(
            select_repository(gba, None, "Nintendo - Game Boy Advance")["name"],
            "Nintendo - Game Boy Advance")
        wii = [{"name": "Nintendo - Wii", "default_branch": "master"}]
        self.assertIsNone(select_repository(wii, None, "Nintendo Wii U"))
        self.assertEqual(select_repository(wii, None, "Nintendo Wii")["name"],
                         "Nintendo - Wii")
        wii_u = [{"name": "Nintendo - Wii U", "default_branch": "master"}]
        self.assertEqual(select_repository(wii_u, None, "Nintendo Wii U")["name"],
                         "Nintendo - Wii U")

    def test_network_limits_match_specification(self) -> None:
        """LIB-37."""
        self.assertEqual(COVER_PAYLOAD_LIMIT, 5 * 1024 * 1024)
        self.assertEqual(INDEX_PAYLOAD_LIMIT, 16 * 1024 * 1024)
        self.assertEqual(COVER_TIMEOUT, (3.0, 8.0))
        self.assertEqual(INDEX_TIMEOUT, (3.0, 8.0))
        self.assertEqual(RA_TIMEOUT, 10.0)


class LibretroNetworkTests(ArtworkCase):
    def _libretro_handler(self, repository: str = "Nintendo - Game Boy Advance",
                          branch: str = "master", filename: str = "Beacon.png",
                          raw_body: bytes | None = None,
                          truncated: bool = False):
        raw_body = raw_body if raw_body is not None else image_bytes((30, 60, 90, 255))

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": repository, "default_branch": branch,
                }]))
            if "/git/trees/" in url:
                return FakeResponse(json_bytes({
                    "truncated": truncated,
                    "tree": [{"type": "blob", "path": f"Named_Boxarts/{filename}"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(raw_body)
            return FakeResponse(b"", 404)

        return handler

    def test_repository_pagination_uses_branch_and_escaped_paths(self) -> None:
        """LIB-34, LIB-35, LIB-36."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon II (USA)", icon=None)
        png = image_bytes((1, 2, 3, 255))
        pages: dict[int, list[dict[str, str]]] = {
            1: [{"name": f"Unrelated {index}", "default_branch": "master"}
                for index in range(100)],
            2: [{"name": "Nintendo - Game Boy Advance",
                 "default_branch": "feature/box art"}],
        }
        seen_pages: list[str] = []

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                seen_pages.append(url)
                page = int(url.rsplit("page=", 1)[1])
                return FakeResponse(json_bytes(pages[page]))
            if "/git/trees/" in url:
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "blob",
                              "path": "Named_Boxarts/Beacon II (USA).png"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        result = self.load(ArtRequest("game", 16, game=game))
        self.assertIsNotNone(result)
        self.assertEqual(len(seen_pages), 2)
        self.assertIn("per_page=100&page=1", seen_pages[0])
        self.assertIn("per_page=100&page=2", seen_pages[1])
        urls = self.session.urls()
        self.assertIn(
            "https://api.github.com/repos/libretro-thumbnails/"
            "Nintendo%20-%20Game%20Boy%20Advance/git/trees/feature/box%20art",
            urls)
        self.assertIn(
            "https://raw.githubusercontent.com/libretro-thumbnails/"
            "Nintendo%20-%20Game%20Boy%20Advance/feature/box%20art/Named_Boxarts/"
            "Beacon%20II%20%28USA%29.png",
            urls)

    def test_repository_default_branch_falls_back_to_master(self) -> None:
        """LIB-34."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        handler = self._libretro_handler()
        original = handler

        def missing_branch(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([
                    {"name": "Nintendo - Game Boy Advance"}]))
            return original(url, timeout)

        self.session.handler = missing_branch
        self.assertIsNotNone(self.load(ArtRequest("game", 8, game=game)))
        tree_url = next(url for url in self.session.urls() if "/git/trees/" in url)
        self.assertTrue(tree_url.endswith("/git/trees/master"))

    def test_tree_can_resolve_named_boxarts_subtree_sha(self) -> None:
        """LIB-34."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        png = image_bytes((12, 34, 56, 255))

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": "Nintendo - Game Boy Advance", "default_branch": "master",
                }]))
            if url.endswith("/git/trees/master"):
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "tree", "path": "Named_Boxarts", "sha": "abc123"}],
                }))
            if url.endswith("/git/trees/abc123"):
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "blob", "path": "Beacon.png"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        result = self.load(ArtRequest("game", 8, game=game))
        self.assertEqual(result, decode_square(png, 8))
        self.assertTrue(any(url.endswith("/git/trees/abc123")
                            for url in self.session.urls()))
        self.assertTrue(any("Named_Boxarts/Beacon.png" in url
                            for url in self.session.urls()))

    def test_truncated_boxarts_subtree_is_rejected(self) -> None:
        """LIB-34."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": "Nintendo - Game Boy Advance", "default_branch": "master",
                }]))
            if url.endswith("/git/trees/master"):
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "tree", "path": "Named_Boxarts", "sha": "abc123"}],
                }))
            if url.endswith("/git/trees/abc123"):
                return FakeResponse(json_bytes({
                    "truncated": True,
                    "tree": [{"type": "blob", "path": "Beacon.png"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(image_bytes())
            return FakeResponse(b"", 404)

        self.session.handler = handler
        self.assertIsNone(self.load(ArtRequest("game", 8, game=game)))
        self.assertFalse(any("raw.githubusercontent.com" in url
                             for url in self.session.urls()))

    def test_repository_pagination_stops_after_ten_pages(self) -> None:
        """LIB-34."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Unknown Platform", icon=None)
        repo_calls: list[str] = []

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                repo_calls.append(url)
                page = int(url.rsplit("page=", 1)[1])
                return FakeResponse(json_bytes([
                    {"name": f"Other {page}-{index}", "default_branch": "master"}
                    for index in range(100)]))
            return FakeResponse(b"", 404)

        self.session.handler = handler
        self.assertIsNone(self.load(ArtRequest("game", 8, game=game)))
        self.assertEqual(len(repo_calls), 10)
        self.assertIn("page=10", repo_calls[-1])

    def test_truncated_tree_rejected_and_failed_index_waits_60_seconds(self) -> None:
        """LIB-34, LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        state = {"truncated": True}
        png = image_bytes((4, 5, 6, 255))

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": "Nintendo - Game Boy Advance", "default_branch": "master",
                }]))
            if "/git/trees/" in url:
                return FakeResponse(json_bytes({
                    "truncated": state["truncated"],
                    "tree": [{"type": "blob", "path": "Named_Boxarts/Beacon.png"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        request = ArtRequest("game", 8, game=game)
        current = [4000.0]
        with mock.patch("time.monotonic", side_effect=lambda: current[0]):
            self.assertIsNone(self.load(request))
            tree_calls = len([u for u in self.session.urls() if "/git/trees/" in u])
            raw_calls = len([u for u in self.session.urls() if "raw.githubusercontent" in u])
            self.assertEqual(tree_calls, 1)
            self.assertEqual(raw_calls, 0)
            current[0] = 4031.0
            self.assertIsNone(self.load(request))
            self.assertEqual(
                len([u for u in self.session.urls() if "/git/trees/" in u]), 1)
            current[0] = 4061.0
            state["truncated"] = False
            result = self.load(request)
        self.assertIsNotNone(result)
        self.assertEqual(
            len([u for u in self.session.urls() if "/git/trees/" in u]), 2)

    def test_stale_indexes_survive_refresh_failure(self) -> None:
        """LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        old = time.time() - 8 * 24 * 60 * 60
        repository = "Nintendo - Game Boy Advance"
        catalog = self.paths.cache("thumbnail_catalog")
        catalog.mkdir(parents=True, exist_ok=True)
        (catalog / "repos.json").write_bytes(json_bytes({
            "fetched_at": old,
            "repositories": [{"name": repository, "default_branch": "master"}],
        }))
        (catalog / _tree_filename(repository, "master")).write_bytes(json_bytes({
            "fetched_at": old,
            "repository": repository,
            "branch": "master",
            "names": ["Beacon.png"],
        }))
        png = image_bytes((7, 8, 9, 255))

        def handler(url: str, timeout):
            if "api.github.com" in url:
                return FakeResponse(b"", 500)
            if "raw.githubusercontent.com" in url:
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        request = ArtRequest("game", 8, game=game)
        result = self.load(request)
        self.assertIsNotNone(result)
        index_calls = [u for u in self.session.urls() if "api.github.com" in u]
        self.assertEqual(len(index_calls), 2)
        self.assertTrue(any("/git/trees/" in u for u in index_calls))
        raw_calls = [u for u in self.session.urls() if "raw.githubusercontent" in u]
        self.assertEqual(len(raw_calls), 1)
        # Another size uses cached stale indexes while the retry delay holds.
        self.assertIsNotNone(self.load(ArtRequest("game", 16, game=game)))
        self.assertEqual(len([u for u in self.session.urls() if "api.github.com" in u]), 2)

    def test_excessive_index_response_payload_is_rejected(self) -> None:
        """LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        self.session.handler = lambda url, timeout: FakeResponse(
            json_bytes([{"name": "Nintendo - Game Boy Advance",
                         "default_branch": "master"}]))
        with mock.patch("trophytracker.artwork.libretro.INDEX_PAYLOAD_LIMIT", 10):
            self.assertIsNone(self.load(ArtRequest("game", 8, game=game)))

    def test_cover_payload_pixel_limit_and_unavailable_url_delay(self) -> None:
        """LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon=None)
        state = {"kind": "large"}
        png = image_bytes((11, 22, 33, 255))
        large = b"y" * (5 * 1024 * 1024 + 1)

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": "Nintendo - Game Boy Advance", "default_branch": "master",
                }]))
            if "/git/trees/" in url:
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "blob", "path": "Named_Boxarts/Beacon.png"}],
                }))
            if "raw.githubusercontent.com" in url:
                if state["kind"] == "large":
                    return FakeResponse(large)
                if state["kind"] == "oversized":
                    return FakeResponse(oversized_png())
                if state["kind"] == "missing":
                    return FakeResponse(b"", 404)
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        request = ArtRequest("game", 8, game=game)
        self.assertIsNone(self.load(request))
        # A fresh service starts with empty in-memory source retry state.
        fresh = self.new_artwork()
        state["kind"] = "oversized"
        self.assertIsNone(self.load(request, fresh))
        fresh = self.new_artwork()
        state["kind"] = "missing"
        current = [5000.0]
        with mock.patch("time.monotonic", side_effect=lambda: current[0]):
            self.assertIsNone(self.load(request, fresh))
            raw_calls = [u for u in self.session.urls() if "raw.githubusercontent" in u]
            first_raw = len(raw_calls)
            current[0] = 5031.0
            self.assertIsNone(self.load(request, fresh))
            self.assertEqual(
                len([u for u in self.session.urls() if "raw.githubusercontent" in u]),
                first_raw)
            current[0] = 5065.0
            state["kind"] = "ok"
            result = self.load(request, fresh)
        self.assertIsNotNone(result)
        self.assertGreater(
            len([u for u in self.session.urls() if "raw.githubusercontent" in u]),
            first_raw)
        self.assertFalse(list(self.paths.cache("thumbnail_covers").glob("*"))
                         if not self.paths.cache("thumbnail_covers").exists() else
                         [p for p in self.paths.cache("thumbnail_covers").glob("*")
                          if p.is_file() and p.stat().st_size == len(large)])
