"""Library page display, filters, launch, context menu and cover tests."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLabel, QMessageBox

from trophytracker.artwork import ArtworkImage
from trophytracker.domain import EmulatorConfig
from trophytracker.errors import LaunchError, ValidationError
from trophytracker.ui_library import create_folders_dialog
from trophytracker.ui_library.states import CardState, LibraryFilter
from .support import LibraryGuiCase, pump


class PageDisplayTests(LibraryGuiCase):
    def test_library_1_6_9_header_count_columns_and_scroll(self) -> None:
        """GUI-LIB-1, GUI-LIB-6, GUI-LIB-9, GUI-ACCESS-1: header, 13 count and columns."""
        self.add_console(5, "Game Boy Advance")
        for index in range(13):
            self.add_copy(f"Game {index:02}.gba", 5, digest=f"{index:024x}")
        self.window.resize(1024, 720)
        self.window.show()
        self.load_library()
        pump(30)
        self.assertEqual(self.page.title_label.text(), "Library")
        self.assertEqual(self.page.count_label.text(), "13 local ROMs indexed")
        self.assertEqual(self.page.grid.columns, 3)
        self.assertEqual(self.page.search.width(), 200)
        self.assertEqual([chip.text() for chip in self.page.chips.values()],
                         ["All", "In progress", "Mastered", "No achievements", "With problems 13"])
        self.assertTrue(any("does not move" in widget.text()
                            for widget in self.page.findChildren(QLabel)))
        self.assertEqual([action.text() for action in self.page.scan_menu.actions()
                          if not action.isSeparator()],
                         ["Scan all folders", "Verify hashes", "Scan a ROM file"])
        verify_tooltip = self.page.verify_action.toolTip()
        self.assertIn("Recompute hashes", verify_tooltip)
        self.assertIn("current hasher", verify_tooltip)
        self.assertIn("re-match", verify_tooltip)

        self.window.resize(1240, 800)
        self.poll(lambda: self.page.grid.columns == 4, "Grid did not reach four columns")
        self.window.resize(1024, 720)
        self.poll(lambda: self.page.grid.columns == 3, "Grid did not return to three columns")

        # Same-account refresh preserves scroll position; a new account resets view state.
        pump(20)
        bar = self.page.grid.verticalScrollBar()
        bar.setValue(min(bar.maximum(), 120))
        self.assertGreater(bar.value(), 0, "Grid did not have scrollable content")
        saved = bar.value()
        self.page.refresh()
        self.poll(lambda: self.page._has_data and not self.window._dispatcher._pending,
                  "Refresh did not settle")
        pump(20)
        self.assertEqual(self.page.grid.verticalScrollBar().value(), saved)

    def test_library_1_8_empty_and_no_account_states(self) -> None:
        """GUI-LIB-1, GUI-LIB-8, GUI-STATE-1, GUI-ACCESS-2: explicit empty states."""
        self.load_library()
        self.assertEqual(self.page.count_label.text(), "No ROMs indexed yet")
        self.assertIn("No ROMs are indexed yet", self.page.empty_label.text())
        self.assertFalse(self.page.empty_action.isHidden())
        self.assertTrue(self.page.empty_action.isEnabled())
        with patch.object(self.window, "configure_emulator") as unused:
            unused.assert_not_called()
        # The Add a folder action opens the shared folder dialog.
        self.page.empty_action.click()
        self.poll(lambda: self.page._folders_dialog is not None)
        self.assertEqual(self.page._folders_dialog.windowTitle(), "ROM folders")
        self.page._folders_dialog.close()

        self.window._select_account(None)
        self.poll(lambda: self.window.display().account is None)
        self.assertEqual(self.page.count_label.text(), "No account selected")
        self.assertIn("Choose an account", self.page.empty_label.text())
        self.assertFalse(self.page.scan_button.isEnabled())
        self.assertFalse(self.page.folders_button.isEnabled())
        self.assertFalse(self.page.search.isEnabled())

    def test_library_6_7_8_search_status_system_and_account_reset(self) -> None:
        """GUI-LIB-6–8, GUI-LIB-20, LIB-24: filters, search, blocked exclusion, reset."""
        self.add_console(5, "Game Boy Advance")
        self.add_console(3, "Super Nintendo")
        g1 = self.add_game(1, 5, "Green Orbit")
        g2 = self.add_game(2, 5, "Finished Run")
        g3 = self.add_game(3, 3, "Mastered Quest")
        g4 = self.add_game(4, 5, "Blocked Title")
        self.add_copy("green.gba", 5, digest="abc1", game_id=1)
        self.add_copy("finished.gba", 5, digest="abc2", game_id=2)
        self.add_copy("mastered.sfc", 3, digest="abc3", game_id=3)
        self.add_copy("blocked.gba", 5, digest="abc4", game_id=4)
        self.add_copy("Blue_Comet [USA].gba", 5, digest="abc5")
        self.add_copy("snes/Star.sfc", 3, digest="abc6")
        self.add_completion(1, 3, 12)
        self.add_completion(2, 12, 12, award="beaten-softcore")
        self.add_completion(3, 12, 12, award="mastered")
        blocked = self.foundation.lists.blocked(self.alice.id)
        self.foundation.lists.add(self.alice.id, blocked.id, 4)
        self.load_library()
        # Blocked matched game is hidden; five eligible copies remain.
        self.assertEqual(self.page.count_label.text(), "5 local ROMs indexed")
        titles = [entry.title for entry in self.page.grid.entries]
        self.assertEqual(titles, ["Blue Comet", "Finished Run", "Green Orbit",
                                  "Mastered Quest", "Star"])
        items = [self.page.system_combo.itemText(i)
                 for i in range(self.page.system_combo.count())]
        self.assertEqual(items, ["All systems", "Game Boy Advance", "Super Nintendo"])

        self.page.chips[LibraryFilter.IN_PROGRESS].click()
        self.poll(lambda: [entry.title for entry in self.page.grid.entries] == ["Green Orbit"])
        # A 12/12 completed game is not in progress; mastered is separate.
        self.page.chips[LibraryFilter.MASTERED].click()
        self.poll(lambda: [entry.title for entry in self.page.grid.entries]
                  == ["Mastered Quest"])
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: [entry.title for entry in self.page.grid.entries]
                  == ["Blue Comet", "Star"])
        self.page.chips[LibraryFilter.ALL].click()
        self.poll(lambda: len(self.page.grid.entries) == 5)

        self.page.system_combo.setCurrentIndex(self.page.system_combo.findData(3))
        self.poll(lambda: [entry.title for entry in self.page.grid.entries]
                  == ["Mastered Quest", "Star"])
        self.page.system_combo.setCurrentIndex(0)
        self.poll(lambda: len(self.page.grid.entries) == 5)
        self.page.search.setText("Blue_Comet")
        self.poll(lambda: [entry.title for entry in self.page.grid.entries]
                  == ["Blue Comet"])
        self.page.search.setText("Comet")
        self.poll(lambda: [entry.title for entry in self.page.grid.entries]
                  == ["Blue Comet"])

        # Different account resets search, status and system filters.
        self.window._select_account(self.bob.id)
        self.poll(lambda: self.window.display().account is not None
                  and self.window.display().account.id == self.bob.id)
        self.assertEqual(self.page.search.text(), "")
        self.assertTrue(self.page.chips[LibraryFilter.ALL].isChecked())
        self.assertIsNone(self.page.system_combo.currentData())
        self.window._select_account(self.alice.id)
        self.poll(lambda: self.window.display().account is not None
                  and self.window.display().account.id == self.alice.id)
        self.load_library_for(self.alice.id)
        self.poll(lambda: len(self.page.grid.entries) == 5)

    def test_library_8_no_problems_message(self) -> None:
        """GUI-LIB-8, PLAN-LOOK-4, PLAN-LOOK-8: With problems says when there are none."""
        self.add_console(5, "Game Boy Advance")
        self.add_game(1, 5, "Matched Game")
        self.add_copy("only.gba", 5, digest="aa", game_id=1)
        self.add_completion(1, 0, 12)
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: self.page.empty_message.title.text() == "No problems found")
        self.assertTrue(self.page.hint_panel.isHidden())
        self.assertEqual(self.page.count_label.text(), "1 local ROM indexed")
        self.page.clear_filters_button.click()
        self.poll(lambda: len(self.page.grid.entries) == 1)
        self.assertTrue(self.page.chips[LibraryFilter.ALL].isChecked())

    def test_library_9_12_cover_requests_only_painted_and_retry_after_30s(self) -> None:
        """GUI-LIB-12: painted cards request covers and failures retry after 30 seconds."""
        self.add_console(5, "Game Boy Advance")
        for index in range(30):
            self.add_copy(f"Game {index:02}.gba", 5, digest=f"{index:024x}")
        now = [1000.0]
        self.page._covers.clock = lambda: now[0]
        calls = []

        def load_hook(request, token):
            if request.kind == "rom":
                calls.append(request)
                if len(calls) == 1:
                    return None
            if request.kind == "rom":
                rgba = bytes((10, 200, 30, 255)) * (128 * 128)
                return ArtworkImage(128, 128, rgba)
            return None

        self.artwork.load_hook = load_hook
        self.window.resize(1024, 720)
        self.window.show()
        self.load_library()
        self.poll(lambda: len(calls) >= 1)
        request = calls[0]
        self.assertEqual(request.kind, "rom")
        self.assertEqual(request.size, 128)
        self.assertLess(len(calls), 30)
        self.poll(lambda: self.page._covers.count >= 1)
        self.poll(lambda: self.window._dispatcher.idle)
        first_count = len(calls)
        self.page.grid.viewport().repaint()
        pump(20)
        self.assertEqual(len(calls), first_count, "Failed cover retried before 30 seconds")
        now[0] += 31.0
        self.page.grid.viewport().repaint()
        self.poll(lambda: len(calls) > first_count, "Cover was not retried after 30 seconds")

    def test_library_12_13_17_unchosen_cover_and_choose_cover(self) -> None:
        """GUI-LIB-12, GUI-LIB-13, GUI-LIB-17: chosen cover publication and failure."""
        self.add_console(5, "Game Boy Advance")
        copy = self.add_copy("Lonely.gba", 5, digest="deadbeef")
        self.load_library()
        index = 0
        menu = self.page.build_context_menu(index)
        self.assertEqual([a.text() for a in menu.actions()],
                         ["Play", "Match to game", "Choose cover", "Configure emulator",
                          "", "Remove from Library"])
        self.assertFalse(menu.actions()[0].isEnabled())
        bad = self.root / "not-image.png"
        bad.write_bytes(b"definitely not an image")

        def invalid_cover(account_id, rom_id, source, token):
            self.assertEqual(account_id, self.alice.id)
            self.assertEqual(rom_id, copy.id)
            raise ValidationError("The file could not be read as an image.")

        self.artwork.choose_hook = invalid_cover
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(bad), "")):
            with patch.object(QMessageBox, "warning") as warning:
                self.page._choose_cover(self.page.grid.entries[0])
                self.poll(lambda: warning.called)
                self.assertIn("could not be read as an image", warning.call_args.args[2])
        self.assertEqual(self.page.grid.entries[0].game, None)

        self.artwork.choose_calls.clear()
        good = self.root / "cover.png"
        good.write_bytes(b"png")
        self.artwork.choose_hook = None
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(good), "")):
            self.page._choose_cover(self.page.grid.entries[0])
            self.poll(lambda: len(self.artwork.choose_calls) == 1)
        self.assertEqual(self.artwork.choose_calls[0], (self.alice.id, copy.id, good))
        self.poll(lambda: copy.id in self.artwork.invalidated)


class CardProblemTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        for console_id, name in ((5, "Game Boy Advance"), (12, "PlayStation"), (7, "NES")):
            self.add_console(console_id, name)
            self.configure_emulator(console_id)

    def index(self, title: str) -> int:
        return [entry.title for entry in self.page.grid.entries].index(title)

    def test_look_4_disconnected_folder_keeps_games_without_play(self) -> None:
        """PLAN-LOOK-4, PLAN-LOOK-8: Alice's PlayStation drive is disconnected, then returns."""
        self.add_game(1, 12, "Midnight Tram")
        self.add_game(2, 5, "Orbit")
        drive = self.root / "roms" / "drive"
        copy = self.add_copy("drive/Midnight Tram.chd", 12, digest="a1", game_id=1)
        self.foundation.roms.save_folder(self.alice.id, drive, 12)
        self.add_copy("Orbit.gba", 5, digest="a2", game_id=2)
        away = self.root / "away"
        drive.rename(away)
        self.load_library()
        grid = self.page.grid
        self.assertEqual([entry.title for entry in grid.entries], ["Midnight Tram", "Orbit"])
        self.assertEqual([grid.state(0), grid.state(1)], [CardState.FOLDER_UNAVAILABLE, CardState.READY])
        self.assertIn("Folder unavailable", grid.accessible_text(0))
        self.assertEqual([grid.action_text(0), grid.action_text(1)], ["How to fix", "Play"])
        self.assertFalse(self.page.build_context_menu(0).actions()[0].isEnabled())
        self.assertEqual(self.page.chips[LibraryFilter.PROBLEMS].text(), "With problems 1")

        # An empty mount folder is a disconnected drive too.
        drive.mkdir()
        self.page.refresh()
        self.poll(lambda: not self.window._dispatcher._pending)
        self.assertEqual(grid.state(0), CardState.FOLDER_UNAVAILABLE)
        drive.rmdir()

        grid.select(0)
        grid.setFocus()
        QTest.keyClick(grid, Qt.Key.Key_Space)
        dialog = self.page._help_dialog
        self.assertEqual(dialog.message.title.text(), "Folder unavailable")
        self.assertIn(str(drive), dialog.message.body.text())
        self.assertIn("1 game from it stays in your library", dialog.message.body.text())
        self.assertEqual(dialog.detail.toolTip(), str(copy.path))
        self.assertEqual(self.launch.play_game_calls, [])
        away.rename(drive)
        dialog.buttons["Check again"].click()
        self.poll(lambda: grid.state(0) is CardState.READY)
        self.assertEqual(grid.action_text(0), "Play")
        self.assertEqual(self.page.chips[LibraryFilter.PROBLEMS].text(), "With problems")

    def test_look_4_unrecognized_and_without_achievements(self) -> None:
        """PLAN-LOOK-4: another version of a known title is a problem; an unknown title plays."""
        self.add_game(1, 5, "Tidal Creatures | Tidal Beasts")
        self.foundation.catalog.replace_hashes(1, ("known",), datetime.now(UTC))
        self.add_copy("Tidal Beasts (Europe).gba", 5, digest="b1")
        self.add_copy("Homemade Demo.gba", 5, digest="b2")
        self.add_copy("Not Fetched.nes", 7, digest="b3")
        self.add_copy("No Hash.gba", 5)
        self.load_library()
        grid = self.page.grid
        states = {entry.title: grid.state(index) for index, entry in enumerate(grid.entries)}
        self.assertEqual(states, {
            "Homemade Demo": CardState.NO_ACHIEVEMENTS, "No Hash": CardState.UNRECOGNIZED,
            "Not Fetched": CardState.UNRECOGNIZED, "Tidal Beasts": CardState.UNRECOGNIZED,
        })
        demo = self.index("Homemade Demo")
        self.assertEqual(grid.action_text(demo), "Play")
        self.assertIn("No achievements found", grid.accessible_text(demo))
        for title, expected in (("Tidal Beasts", ["Match to game", "Play anyway"]),
                                ("Not Fetched", ["Fetch catalog hashes", "Match to game", "Play anyway"]),
                                ("No Hash", ["Verify hashes", "Match to game", "Play anyway"])):
            with self.subTest(title):
                self.page._show_help(self.index(title))
                self.assertEqual(list(self.page._help_dialog.buttons), expected)
                self.page._help_dialog.reject()
        self.page._show_help(self.index("Tidal Beasts"))
        self.page._help_dialog.buttons["Play anyway"].click()
        self.poll(lambda: len(self.launch.play_copy_calls) == 1)

        self.page.chips[LibraryFilter.NO_ACHIEVEMENTS].click()
        self.poll(lambda: [entry.title for entry in grid.entries] == ["Homemade Demo"])
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: len(grid.entries) == 3)
        self.page.search.setText("tidal")
        self.poll(lambda: [entry.title for entry in grid.entries] == ["Tidal Beasts"])


class PlayAndContextTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_console(5, "Game Boy Advance")
        self.add_game(1, 5, "Orbit")
        self.manual = False

    def test_library_10_11_13_14_play_disabled_and_configure_flow(self) -> None:
        """GUI-LIB-10, GUI-LIB-11, GUI-LIB-13, GUI-LIB-14: Play disabled and config prompt."""
        copy = self.add_copy("Orbit.gba", 5, digest="11", game_id=1)
        self.load_library()
        self.assertEqual(self.page.grid.entries[0].title, "Orbit")
        self.assertIn("No emulator configured", self.page.grid.accessible_text(0))
        self.assertFalse(self.page.grid.play_enabled(0))
        menu = self.page.build_context_menu(0)
        labels = [action.text() for action in menu.actions()]
        self.assertEqual(labels, ["Play", "View achievements", "Change match", "Configure emulator", "",
                                  "Remove from Library"])
        self.assertFalse(menu.actions()[0].isEnabled())
        self.assertTrue(menu.actions()[3].isEnabled())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes) as question:
            self.page._play_index(0)
            self.poll(lambda: question.called)
            self.assertIn("Game Boy Advance", question.call_args.args[2])
            self.assertIn("Configure", question.call_args.args[2])
        self.poll(lambda: self.settings_page.selected_console == 5)
        self.assertEqual(self.window._destination, "settings")
        self.assertEqual(self.launch.play_game_calls, [])

    def test_library_13_play_missing_file_removal_question(self) -> None:
        """GUI-LIB-13, GUI-DLG-2: missing file asks to remove the index entry only."""
        copy = self.add_copy("Lost.gba", 5, digest="22", game_id=1)
        self.configure_emulator(5)
        copy.path.unlink()
        self.load_library()
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as question:
            self.page._play_index(0)
            self.poll(lambda: question.called)
            message = question.call_args.args[2]
            self.assertIn("Orbit", message)
            self.assertIn(str(copy.path), message)
            self.assertIn("Remove this entry", message)
        pump(30)
        self.assertEqual(len(self.foundation.roms.copies(self.alice.id)), 1)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes) as question:
            self.page._play_index(0)
            self.poll(lambda: question.called)
        self.poll(lambda: len(self.foundation.roms.copies(self.alice.id)) == 0)
        self.assertEqual(self.launch.play_game_calls, [])

    def test_library_13_launch_matched_unmatched_and_failure(self) -> None:
        """GUI-LIB-13, GUI-LIB-14: guarded launch, copy selection and launch failure."""
        self.configure_emulator(5)
        matched = self.add_copy("Orbit.gba", 5, digest="33", game_id=1)
        unmatched = self.add_copy("Other.gba", 5, digest="44")
        self.load_library()
        entries = self.page.grid.entries
        self.assertEqual([entry.title for entry in entries], ["Orbit", "Other"])
        self.page._play_index(0)
        self.poll(lambda: self.launch.play_game_calls == [(self.alice.id, 1)])
        self.page._play_index(1)
        self.poll(lambda: self.launch.play_copy_calls == [(self.alice.id, unmatched.id)])

        def fail_launch(kind, account_id, identifier):
            raise LaunchError("Could not start the test emulator.")

        self.launch.play_hook = fail_launch
        with patch.object(QMessageBox, "warning") as warning:
            self.page._play_index(0)
            self.poll(lambda: warning.called)
            self.assertIn("Could not start the test emulator", warning.call_args.args[2])

    def test_library_14_remove_from_library_leaves_files_and_only_card_copies(self) -> None:
        """GUI-LIB-14 errata: remove matched card copies and single unmatched copy, files stay."""
        first = self.add_copy("Orbit A.gba", 5, digest="55", game_id=1)
        second = self.add_copy("Orbit B.gba", 5, digest="56", game_id=1)
        unmatched_a = self.add_copy("Extra A.gba", 5, digest="57")
        unmatched_b = self.add_copy("Extra B.gba", 5, digest="58")
        self.load_library()
        entries = self.page.grid.entries
        orbit_index = next(i for i, entry in enumerate(entries) if entry.title == "Orbit")
        menu = self.page.build_context_menu(orbit_index)
        remove = next(action for action in menu.actions() if action.text() == "Remove from Library")
        remove.trigger()
        self.poll(lambda: len(self.foundation.roms.copies(self.alice.id)) == 2)
        self.assertTrue(first.path.exists() and second.path.exists())
        remaining_ids = {copy.id for copy in self.foundation.roms.copies(self.alice.id)}
        self.assertEqual(remaining_ids, {unmatched_a.id, unmatched_b.id})
        self.poll(lambda: len(self.page.grid.entries) == 2)
        extra_index = next(i for i, entry in enumerate(self.page.grid.entries)
                           if "Extra A" in entry.title)
        menu2 = self.page.build_context_menu(extra_index)
        remove2 = next(action for action in menu2.actions()
                       if action.text() == "Remove from Library")
        remove2.trigger()
        self.poll(lambda: len(self.foundation.roms.copies(self.alice.id)) == 1)
        self.assertTrue(unmatched_a.path.exists())
        self.assertEqual(self.foundation.roms.copies(self.alice.id)[0].id, unmatched_b.id)

    def test_library_15_match_same_game_noop_and_no_games_information(self) -> None:
        """GUI-LIB-15: matching same game is a no-op; missing catalog games explains sync."""
        self.add_console(3, "Super Nintendo")
        orbit_copy = self.add_copy("Orbit.gba", 5, digest="66", game_id=1)
        snes = self.add_copy("Other.sfc", 3, digest="67")
        self.load_library()
        entries = self.page.grid.entries
        orbit_index = next(i for i, entry in enumerate(entries) if entry.title == "Orbit")
        other_index = next(i for i, entry in enumerate(entries) if entry.title == "Other")

        with patch.object(QMessageBox, "information") as information:
            menu = self.page.build_context_menu(other_index)
            next(a for a in menu.actions() if a.text() == "Match to game").trigger()
            self.poll(lambda: information.called)
            self.assertIn("game list in Settings", information.call_args.args[2])
            self.assertIn("Super Nintendo", information.call_args.args[2])
            self.assertEqual(self.page.grid.entries[other_index].game, None)
        self.assertIsNone(self.page._match_dialog)

        with patch.object(self.foundation.roms, "set_match",
                          wraps=self.foundation.roms.set_match) as set_match:
            menu2 = self.page.build_context_menu(orbit_index)
            next(a for a in menu2.actions() if a.text() == "Change match").trigger()
            self.poll(lambda: self.page._match_dialog is not None)
            dialog = self.page._match_dialog
            self.assertEqual(dialog.selected_game.id, 1)
            dialog.match_button.click()
            self.poll(lambda: self.page._match_dialog is None)
            pump(30)
            self.assertEqual(set_match.call_count, 0)
        self.assertFalse(self.foundation.roms.copy(self.alice.id, orbit_copy.id).manual)

    def test_library_15_match_picker_search_suggestion_and_confirm(self) -> None:
        """GUI-LIB-15, GUI-LIB-26, GUI-DLG-2, GUI-DLG-4: picker layout, filter and manual store."""
        self.add_game(1, 5, "Alpha")
        self.add_game(2, 5, "Green Orbit")
        self.add_game(3, 5, "Zeta")
        copy = self.add_copy("Green_Orbit (Rev 2).gba", 5, digest="77")
        self.load_library()
        menu = self.page.build_context_menu(0)
        next(a for a in menu.actions() if a.text() == "Match to game").trigger()
        self.poll(lambda: self.page._match_dialog is not None)
        dialog = self.page._match_dialog
        self.assertEqual(dialog.windowTitle(), "Match to Game")
        self.assertEqual((dialog.width(), dialog.height()), (420, 480))
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("Green_Orbit (Rev 2).gba" in text and
                            "Game Boy Advance" in text for text in labels))
        titles = [dialog.results.item(i).text() for i in range(dialog.results.count())]
        self.assertEqual(titles, ["Alpha", "Green Orbit", "Zeta"])
        self.assertEqual(dialog.selected_game.title, "Green Orbit")
        self.assertEqual(dialog.results.currentRow(), 1)
        self.assertFalse(dialog.suggestion.isHidden())
        self.assertIn("Green Orbit", dialog.suggestion.text())

        dialog.search.setText("zeta")
        self.poll(lambda: dialog.results.count() == 1)
        dialog.results.setCurrentRow(0)
        self.assertIsNotNone(dialog.selected_game)
        self.assertEqual(dialog.selected_game.title, "Zeta")
        dialog.search.setText("no-such")
        self.poll(lambda: dialog.results.count() == 0)
        self.assertIsNone(dialog.selected_game)
        self.assertFalse(dialog.match_button.isEnabled())
        dialog.search.setText("")
        self.poll(lambda: dialog.results.count() == 3)
        self.assertEqual(dialog.selected_game.title, "Green Orbit")
        dialog.match_button.click()
        self.poll(lambda: self.foundation.roms.copy(self.alice.id, copy.id).game_id == 2)
        stored = self.foundation.roms.copy(self.alice.id, copy.id)
        self.assertTrue(stored.manual)
        self.poll(lambda: copy.id in self.artwork.invalidated)
        self.poll(lambda: (self.page.grid.entries
                           and self.page.grid.entries[0].game is not None
                           and self.page.grid.entries[0].game.id == 2),
                  "Matched entry did not refresh")
        self.assertEqual(self.page.grid.entries[0].title, "Green Orbit")
        self.assertEqual(self.page.grid.entries[0].game.id, 2)

    def test_library_15_multiple_copies_asks_which_copy(self) -> None:
        """GUI-LIB-15: Change match asks which file when a game has several copies."""
        self.add_game(2, 5, "Other Title")
        first = self.add_copy("First.gba", 5, digest="78", game_id=1)
        second = self.add_copy("Second.gba", 5, digest="79", game_id=1)
        self.load_library()
        menu = self.page.build_context_menu(0)
        with patch.object(QInputDialog, "getItem", return_value=("", False)) as choose:
            next(a for a in menu.actions() if a.text() == "Change match").trigger()
            self.poll(lambda: choose.called)
            self.assertEqual(choose.call_args.args[3], ["First.gba", "Second.gba"])
        self.assertIsNone(self.page._match_dialog)

        menu2 = self.page.build_context_menu(0)
        with patch.object(QInputDialog, "getItem", return_value=("Second.gba", True)):
            next(a for a in menu2.actions() if a.text() == "Change match").trigger()
            self.poll(lambda: self.page._match_dialog is not None)
        dialog = self.page._match_dialog
        self.assertEqual([dialog.results.item(i).text()
                          for i in range(dialog.results.count())], ["Orbit", "Other Title"])
        dialog.results.setCurrentRow(1)
        dialog.match_button.click()
        self.poll(lambda: self.foundation.roms.copy(self.alice.id, second.id).game_id == 2)
        self.assertEqual(self.foundation.roms.copy(self.alice.id, first.id).game_id, 1)
        self.assertTrue(self.foundation.roms.copy(self.alice.id, second.id).manual)

    def test_library_12_13_14_mouse_activation_and_play_hit_test(self) -> None:
        """GUI-ACCESS-2, GUI-LIB-13, PLAN-GAME-1: Play and detail have separate targets."""
        self.add_copy("Orbit.gba", 5, digest="80", game_id=1)
        self.configure_emulator(5)
        self.window.resize(1024, 720)
        self.window.show()
        self.load_library()
        pump(30)
        play = self.page.grid.play_rect(0)
        QTest.mouseClick(self.page.grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=play.center())
        self.poll(lambda: self.launch.play_game_calls == [(self.alice.id, 1)])
        self.launch.play_game_calls.clear()
        card = self.page.grid.card_rect(0)
        from trophytracker.ui_shell.ports import GameRoute
        with patch.object(self.window, "open_game") as open_game:
            QTest.mouseClick(self.page.grid.viewport(), Qt.MouseButton.LeftButton,
                             pos=QPoint(card.x() + 20, card.y() + 20))
        open_game.assert_called_once_with(GameRoute(1))
        self.assertEqual(self.launch.play_game_calls, [])

    def test_library_17_choose_cover_uses_image_filter(self) -> None:
        """GUI-LIB-17, GUI-DLG-1: Choose cover uses the required image filter."""
        copy = self.add_copy("Cover.gba", 5, digest="81")
        self.load_library()
        menu = self.page.build_context_menu(0)
        self.assertEqual([a.text() for a in menu.actions()],
                         ["Play", "Match to game", "Choose cover", "Configure emulator",
                          "", "Remove from Library"])
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")) as picker:
            next(a for a in menu.actions() if a.text() == "Choose cover").trigger()
            self.assertTrue(picker.called)
            filter_text = picker.call_args.args[3]
            for suffix in ("*.png", "*.jpg", "*.jpeg", "*.bmp", "*.gif"):
                self.assertIn(suffix, filter_text)
        self.assertEqual(self.artwork.choose_calls, [])
