from __future__ import annotations

from pathlib import Path
from unittest import mock

from PIL import Image

from trophytracker.artwork import ArtRequest, Artwork, ArtworkImage
from trophytracker.artwork.imaging import decode_square
from trophytracker.errors import Cancelled, NotFoundError, RateLimitError, ValidationError
from trophytracker.jobs import Cancellation
from trophytracker.sync import WebApi

from tests.artwork.helpers import (ArtworkCase, FakeResponse, image_bytes,
                                   json_bytes)
from tests.support import NOW


class ServiceTests(ArtworkCase):
    def test_retroachievements_artwork_obeys_and_can_start_api_cooldown(self) -> None:
        """PLAN-NET-2: cached images still load and RA network requests share the wait."""
        from tests.sync.test_api import Response, VirtualToken

        token = VirtualToken()
        owner = self.app.accounts.credentials(self.owner)
        api_session = mock.Mock()
        api_session.get.return_value = Response(429, hint="600")
        api = WebApi(lambda: api_session, monotonic=lambda: token.now, clock=lambda: NOW)
        art = Artwork(self.app, self.suggest, lambda: self.session, api=api)
        cached = ArtRequest("award", 16, fragment="/Badge/cached.png")
        png = image_bytes()
        self.session.handler = lambda url, timeout: FakeResponse(png)
        self.assertIsNotNone(art.load(cached, token))
        with self.assertRaises(RateLimitError):
            api.get("API_GetConsoleIDs.php", owner, {}, token, bulk=True)
        self.assertIsNotNone(art.load(cached, token))
        self.assertIsNone(art.load(ArtRequest("award", 16, fragment="/Badge/uncached.png"), token))
        self.assertEqual(len(self.session.calls), 1)

        token.now = 600
        response = FakeResponse(status=429)
        response.headers = {"Retry-After": "86400"}
        self.session.handler = lambda url, timeout: response
        self.assertIsNone(art.load(ArtRequest("award", 16, fragment="/Badge/other.png"), token))
        self.assertEqual(len(self.session.calls), 2)
        with self.assertRaises(RateLimitError) as result:
            api.get("API_GetUserSummary.php", owner, {}, token)
        self.assertEqual(result.exception.retry_seconds, 86400)
        self.assertEqual(api_session.get.call_count, 1)

    def test_models_are_immutable_frozen_records(self) -> None:
        """ARCHITECTURE ArtRequest, ArtworkImage."""
        request = ArtRequest("game", 32)
        self.assertEqual((request.kind, request.size, request.game), ("game", 32, None))
        image = ArtworkImage(1, 1, b"\x00\x00\x00\xff")
        with self.assertRaises(Exception):
            request.size = 64  # type: ignore[misc]
        with self.assertRaises(Exception):
            image.width = 2  # type: ignore[misc]

    def test_matched_prefers_cached_retroachievements_image(self) -> None:
        """LIB-30, LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon", icon="/Images/Beacon.png")
        red = image_bytes((255, 0, 0, 255))
        self.session.handler = lambda url, timeout: FakeResponse(red)
        request = ArtRequest("game", 16, game=game)
        result = self.load(request)
        self.assertIsNotNone(result)
        self.assertEqual((result.width, result.height, len(result.rgba)),
                         (16, 16, 16 * 16 * 4))
        self.assertEqual(self.session.urls(),
                         ["https://i.retroachievements.org/Images/Beacon.png"])
        self.assertEqual(self.session.calls[0][1], 10)
        # A fresh service reuses the valid disk cache without network work.
        fresh = self.new_artwork()
        self.assertEqual(self.load(request, fresh), result)
        self.assertEqual(len(self.session.calls), 1)
        # Clearing decoded thumbnails still reuses the disk cache.
        self.art.clear_decoded()
        self.assertEqual(self.load(request), result)
        self.assertEqual(len(self.session.calls), 1)
        self.assertTrue(list(self.paths.cache("images").iterdir()))

    def test_matched_uses_adjacent_cover_after_catalog_artwork(self) -> None:
        """LIB-30/31: both local placements work and RetroAchievements retains priority."""
        self.add_console(5, "Game Boy Advance")
        local = image_bytes((0, 255, 0, 255))
        remote = image_bytes((255, 0, 0, 255))
        for index, directory in enumerate(("", "covers")):
            with self.subTest(directory=directory):
                game = self.add_game(index + 1, 5, f"Beacon {index}",
                                     icon=f"/Images/Beacon-{index}.png")
                copy = self.index(f"Beacon {index}.gba", game_id=game.id)
                folder = copy.path.parent / directory
                folder.mkdir(exist_ok=True)
                (folder / f"{copy.path.stem}.png").write_bytes(local)
                self.session.handler = lambda url, timeout: FakeResponse(b"", 404)
                request = ArtRequest("rom", 16, game=game, rom=copy)
                self.assertEqual(self.load(request), decode_square(local, 16))
                self.art.invalidate((copy.id,))
                self.session.handler = lambda url, timeout: FakeResponse(remote)
                self.assertEqual(self.load(request), decode_square(remote, 16))

    def test_matched_falls_back_to_libretro_catalog_title_and_console(self) -> None:
        """LIB-30, LIB-34, LIB-35, LIB-37."""
        self.add_console(5, "Game Boy Advance")
        game = self.add_game(1, 5, "Beacon II", icon="/Images/missing.png")
        png = image_bytes((0, 255, 0, 255))
        rom = self.index("Physical Copy.gba", game_id=game.id)
        rom.path.with_suffix(".png").write_bytes(image_bytes((255, 0, 0, 255)))

        def handler(url: str, timeout):
            if "i.retroachievements.org" in url:
                return FakeResponse(b"", 404)
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([{
                    "name": "Nintendo - Game Boy Advance", "default_branch": "master",
                }]))
            if "/git/trees/" in url:
                return FakeResponse(json_bytes({
                    "truncated": False,
                    "tree": [{"type": "blob", "path": "Named_Boxarts/Beacon II.png"}],
                }))
            if "raw.githubusercontent.com" in url:
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        result = self.load(ArtRequest("rom", 32, game=game, rom=rom))
        self.assertEqual(result, decode_square(png, 32))
        urls = self.session.urls()
        self.assertEqual(urls[0], "https://i.retroachievements.org/Images/missing.png")
        self.assertEqual(self.session.calls[0][1], 10)
        self.assertIn("per_page=100&page=1", urls[1])
        self.assertEqual(self.session.calls[1][1], (3.0, 8.0))
        self.assertIn(
            "https://api.github.com/repos/libretro-thumbnails/"
            "Nintendo%20-%20Game%20Boy%20Advance/git/trees/master",
            urls)
        self.assertIn(
            "https://raw.githubusercontent.com/libretro-thumbnails/"
            "Nintendo%20-%20Game%20Boy%20Advance/master/Named_Boxarts/Beacon%20II.png",
            urls)

    def test_chosen_cover_precedes_adjacent_artwork_acceptance(self) -> None:
        """LIB-30, LIB-31, GUI-LIB-17 acceptance."""
        rom = self.index("Dawn (JP).gba")
        adjacent = rom.path.parent / "Dawn-cover.png"
        adjacent.write_bytes(image_bytes((0, 0, 255, 255)))
        chosen = self.paths.local_cover(rom.id)
        chosen.parent.mkdir(parents=True, exist_ok=True)
        chosen_bytes = image_bytes((255, 0, 0, 255))
        chosen.write_bytes(chosen_bytes)
        result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertEqual(result, decode_square(chosen_bytes, 4))

    def test_local_lookup_stem_directory_variant_and_extension_order(self) -> None:
        """LIB-31."""
        rom = self.index("Dawn (JP).gba")
        directory = rom.path.parent
        (directory / "covers").mkdir()
        (directory / "images").mkdir()
        (directory / "covers" / "Dawn (JP).png").write_bytes(
            image_bytes((0, 0, 255, 255)))
        (directory / "images" / "Dawn (JP).png").write_bytes(
            image_bytes((0, 255, 0, 255)))
        (directory / "Dawn.png").write_bytes(image_bytes((255, 0, 0, 255)))
        result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertEqual(result, decode_square(image_bytes((0, 0, 255, 255)), 4))
        # The full stem is exhausted before the derived title; bare stem
        # extensions precede -image and unreadable candidates are skipped.
        (directory / "covers" / "Dawn (JP).png").unlink()
        (directory / "Dawn (JP).png").write_bytes(b"not an image")
        (directory / "Dawn (JP).jpg").write_bytes(
            image_bytes((255, 255, 0, 255), fmt="JPEG", mode="RGB"))
        (directory / "Dawn (JP)-image.png").write_bytes(
            image_bytes((0, 255, 255, 255)))
        self.art.invalidate([rom.id])
        result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertIsNotNone(result)
        self.assertEqual(result.width, 4)

    def test_unmatched_suggestion_fallback_uses_cutoff_and_same_console(self) -> None:
        """LIB-30."""
        self.add_console(5, "Game Boy Advance")
        self.add_console(3, "Super Nintendo")
        game = self.add_game(1, 5, "Dawn", icon="/Images/dawn.png")
        self.add_game(2, 5, "Other", icon="/Images/other.png")
        self.add_game(3, 3, "Wrong Console", icon="/Images/wrong.png")
        rom = self.index("Dawn (JP).gba")
        png = image_bytes((10, 20, 30, 255))

        def handler(url: str, timeout):
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([]))
            if url == "https://i.retroachievements.org/Images/dawn.png":
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        self.suggest.result = game
        result = self.load(ArtRequest("rom", 8, rom=rom))
        self.assertEqual(result, decode_square(png, 8))
        self.assertEqual(len(self.suggest.calls), 1)
        title, candidates, cutoff = self.suggest.calls[0]
        self.assertEqual(title, "Dawn")
        self.assertEqual(cutoff, 0.45)
        self.assertEqual({candidate.id for candidate in candidates}, {1, 2})

    def test_unmatched_returns_placeholder_when_all_sources_fail(self) -> None:
        """LIB-30, LIB-37."""
        self.add_console(5, "Game Boy Advance")
        rom = self.index("Nothing.gba")
        self.session.handler = lambda url, timeout: FakeResponse(b"", 404)
        self.assertIsNone(self.load(ArtRequest("rom", 8, rom=rom)))
        self.assertEqual(len(self.suggest.calls), 1)

    def test_choose_cover_validates_and_publishes_png_independently(self) -> None:
        """LIB-31, DATA-23, GUI-LIB-17."""
        rom = self.index("Choose.gba")
        source = self.paths.root / "original-name.jpg"
        source.write_bytes(image_bytes((200, 100, 50, 255), fmt="JPEG", mode="RGB"))
        self.art.choose_cover(self.owner, rom.id, source, Cancellation())
        self.assertTrue(source.exists())
        target = self.paths.local_cover(rom.id)
        self.assertEqual(target.name, f"{rom.id}.png")
        self.assertTrue(target.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(target) as saved:
            self.assertEqual(saved.format, "PNG")
        self.assertIsNotNone(self.load(ArtRequest("rom", 8, rom=rom)))
        previous = target.read_bytes()
        invalid = self.paths.root / "invalid.bin"
        invalid.write_bytes(b"not an image")
        with self.assertRaises(ValidationError) as caught:
            self.art.choose_cover(self.owner, rom.id, invalid, Cancellation())
        self.assertIn("could not be read as an image", str(caught.exception).lower())
        self.assertEqual(target.read_bytes(), previous)
        with self.assertRaises(NotFoundError):
            self.art.choose_cover(self.add_account("Bob"), rom.id, source, Cancellation())
        with self.assertRaises(NotFoundError):
            self.art.choose_cover(self.owner, 9999, source, Cancellation())

        self.add_console(5, "Game Boy Advance")
        self.add_game(1, 5, "Matched")
        matched = self.index("Matched.gba", game_id=1)
        with self.assertRaises(ValidationError):
            self.art.choose_cover(self.owner, matched.id, source, Cancellation())
        self.assertFalse(self.paths.local_cover(matched.id).exists())

    def test_choose_cover_rechecks_unmatched_status_at_publication(self) -> None:
        """LIB-31, ARCHITECTURE cover publication coordination."""
        self.add_console(5, "Game Boy Advance")
        self.add_game(1, 5, "Matched")
        rom = self.index("Race.gba")
        source = self.paths.root / "cover.png"
        source.write_bytes(image_bytes((1, 2, 3, 255)))
        from trophytracker.artwork import service as service_module

        original = service_module.encode_png

        def encode_after_matching(path: Path) -> bytes:
            self.app.roms.set_match(self.owner, rom.id, 1, manual=True)
            return original(path)

        with mock.patch.object(service_module, "encode_png", side_effect=encode_after_matching):
            with self.assertRaises(ValidationError):
                self.art.choose_cover(self.owner, rom.id, source, Cancellation())
        self.assertFalse(self.paths.local_cover(rom.id).exists())

    def test_choose_cover_rechecks_account_ownership_at_publication(self) -> None:
        """LIB-31, DATA-37, ARCHITECTURE cover publication coordination."""
        rom = self.index("Account.gba")
        source = self.paths.root / "cover.png"
        source.write_bytes(image_bytes((1, 2, 3, 255)))
        from trophytracker.artwork import service as service_module

        original = service_module.encode_png

        def encode_after_removal(path: Path) -> bytes:
            self.app.accounts.remove(self.owner)
            return original(path)

        with mock.patch.object(service_module, "encode_png", side_effect=encode_after_removal):
            with self.assertRaises(NotFoundError):
                self.art.choose_cover(self.owner, rom.id, source, Cancellation())
        self.assertFalse(self.paths.local_cover(rom.id).exists())

    def test_choose_cover_honours_cancellation(self) -> None:
        """LIB-31."""
        rom = self.index("Cancel.gba")
        source = self.paths.root / "cover.png"
        source.write_bytes(image_bytes((1, 2, 3, 255)))
        token = Cancellation()
        token.cancel()
        with self.assertRaises(Cancelled):
            self.art.choose_cover(self.owner, rom.id, source, token)
        self.assertFalse(self.paths.local_cover(rom.id).exists())

    def test_invalidate_and_clear_decoded_refresh_affected_covers(self) -> None:
        """LIB-31, LIB-38."""
        rom = self.index("Change.gba")
        adjacent = rom.path.parent / "Change.png"
        adjacent.write_bytes(image_bytes((255, 0, 0, 255)))
        request = ArtRequest("rom", 4, rom=rom)
        red = self.load(request)
        adjacent.write_bytes(image_bytes((0, 255, 0, 255)))
        self.assertEqual(self.load(request), red)
        self.art.invalidate([rom.id])
        green = self.load(request)
        self.assertNotEqual(green, red)
        adjacent.write_bytes(image_bytes((0, 0, 255, 255)))
        self.art.clear_decoded()
        blue = self.load(request)
        self.assertNotEqual(blue, green)

    def test_failed_display_request_retries_after_30_seconds(self) -> None:
        """LIB-38."""
        state = {"response": FakeResponse(b"", 404)}
        self.session.handler = lambda url, timeout: state["response"]
        request = ArtRequest("award", 8, fragment="/Badge/one.png")
        current = [1000.0]
        with mock.patch("time.monotonic", side_effect=lambda: current[0]):
            self.assertIsNone(self.load(request))
            self.assertEqual(len(self.session.calls), 1)
            self.assertIsNone(self.load(request))
            self.assertEqual(len(self.session.calls), 1)
            current[0] = 1031.0
            state["response"] = FakeResponse(image_bytes((1, 2, 3, 255)))
            result = self.load(request)
        self.assertIsNotNone(result)
        self.assertEqual(len(self.session.calls), 2)

    def test_award_avatar_and_activity_cache_names_and_reuse(self) -> None:
        """LIB-30, LIB-37, DATA-23, SYNC-07."""
        png = image_bytes((50, 60, 70, 255))
        self.session.handler = lambda url, timeout: FakeResponse(png)
        award = self.load(ArtRequest("award", 16, fragment="/Badge/1.png"))
        avatar = self.load(ArtRequest(
            "avatar", 40, username="Alice", fragment="/UserPic/Alice.png"))
        activity = self.load(ArtRequest("activity", 24, fragment="/Images/Game.png"))
        self.assertIsNotNone(award)
        self.assertIsNotNone(avatar)
        self.assertIsNotNone(activity)
        self.assertEqual(self.session.urls(), [
            "https://i.retroachievements.org/Badge/1.png",
            "https://i.retroachievements.org/UserPic/Alice.png",
            "https://i.retroachievements.org/Images/Game.png",
        ])
        self.assertTrue(list(self.paths.cache("badge_images").iterdir()))
        avatar_cache = self.paths.cache("user_pics") / "Alice.png"
        self.assertTrue(avatar_cache.exists())
        self.assertTrue(avatar_cache.read_bytes().startswith(b"\x89PNG"))
        self.assertTrue(list(self.paths.cache("activity_icons").iterdir()))
        calls = len(self.session.calls)
        fresh = self.new_artwork()
        self.assertEqual(self.load(ArtRequest("award", 16, fragment="/Badge/1.png"), fresh),
                         award)
        self.assertEqual(self.load(ArtRequest(
            "avatar", 40, username="Alice", fragment="/UserPic/Alice.png"), fresh), avatar)
        self.assertEqual(len(self.session.calls), calls)
        self.assertIsNone(self.load(ArtRequest("avatar", 40, username="Alice", fragment=None)))

    def test_image_crop_and_rgba_row_order(self) -> None:
        """LIB-37, ARCHITECTURE ArtworkImage layout."""
        from io import BytesIO

        image = Image.new("RGBA", (4, 2), (255, 0, 0, 255))
        for x in (2, 3):
            for y in (0, 1):
                image.putpixel((x, y), (0, 0, 255, 255))
        output = BytesIO()
        image.save(output, format="PNG")
        image.close()
        result = decode_square(output.getvalue(), 2)
        self.assertEqual(len(result.rgba), 16)
        self.assertEqual(result.rgba[:4], b"\xff\x00\x00\xff")
        self.assertEqual(result.rgba[4:8], b"\x00\x00\xff\xff")
        self.assertEqual(result.rgba[8:12], b"\xff\x00\x00\xff")
        self.assertEqual(result.rgba[12:16], b"\x00\x00\xff\xff")

    def test_concurrent_requests_for_same_image_are_coalesced(self) -> None:
        """LIB-37."""
        import threading
        import time

        started = threading.Event()
        release = threading.Event()
        png = image_bytes((8, 9, 10, 255))

        def handler(url: str, timeout):
            started.set()
            release.wait(1.0)
            return FakeResponse(png)

        self.session.handler = handler
        request = ArtRequest("award", 8, fragment="/Badge/shared.png")
        results: list[ArtworkImage | None] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                results.append(self.load(request))
            except BaseException as error:  # pragma: no cover - assertion aid
                errors.append(error)

        first = threading.Thread(target=worker)
        second = threading.Thread(target=worker)
        first.start()
        self.assertTrue(started.wait(1.0))
        second.start()
        time.sleep(0.05)
        release.set()
        first.join(1.0)
        second.join(1.0)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.session.calls), 1)

    def test_load_honours_cancellation_before_network(self) -> None:
        """LIB-37, GUI-WIN-4."""
        token = Cancellation()
        token.cancel()
        with self.assertRaises(Cancelled):
            self.art.load(ArtRequest("award", 16, fragment="/Badge/1.png"), token)
        self.assertEqual(self.session.calls, [])
        with self.assertRaises(ValidationError):
            self.load(ArtRequest("award", 0, fragment="/Badge/1.png"))
