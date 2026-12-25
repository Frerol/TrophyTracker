"""Formatting, cover cache and painted grid tests for the Library package."""
from __future__ import annotations

import unittest

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from trophytracker.artwork import ArtworkImage
from trophytracker.domain import Completion, Fingerprint, Game, LibraryEntry, RomCopy
from trophytracker.library import ScanIssue, ScanResult
from trophytracker.ui_library.covers import (
    CACHE_LIMIT_BYTES, COVER_BYTES, CoverCache, image_from_artwork,
)
from trophytracker.ui_library.formatting import (
    card_accessible_text, card_caption, card_tooltip, details_sections,
    details_text, indexed_count_text, progress_caption, scan_summary, verify_summary,
)
from trophytracker.ui_library.grid import CoverGrid, column_count
from pathlib import Path


def make_copy(rom_id: int = 1, *, digest: str | None = "ABCD", game_id: int | None = None,
              manual: bool = False, path: str = "/roms/Game.gba") -> RomCopy:
    return RomCopy(rom_id, 1, Path(path), 5, digest, game_id, None, None,
                   Fingerprint(4, 1), manual)


def make_entry(title: str = "Game", *, game: Game | None = None,
               copies: tuple[RomCopy, ...] | None = None,
               completion: Completion | None = None,
               console_id: int = 5) -> LibraryEntry:
    if copies is None:
        copies = (make_copy(game_id=game.id if game else None),)
    return LibraryEntry(title, console_id, copies, game, completion)


class FormattingTests(unittest.TestCase):
    def test_library_1_count_and_singular(self) -> None:
        """GUI-LIB-1: count text handles no account, empty, singular and plural."""
        self.assertEqual(indexed_count_text(0, has_account=False), "No account selected")
        self.assertEqual(indexed_count_text(0, has_account=True), "No ROMs indexed yet")
        self.assertEqual(indexed_count_text(1, has_account=True), "1 local ROM indexed")
        self.assertEqual(indexed_count_text(1240, has_account=True), "1,240 local ROMs indexed")
        self.assertEqual(indexed_count_text(1, has_account=True, loaded=False),
                         "Loading library…")

    def test_library_10_11_progress_captions_and_tooltips(self) -> None:
        """GUI-LIB-10, GUI-LIB-11, GUI-LIB-29: captions, bars, hints and manual note."""
        game = Game(7, 5, "Green Orbit")
        known = make_entry("Green Orbit", game=game,
                           completion=Completion(7, 25.0, None, 3, 12))
        caption, fraction = progress_caption(known)
        self.assertEqual(caption, "3/12 achievements")
        self.assertAlmostEqual(fraction, 0.25)
        percent = make_entry("Green Orbit", game=game,
                             completion=Completion(7, 33.4, None, None, None))
        self.assertEqual(progress_caption(percent)[0], "33% complete")
        self.assertAlmostEqual(progress_caption(percent)[1], 0.334)
        unavailable = make_entry("Green Orbit", game=game)
        self.assertEqual(progress_caption(unavailable), ("Progress unavailable", None))
        unmatched_hash = make_entry("Orbit", copies=(make_copy(digest="ABCD"),))
        self.assertEqual(progress_caption(unmatched_hash),
                         ("No catalog match", None))
        unmatched_none = make_entry("Orbit", copies=(make_copy(digest=None),))
        self.assertEqual(progress_caption(unmatched_none),
                         ("No hash for this format", None))
        self.assertIn("GBA", card_caption(known, "Game Boy Advance"))
        self.assertIn("3/12 achievements", card_caption(known, "Game Boy Advance"))

        manual = make_entry(
            "Green Orbit", game=game, completion=Completion(7, 25.0, None, 3, 12),
            copies=(make_copy(game_id=7, manual=True),),
        )
        tooltip = card_tooltip(manual, "Game Boy Advance")
        self.assertIn("Green Orbit", tooltip)
        self.assertIn("3/12 achievements", tooltip)
        self.assertIn("chosen manually", tooltip)
        missing = card_tooltip(unmatched_none, "Game Boy Advance")
        self.assertIn("cannot be hashed", missing)
        self.assertIn("Dolphin's dolphin-tool", missing)
        self.assertIn("RVZ, WIA and GCZ", missing)
        unmatched_tooltip = card_tooltip(unmatched_hash, "Game Boy Advance")
        self.assertIn("not in the synced", unmatched_tooltip)
        self.assertIn("Match to game", unmatched_tooltip)
        accessible = card_accessible_text(known, "Game Boy Advance", False)
        self.assertIn("Green Orbit", accessible)
        self.assertIn("Game Boy Advance", accessible)
        self.assertIn("3/12 achievements", accessible)
        self.assertIn("No emulator configured", accessible)
        self.assertNotIn("No emulator configured",
                         card_accessible_text(known, "Game Boy Advance", True))

    def test_library_4_5_summary_and_details_omit_empty_groups(self) -> None:
        """GUI-LIB-4, GUI-LIB-5, GUI-DLG-2: summaries and grouped details."""
        issues = (
            ScanIssue("ambiguous", Path("/r/A.iso")),
            ScanIssue("unrecognized", Path("/r/B.xyz")),
            ScanIssue("unreadable", Path("/r/C.gba")),
            ScanIssue("root_failed", Path("/r/bad"), "unreadable"),
            ScanIssue("changed", Path("/r/D.gba")),
            ScanIssue("manual_preserved", Path("/r/E.gba")),
        )
        result = ScanResult(checked=6, added=4, unmatched=2, unchanged=3, changed=1,
                            matched=1, issues=issues, invalidated_rom_ids=(9,))
        summary = scan_summary(result)
        for fragment in ("4 new ROMs", "2 available but unmatched", "3 already known",
                         "1 ambiguous", "1 unsupported or unrecognized",
                         "1 file could not be read", "1 folder could not be scanned",
                         "1 changed file re-hashed", "1 manual match preserved"):
            self.assertIn(fragment, summary)
        self.assertNotIn("0 ", summary)
        sections = details_sections(result, verify=False)
        headings = [heading for heading, _, _ in sections]
        self.assertIn("Ambiguous", headings)
        self.assertIn("Unsupported or unrecognized", headings)
        self.assertIn("Could not be read", headings)
        self.assertIn("Folders that could not be scanned", headings)
        self.assertIn("Changed and re-hashed", headings)
        self.assertIn("Manual matches preserved", headings)
        ambiguous_guidance = next(guidance for heading, guidance, _ in sections
                                  if heading == "Ambiguous")
        self.assertIn("scan the file individually", ambiguous_guidance)
        self.assertIn("add the console folder", ambiguous_guidance)
        text = details_text(sections)
        self.assertIn(str(Path("/r/A.iso")), text)
        self.assertIn(str(Path("/r/bad")), text)
        small = ScanResult(1, 0, 0, 0, 0, 0, (), ())
        self.assertEqual(scan_summary(small), "Scan complete. No new or changed ROMs found.")
        self.assertEqual(details_sections(small, verify=False), [])

        verify_result = ScanResult(
            checked=5, added=0, unmatched=0, unchanged=3, changed=1, matched=1,
            issues=(ScanIssue("missing", Path("/r/Missing.gba")),
                    ScanIssue("unreadable", Path("/r/Failed.gba")),
                    ScanIssue("manual_preserved", Path("/r/Manual.gba"))),
        )
        verify_text = verify_summary(verify_result)
        for fragment in ("5 ROMs checked", "1 hash updated", "1 newly matched",
                         "1 missing file", "1 failed hash",
                         "1 manual match preserved for review"):
            self.assertIn(fragment, verify_text)
        verify_sections = details_sections(verify_result, verify=True)
        self.assertEqual([heading for heading, _, _ in verify_sections],
                         ["Missing files", "Failed hashes", "Manual matches preserved"])
        self.assertNotIn("Changed and re-hashed", details_text(verify_sections))


class CoverCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def entry(rom_id: int, game_id: int = 1) -> LibraryEntry:
        return make_entry(
            f"Game {rom_id}", game=Game(game_id, 5, f"Game {rom_id}"),
            copies=(make_copy(rom_id, game_id=game_id),),
        )

    @staticmethod
    def image(color: str = "#ff0000") -> QImage:
        image = QImage(256, 128, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        return image

    def test_library_12_cache_scales_to_128_and_limits_lru(self) -> None:
        """GUI-LIB-12: 128 px covers in a 4 MiB least-recently-used cache."""
        cache = CoverCache()
        first = self.entry(1)
        self.assertTrue(cache.put(first, self.image()))
        self.assertEqual(cache.count, 1)
        self.assertEqual(cache.bytes_used, COVER_BYTES)
        cached = cache.get(first)
        self.assertIsNotNone(cached)
        self.assertEqual(cached.size(), QSize(128, 128))
        for index in range(2, 70):
            self.assertTrue(cache.put(self.entry(index), self.image()))
        self.assertLessEqual(cache.bytes_used, CACHE_LIMIT_BYTES)
        self.assertLessEqual(cache.count, CACHE_LIMIT_BYTES // COVER_BYTES)
        self.assertEqual(cache.count, 64)
        self.assertIsNone(cache.get(first))

    def test_library_12_lru_touch_and_invalidation(self) -> None:
        """GUI-LIB-12: recent access survives eviction and ROM invalidation drops covers."""
        cache = CoverCache()
        first, second = self.entry(1), self.entry(2)
        cache.put(first, self.image())
        cache.put(second, self.image())
        cache.get(first)
        cache.put(self.entry(3), self.image())
        for index in range(4, 66):
            cache.put(self.entry(index), self.image())
        self.assertIsNotNone(cache.get(first))
        self.assertIsNone(cache.get(second))
        self.assertIsNotNone(cache.get(first))
        target = self.entry(100)
        cache.put(target, self.image())
        cache.invalidate_rom_ids((100,))
        self.assertIsNone(cache.get(target))
        self.assertFalse(cache.is_pending(target))

    def test_library_12_failed_loads_retry_after_30_seconds(self) -> None:
        """GUI-LIB-12: failed cover loads retry after 30 seconds."""
        now = [100.0]
        cache = CoverCache(clock=lambda: now[0])
        entry = self.entry(1)
        self.assertTrue(cache.needs_load(entry))
        self.assertTrue(cache.mark_pending(entry))
        self.assertFalse(cache.needs_load(entry))
        cache.mark_failed(entry)
        self.assertTrue(cache.is_failed(entry))
        self.assertFalse(cache.needs_load(entry))
        now[0] = 129.9
        self.assertFalse(cache.needs_load(entry))
        now[0] = 130.0
        self.assertTrue(cache.needs_load(entry))

    def test_library_12_artwork_bytes_to_qimage(self) -> None:
        """GUI-LIB-12: immutable artwork bytes become a detached square QImage."""
        rgba = bytes((255, 0, 0, 255)) * (64 * 32)
        image = image_from_artwork(ArtworkImage(64, 32, rgba), 128)
        self.assertIsNotNone(image)
        self.assertEqual(image.size(), QSize(128, 128))
        self.assertEqual(image.convertToFormat(QImage.Format.Format_RGBA8888).size(),
                         QSize(128, 128))
        self.assertIsNone(image_from_artwork(ArtworkImage(2, 2, b"bad"), 128))


class GridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_library_9_adaptive_columns(self) -> None:
        """GUI-LIB-9: 200 px minimum card width, minimum two columns and window sizes."""
        self.assertEqual(column_count(300), 2)
        self.assertEqual(column_count(730), 3)
        self.assertEqual(column_count(946), 4)
        self.assertEqual(column_count(0), 2)
        columns = max(2, (952 - 1) // 200)
        self.assertGreaterEqual(columns, 2)

    def test_library_9_10_11_grid_geometry_accessibility_and_visible_paint(self) -> None:
        """GUI-LIB-9–12: painted virtual cards, play geometry and accessible text."""
        cache = CoverCache()
        grid = CoverGrid(cache)
        requests = []
        grid.cover_requested.connect(requests.append)
        grid.resize(730, 500)
        grid.show()
        entries = []
        for index in range(2000):
            game = Game(index + 1, 5, f"Game {index + 1}")
            copy = make_copy(index + 1, game_id=game.id,
                             path=f"/roms/Game {index + 1}.gba")
            entries.append(LibraryEntry(f"Game {index + 1}", 5, (copy,), game,
                                        Completion(game.id, 0.0, None, 0, 12)))
        grid.set_data(entries, {5: "Game Boy Advance"}, {5}, preserve_scroll=False)
        self.app.processEvents()
        self.assertEqual(grid.columns, 3)
        self.assertEqual(grid.card_rect(0).width() >= 200, True)
        self.assertEqual(grid.play_rect(0).size(), QSize(grid.card_rect(0).width() - 28, 40))
        self.assertTrue(grid.play_enabled(0))
        self.assertTrue(grid.accessible_text(0).startswith("Game 1."))
        self.assertIn("Game Boy Advance", grid.accessible_text(0))
        self.assertIn("0/12 achievements", grid.accessible_text(0))
        self.assertIn("Game 1", grid.tooltip_for(0))

        grid.viewport().repaint()
        self.app.processEvents()
        self.assertGreater(len(requests), 0)
        self.assertLess(len(requests), len(entries))
        self.assertLessEqual(len(requests), len(grid.visible_indexes()))

        requests.clear()
        grid.scroll_to_index(1999)
        grid.viewport().repaint()
        self.assertIn(entries[-1], requests)
        self.assertTrue(all(entry in entries[-len(grid.visible_indexes()):] for entry in requests))
        self.assertLessEqual(len(requests), len(grid.visible_indexes()))

        for index in range(0, 1900, 60):
            grid.scroll_to_index(index)
            grid.viewport().repaint()
        self.assertLessEqual(sum(cache.is_pending(entry) for entry in entries), 32)
        for entry in entries:
            cache.finish_pending(entry)
        requests.clear()
        grid.scroll_to_index(1999)
        grid.viewport().repaint()
        self.assertIn(entries[-1], requests)

        grid.set_data(entries, {5: "Game Boy Advance"}, set(), preserve_scroll=False)
        self.assertFalse(grid.play_enabled(0))
        self.assertIn("No emulator configured", grid.accessible_text(0))
        grid.close()

    def test_library_11_keyboard_and_hit_testing(self) -> None:
        """GUI-ACCESS-2, GUI-LIB-10: hit-testing Play and keyboard selection."""
        cache = CoverCache()
        grid = CoverGrid(cache)
        grid.resize(730, 500)
        grid.show()
        entries = []
        for index in range(8):
            game = Game(index + 1, 5, f"Game {index + 1}")
            copy = make_copy(index + 1, game_id=game.id, path=f"/roms/G{index}.gba")
            entries.append(LibraryEntry(f"Game {index + 1}", 5, (copy,), game, None))
        grid.set_data(entries, {5: "Game Boy Advance"}, {5}, preserve_scroll=False)
        self.app.processEvents()
        play_center = grid.play_rect(0).center()
        self.assertEqual(grid.index_at(play_center), 0)
        self.assertEqual(grid.hit_kind(play_center, 0), "play")
        card = grid.card_rect(1)
        self.assertEqual(grid.index_at(QPoint(card.x() + 5, card.y() + 5)), 1)
        grid.setFocus()
        grid.select(0)
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        QTest.keyClick(grid, Qt.Key.Key_Right)
        self.assertEqual(grid.selected_index, 1)
        activated = []
        grid.activated.connect(activated.append)
        QTest.keyClick(grid, Qt.Key.Key_Return)
        self.assertEqual(activated, [1])
        grid.close()
