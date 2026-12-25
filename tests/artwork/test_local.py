from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from trophytracker.artwork import ArtRequest
from trophytracker.artwork.imaging import decode_square
from trophytracker.artwork.local import (dolphin_cover_paths, gametdb_regions,
                                         read_disc_id)

from tests.artwork.helpers import (ArtworkCase, FakeResponse, image_bytes,
                                   json_bytes, oversized_png)


def wii_iso(disc_id: bytes = b"NAXE42") -> bytes:
    data = bytearray(0x40)
    data[0:6] = disc_id
    data[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
    return bytes(data)


def gamecube_iso(disc_id: bytes = b"GMSE01") -> bytes:
    data = bytearray(0x40)
    data[0:6] = disc_id
    data[0x1C:0x20] = b"\xc2\x33\x9f\x3d"
    return bytes(data)


def rvz_header(disc_id: bytes = b"NAXE42", disc_type: int = 2) -> bytes:
    data = bytearray(0x60)
    data[0:4] = b"RVZ\x01"
    data[0x48:0x4C] = disc_type.to_bytes(4, "big")
    data[0x58:0x5E] = disc_id
    return bytes(data)


def wia_header(disc_id: bytes = b"GMSE01", disc_type: int = 1) -> bytes:
    data = bytearray(0x60)
    data[0:4] = b"WIA\x01"
    data[0x48:0x4C] = disc_type.to_bytes(4, "big")
    data[0x58:0x5E] = disc_id
    return bytes(data)


class LocalArtworkTests(ArtworkCase):
    def patch_home(self) -> tuple[Path, Path]:
        xdg = self.paths.root / "xdg"
        home = self.paths.root / "home"
        xdg.mkdir()
        home.mkdir()
        patcher = mock.patch.dict(
            os.environ, {"XDG_CACHE_HOME": str(xdg), "HOME": str(home), "USERPROFILE": str(home)}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        return xdg, home

    def test_disc_identifier_validation_for_wii_and_gamecube(self) -> None:
        """LIB-32."""
        root = self.paths.root / "discs"
        root.mkdir()
        wii = root / "game.iso"
        wii.write_bytes(wii_iso())
        self.assertEqual(read_disc_id(wii, 19), "NAXE42")
        self.assertIsNone(read_disc_id(wii, 16))
        self.assertIsNone(read_disc_id(wii, 5))
        gc = root / "game.gcm"
        gc.write_bytes(gamecube_iso())
        self.assertEqual(read_disc_id(gc, 16), "GMSE01")
        self.assertIsNone(read_disc_id(gc, 19))
        rvz = root / "game.rvz"
        rvz.write_bytes(rvz_header())
        self.assertEqual(read_disc_id(rvz, 19), "NAXE42")
        self.assertIsNone(read_disc_id(rvz, 16))
        wia = root / "game.wia"
        wia.write_bytes(wia_header())
        self.assertEqual(read_disc_id(wia, 16), "GMSE01")
        self.assertIsNone(read_disc_id(wia, 19))
        # Magic, disc type and identifier validation failures.
        wrong_magic = root / "wrong.rvz"
        wrong_magic.write_bytes(b"WIA\x01" + rvz_header()[4:])
        self.assertIsNone(read_disc_id(wrong_magic, 19))
        wrong_type = root / "wrong.wia"
        wrong_type.write_bytes(wia_header(disc_type=2))
        self.assertIsNone(read_disc_id(wrong_type, 16))
        bad_id = root / "bad.iso"
        bad_id.write_bytes(wii_iso(b"naxe42"))
        self.assertIsNone(read_disc_id(bad_id, 19))
        short = root / "short.iso"
        short.write_bytes(b"NAX")
        self.assertIsNone(read_disc_id(short, 19))

    def test_dolphin_cache_directories_and_pixel_limit(self) -> None:
        """LIB-32, LIB-37."""
        xdg, home = self.patch_home()
        expected = dolphin_cover_paths("NAXE42")
        self.assertEqual(expected[0],
                         xdg / "dolphin-emu" / "GameCovers" / "NAXE42.png")
        self.assertEqual(
            expected[1],
            home / ".var" / "app" / "org.DolphinEmu.dolphin-emu" / "cache" /
            "dolphin-emu" / "GameCovers" / "NAXE42.png")
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        first = expected[0]
        first.parent.mkdir(parents=True)
        first.write_bytes(oversized_png())
        second = expected[1]
        second.parent.mkdir(parents=True)
        second.write_bytes(image_bytes((0, 0, 255, 255)))
        result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertEqual(result, decode_square(image_bytes((0, 0, 255, 255)), 4))
        self.assertEqual(self.session.calls, [])

    def test_dolphin_first_directory_is_preferred(self) -> None:
        """LIB-32, LIB-37."""
        self.patch_home()
        expected = dolphin_cover_paths("NAXE42")
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        for path, color in ((expected[0], (255, 0, 0, 255)),
                            (expected[1], (0, 0, 255, 255))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image_bytes(color))
        result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertEqual(result, decode_square(image_bytes((255, 0, 0, 255)), 4))
        self.assertEqual(self.session.calls, [])

    def test_gametdb_region_selection_mapping(self) -> None:
        """LIB-33."""
        expected_first = {
            "E": "US", "P": "EN", "J": "JA", "K": "KO", "W": "ZH",
            "D": "DE", "F": "FR", "I": "IT", "S": "ES", "H": "NL",
            "U": "AU", "X": "EN",
        }
        for character, region in expected_first.items():
            regions = gametdb_regions(f"ABC{character}12")
            self.assertEqual(regions[0], region)
            self.assertIn("EN", regions)
            self.assertIn("US", regions)
            self.assertEqual(len(regions), len(set(regions)))
            if region in {"EN", "US"}:
                self.assertEqual(len(regions), 2)
            else:
                self.assertEqual(len(regions), 3)
        self.assertEqual(gametdb_regions("NAXE42"), ("US", "EN"))

    def test_gametdb_download_caches_by_disc_id(self) -> None:
        """LIB-32, LIB-33, LIB-37."""
        self.patch_home()
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        png = image_bytes((0, 255, 0, 255))

        def handler(url: str, timeout):
            if url == "https://art.gametdb.com/wii/cover/US/NAXE42.png":
                return FakeResponse(png)
            return FakeResponse(b"", 404)

        self.session.handler = handler
        result = self.load(ArtRequest("rom", 8, rom=rom))
        self.assertEqual(result, decode_square(png, 8))
        self.assertEqual(self.session.urls(),
                         ["https://art.gametdb.com/wii/cover/US/NAXE42.png"])
        self.assertEqual(self.session.calls[0][1], (3.0, 8.0))
        cached = self.paths.cache("rom_covers") / "NAXE42.png"
        self.assertTrue(cached.exists())
        calls = len(self.session.calls)
        fresh = self.new_artwork()
        self.assertEqual(self.load(ArtRequest("rom", 8, rom=rom), fresh), result)
        self.assertEqual(len(self.session.calls), calls)

    def test_gametdb_404_suppression_acceptance_and_other_sources(self) -> None:
        """LIB-33, LIB-37 acceptance."""
        self.patch_home()
        self.add_console(19, "Wii")
        game = self.add_game(1, 19, "Dawn", icon="/Images/dawn.png")
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        state = {"ra": False}

        def handler(url: str, timeout):
            if "art.gametdb.com" in url:
                return FakeResponse(b"", 404)
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([]))
            if "i.retroachievements.org/Images/dawn.png" in url and state["ra"]:
                return FakeResponse(image_bytes((1, 255, 2, 255)))
            return FakeResponse(b"", 404)

        self.session.handler = handler
        request = ArtRequest("rom", 8, rom=rom)
        current = [1000.0]
        with mock.patch("time.monotonic", side_effect=lambda: current[0]):
            self.assertIsNone(self.load(request))
            gametdb_urls = [url for url in self.session.urls() if "gametdb" in url]
            self.assertEqual(gametdb_urls, [
                "https://art.gametdb.com/wii/cover/US/NAXE42.png",
                "https://art.gametdb.com/wii/cover/EN/NAXE42.png",
            ])
            current[0] = 1000.0 + 3601.0
            self.suggest.result = game
            state["ra"] = True
            result = self.load(request)
        self.assertEqual(result, decode_square(image_bytes((1, 255, 2, 255)), 8))
        gametdb_urls_after = [url for url in self.session.urls() if "gametdb" in url]
        self.assertEqual(gametdb_urls_after, gametdb_urls)

    def test_gametdb_transient_failure_defers_retry_60_seconds(self) -> None:
        """LIB-33."""
        self.patch_home()
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        state = {"status": 500}

        def handler(url: str, timeout):
            if "art.gametdb.com" in url:
                if state["status"] == 200:
                    return FakeResponse(image_bytes((9, 8, 7, 255)))
                return FakeResponse(b"", state["status"])
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([]))
            return FakeResponse(b"", 404)

        self.session.handler = handler
        request = ArtRequest("rom", 4, rom=rom)
        current = [2000.0]
        with mock.patch("time.monotonic", side_effect=lambda: current[0]):
            self.assertIsNone(self.load(request))
            first_count = len([u for u in self.session.urls() if "gametdb" in u])
            current[0] = 2031.0
            self.art.invalidate([])
            self.assertIsNone(self.load(request))
            second_count = len([u for u in self.session.urls() if "gametdb" in u])
            self.assertEqual(second_count, first_count)
            current[0] = 2061.0
            state["status"] = 200
            result = self.load(request)
        self.assertIsNotNone(result)
        third_count = len([u for u in self.session.urls() if "gametdb" in u])
        self.assertGreater(third_count, second_count)

    def test_gametdb_enforces_payload_and_pixel_limits(self) -> None:
        """LIB-37."""
        self.patch_home()
        rom = self.index("NAXE42.iso", console_id=19, content=wii_iso())
        large = b"x" * (5 * 1024 * 1024 + 1)
        state = {"body": large}

        def handler(url: str, timeout):
            if "art.gametdb.com" in url:
                return FakeResponse(state["body"])
            if "api.github.com/orgs/libretro-thumbnails/repos" in url:
                return FakeResponse(json_bytes([]))
            return FakeResponse(b"", 404)

        self.session.handler = handler
        self.assertIsNone(self.load(ArtRequest("rom", 4, rom=rom)))
        self.assertFalse((self.paths.cache("rom_covers") / "NAXE42.png").exists())
        with mock.patch("time.monotonic", return_value=10**9.0):
            state["body"] = oversized_png()
            result = self.load(ArtRequest("rom", 4, rom=rom))
        self.assertIsNone(result)
        self.assertFalse((self.paths.cache("rom_covers") / "NAXE42.png").exists())

    def test_libretro_repository_empty_does_not_block_placeholder(self) -> None:
        """LIB-30, LIB-37."""
        self.add_console(5, "Game Boy Advance")
        rom = self.index("Nothing.gba")
        self.session.handler = lambda url, timeout: (
            FakeResponse(json_bytes([])) if "libretro-thumbnails/repos" in url
            else FakeResponse(b"", 404))
        self.assertIsNone(self.load(ArtRequest("rom", 8, rom=rom)))
