"""Library scan, verification, matching recovery and hash-fetch job tests."""
from __future__ import annotations

from datetime import UTC, datetime
from threading import Event
import time
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from trophytracker.errors import Cancelled, TrackerError
from trophytracker.jobs import JobProgress
from trophytracker.library import ScanIssue, ScanResult
from trophytracker.sync import SyncSummary
from trophytracker.ui_library.states import LibraryFilter
from .support import LibraryGuiCase, pump


class ScanAndVerifyTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_console(5, "Game Boy Advance")
        self.roms_dir = self.root / "roms"
        self.roms_dir.mkdir(parents=True, exist_ok=True)

    def add_folder(self) -> None:
        self.foundation.roms.save_folder(self.alice.id, self.roms_dir, 5)

    def test_library_3_4_5_scan_all_no_folders_and_summary_details(self) -> None:
        """GUI-LIB-2, GUI-LIB-3–5, GUI-LIB-19, GUI-DLG-2: scan summary and details."""
        self.load_library()
        with patch.object(QMessageBox, "information") as information:
            self.page.scan_all_action.trigger()
            self.poll(lambda: information.called)
            self.assertIn("No ROM folders", information.call_args.args[2])
            self.assertIn("Add a folder", information.call_args.args[2])
            self.poll(lambda: self.page._folders_dialog is not None)
        self.page._folders_dialog.close()
        self.assertEqual(self.library.scan_calls, [])

        self.add_folder()
        result = ScanResult(
            checked=8, added=4, unmatched=2, unchanged=2, changed=1, matched=1,
            issues=(
                ScanIssue("ambiguous", self.root / "Ambiguous.iso"),
                ScanIssue("unrecognized", self.root / "Unknown.xyz"),
                ScanIssue("unreadable", self.root / "Unreadable.gba"),
                ScanIssue("changed", self.root / "Changed.gba"),
                ScanIssue("manual_preserved", self.root / "Manual.gba"),
            ),
            invalidated_rom_ids=(42,),
        )
        self.library.scan_hook = lambda ctx, folder_id: result
        self.page.scan_all_action.trigger()
        self.poll(lambda: self.page.summary_label.text() != "")
        summary = self.page.summary_label.text()
        for fragment in ("4 new ROMs", "2 available but unmatched", "2 already known",
                         "1 ambiguous", "1 unsupported or unrecognized",
                         "1 file could not be read", "1 changed file re-hashed",
                         "1 manual match preserved"):
            self.assertIn(fragment, summary)
        self.assertNotIn("folder could not be scanned", summary)
        self.assertEqual(self.page.status_label.text(), "Scan complete.")
        self.assertIn(42, self.artwork.invalidated)
        self.assertFalse(self.page.details_button.isHidden())
        self.page.details_button.click()
        self.poll(lambda: self.page._details_dialog is not None)
        dialog = self.page._details_dialog
        self.assertEqual(dialog.windowTitle(), "Scan details")
        from PySide6.QtWidgets import QTextBrowser
        browser = dialog.findChild(QTextBrowser)
        text = browser.toPlainText()
        for expected in ("Ambiguous", "add the console folder", "Ambiguous.iso",
                         "Unsupported or unrecognized", "Unknown.xyz",
                         "Could not be read", "Unreadable.gba",
                         "Changed and re-hashed", "Changed.gba",
                         "Manual matches preserved", "Manual.gba"):
            self.assertIn(expected, text)
        self.assertNotIn("Folders that could not be scanned", text)
        dialog.close()

    def test_library_5_verify_empty_summary_details_and_failures(self) -> None:
        """GUI-LIB-5, GUI-LIB-12, GUI-LIB-19: verification summaries, details and warnings."""
        self.add_folder()
        self.load_library()
        with patch.object(QMessageBox, "information") as information:
            self.page.verify_action.trigger()
            self.poll(lambda: information.called)
            self.assertIn("nothing to re-hash", information.call_args.args[2].casefold())
        self.assertEqual(self.library.verify_calls, 0)

        self.add_copy("Present.gba", 5, digest="aa")
        result = ScanResult(
            checked=2, added=0, unmatched=0, unchanged=1, changed=1, matched=1,
            issues=(
                ScanIssue("missing", self.root / "Missing.gba"),
                ScanIssue("unreadable", self.root / "Failed.gba"),
                ScanIssue("manual_preserved", self.root / "Manual.gba"),
            ),
        )
        self.library.verify_hook = lambda ctx: result
        self.page.verify_action.trigger()
        self.poll(lambda: "Verification complete" in self.page.summary_label.text())
        self.poll(lambda: self.foundation.jobs.active() is None
                  and self.page.scan_button.isEnabled()
                  and self.window._dispatcher.idle)
        summary = self.page.summary_label.text()
        for fragment in ("2 ROMs checked", "1 hash updated", "1 newly matched",
                         "1 missing file", "1 failed hash",
                         "1 manual match preserved for review"):
            self.assertIn(fragment, summary)
        self.page.details_button.click()
        self.poll(lambda: self.page._details_dialog is not None)
        from PySide6.QtWidgets import QTextBrowser
        text = self.page._details_dialog.findChild(QTextBrowser).toPlainText()
        for expected in ("Missing files", "Missing.gba", "Failed hashes", "Failed.gba",
                         "Manual matches preserved", "Manual.gba"):
            self.assertIn(expected, text)
        self.assertNotIn("Changed and re-hashed", text)
        self.page._details_dialog.close()

        def verify_failure(ctx):
            raise TrackerError("verify exploded")

        self.library.verify_hook = verify_failure
        with patch.object(QMessageBox, "warning") as warning:
            self.page.verify_action.trigger()
            self.poll(lambda: warning.called)
            self.assertIn("verify exploded", warning.call_args.args[2])
        self.assertEqual(self.page.status_label.text(), "Verification failed.")
        self.scan_failure_start = self.page.scan_button.isEnabled()
        self.assertTrue(self.scan_failure_start)
        self.poll(lambda: self.page.scan_button.isEnabled()
                  and self.window._dispatcher.idle)

        def scan_failure(ctx, folder_id):
            raise TrackerError("scan exploded")

        self.library.scan_hook = scan_failure
        with patch.object(QMessageBox, "warning") as warning:
            self.page.scan_all_action.trigger()
            self.poll(lambda: warning.called)
            self.assertIn("scan exploded", warning.call_args.args[2])
        self.assertEqual(self.page.status_label.text(), "Scan failed.")
        self.assertTrue(self.page.scan_button.isEnabled())

    def test_library_3_scan_progress_cancel_and_partial_work(self) -> None:
        """GUI-LIB-3, GUI-STATE-4, GUI-LIB-6: live progress, cancel and kept units."""
        self.add_folder()
        self.load_library()
        started = Event()

        def scan_hook(ctx, folder_id):
            ctx.report(JobProgress("Scanning", 2, None, "/roms/partial.gba"))
            started.set()
            ctx.token.wait(3)
            raise AssertionError("The scan was never cancelled")

        self.library.scan_hook = scan_hook
        self.page.scan_all_action.trigger()
        self.poll(started.is_set)
        self.poll(lambda: "2 discovered" in self.page.status_label.text()
                  and "/roms/partial.gba" in self.page.status_label.text())
        self.assertFalse(self.page.cancel_button.isHidden())
        self.assertTrue(self.page.cancel_button.isEnabled())
        self.assertFalse(self.page.scan_button.isEnabled())
        with patch.object(QMessageBox, "warning") as warning:
            self.page.cancel_button.click()
            self.assertFalse(self.page.cancel_button.isEnabled())
            self.assertIn("Cancelling", self.page.status_label.text())
            self.assertIn("kept", self.page.status_label.text())
            self.poll(lambda: "Scan cancelled" in self.page.status_label.text())
            self.assertIn("kept", self.page.status_label.text())
            self.assertFalse(warning.called)
        self.assertTrue(self.page.scan_button.isEnabled())
        self.assertTrue(self.page.cancel_button.isHidden())

    def test_library_3_scan_busy_warning_names_running_job(self) -> None:
        """GUI-STATE-4, GUI-LIB-3, GUI-LIB-16: one application job slot."""
        self.add_folder()
        self.load_library()
        release = Event()
        self.addCleanup(release.set)
        self.foundation.jobs.start("Sync Everything", self.alice.id,
                                   lambda ctx: release.wait())
        with patch.object(QMessageBox, "warning") as warning:
            self.page.scan_all_action.trigger()
            self.poll(lambda: warning.called)
            self.assertIn("Sync Everything", warning.call_args.args[2])
        self.assertEqual(self.library.scan_calls, [])
        release.set()
        self.assertTrue(self.foundation.jobs.wait_idle(1))

    def test_library_2_scan_file_action_chooses_console_then_file(self) -> None:
        """GUI-LIB-2 errata, README: single-file scan goes straight to console picker."""
        self.load_library()
        target = self.root / "Loose.gba"
        target.write_bytes(b"rom")
        with patch.object(QInputDialog, "getItem",
                          return_value=("Game Boy Advance", True)), \
                patch.object(QFileDialog, "getOpenFileName",
                             return_value=(str(target), "")):
            self.page.scan_file_action.trigger()
            self.poll(lambda: self.library.scan_file_calls == [(target, 5)])
        self.poll(lambda: self.foundation.jobs.active() is None
                  and self.page.scan_button.isEnabled())
        with patch.object(QInputDialog, "getItem", return_value=("", False)), \
                patch.object(QFileDialog, "getOpenFileName") as picker:
            self.page.scan_file_action.trigger()
            pump(30)
            self.assertFalse(picker.called)
        self.assertEqual(len(self.library.scan_file_calls), 1)


class AutomaticMatchTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_console(5, "Game Boy Advance")
        self.add_game(1, 5, "Manual Target")
        self.add_game(2, 5, "Alpha Title")
        self.add_game(3, 5, "Zeta Title")

    def test_library_16_use_automatic_match_manual_copies_only_and_sorted_titles(self) -> None:
        """GUI-LIB-16 errata, GUI-LIB-4: automatic match checks only manual copies."""
        first = self.add_copy("A.gba", 5, digest="aa", game_id=1, manual=True)
        second = self.add_copy("B.gba", 5, digest="bb", game_id=1, manual=True)
        third = self.add_copy("C.gba", 5, digest="cc", game_id=1)
        self.load_library()
        self.assertEqual(self.page.grid.entries[0].title, "Manual Target")
        menu = self.page.build_context_menu(0)
        self.assertIn("Use automatic match", [action.text() for action in menu.actions()])
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def auto_hook(ctx, rom_ids):
            started.set()
            release.wait()
            ctx.token.check()
            self.foundation.roms.set_match(self.alice.id, first.id, 2, manual=False)
            self.foundation.roms.set_match(self.alice.id, second.id, 3, manual=False)
            return ScanResult(2, 0, 0, 0, 0, 2, (), (first.id, second.id))

        self.library.automatic_hook = auto_hook
        action = next(a for a in menu.actions() if a.text() == "Use automatic match")
        action.trigger()
        self.poll(started.is_set)
        self.assertTrue(self.page.cancel_button.isHidden())
        self.assertFalse(self.page.scan_button.isEnabled())
        self.assertIn("Checking the file's hash", self.page.status_label.text())
        self.assertEqual(self.library.automatic_calls, [(first.id, second.id)])
        release.set()
        self.poll(lambda: "Alpha Title" in self.page.status_label.text()
                  and "Zeta Title" in self.page.status_label.text())
        status = self.page.status_label.text()
        self.assertLess(status.index("Alpha Title"), status.index("Zeta Title"))
        self.assertTrue(self.page.scan_button.isEnabled())
        self.assertIn(first.id, self.artwork.invalidated)
        self.assertIn(second.id, self.artwork.invalidated)
        self.assertEqual(self.foundation.roms.copy(self.alice.id, third.id).game_id, 1)
        self.assertFalse(self.foundation.roms.copy(self.alice.id, first.id).manual)

    def test_library_16_unmatched_result_reports_moved_to_unmatched(self) -> None:
        """GUI-LIB-16, LIB-27: unresolved hash reports no match and Unmatched."""
        self.foundation.catalog.replace_hashes(1, ("deadbeef",), datetime.now(UTC))
        copy = self.add_copy("A.gba", 5, digest="aa", game_id=1, manual=True)
        self.load_library()
        menu = self.page.build_context_menu(0)

        def auto_hook(ctx, rom_ids):
            self.foundation.roms.set_match(self.alice.id, copy.id, None, manual=False)
            return ScanResult(1, 0, 0, 0, 0, 0, (), (copy.id,))

        self.library.automatic_hook = auto_hook
        next(a for a in menu.actions() if a.text() == "Use automatic match").trigger()
        self.poll(lambda: "no catalog match" in self.page.status_label.text())
        status = self.page.status_label.text()
        self.assertIn("Unmatched", status)
        self.assertEqual(self.sync.hash_calls, [])
        self.poll(lambda: any(entry.game is None for entry in self.page.grid.entries))

    def test_library_16_fallback_hash_fetch_bypasses_session_suppression(self) -> None:
        """GUI-LIB-16 errata, GUI-LIB-19: unresolved copy can fetch missing hashes."""
        copy = self.add_copy("A.gba", 5, digest="aa", game_id=1, manual=True)
        self.load_library()
        self.page._attempted_auto_hashes.add((self.alice.id, 5))
        menu = self.page.build_context_menu(0)

        def auto_hook(ctx, rom_ids):
            self.foundation.roms.set_match(self.alice.id, copy.id, None, manual=False)
            return ScanResult(1, 0, 0, 0, 0, 0, (), (copy.id,))

        self.library.automatic_hook = auto_hook
        self.sync.hash_hook = lambda ctx, automatic: SyncSummary(
            rematched=0, remaining_unmatched=1)
        next(a for a in menu.actions() if a.text() == "Use automatic match").trigger()
        self.poll(lambda: self.sync.hash_calls == [False])
        self.poll(lambda: "0 ROMs matched automatically" in self.page.status_label.text())
        self.assertIn("1 remains unmatched", self.page.status_label.text())

    def test_library_16_failure_reports_inline_status(self) -> None:
        """GUI-LIB-16: automatic-match failure reports status and restores controls."""
        copy = self.add_copy("A.gba", 5, digest="aa", game_id=1, manual=True)
        self.load_library()
        menu = self.page.build_context_menu(0)

        def auto_hook(ctx, rom_ids):
            raise TrackerError("hash exploded")

        self.library.automatic_hook = auto_hook
        with patch.object(QMessageBox, "warning") as warning:
            next(a for a in menu.actions() if a.text() == "Use automatic match").trigger()
            self.poll(lambda: "Automatic match failed" in self.page.status_label.text())
            self.assertIn("hash exploded", self.page.status_label.text())
            self.assertFalse(warning.called)
        self.assertTrue(self.page.scan_button.isEnabled())

    def test_library_16_use_automatic_match_hidden_without_manual_copy(self) -> None:
        """GUI-LIB-16: menu entry is only offered for manually matched games."""
        self.add_copy("A.gba", 5, digest="aa", game_id=1)
        self.load_library()
        menu = self.page.build_context_menu(0)
        self.assertNotIn("Use automatic match", [action.text() for action in menu.actions()])


class HashFetchTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_console(5, "Game Boy Advance")
        self.add_console(3, "Super Nintendo")
        self.roms_dir = self.root / "roms"
        self.roms_dir.mkdir(parents=True, exist_ok=True)
        self.foundation.roms.save_folder(self.alice.id, self.roms_dir, 5)

    def test_library_18_19_hint_manual_fetch_progress_cancel_and_repeat(self) -> None:
        """GUI-LIB-18, GUI-LIB-19, GUI-LIB-3: unmatched hint and explicit fetch flow."""
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: not self.page.hint_panel.isHidden())
        hint = self.page.hint_label.text()
        self.assertIn("Game Boy Advance", hint)
        self.assertIn("one request per console", hint)
        self.assertFalse(self.page.fetch_hashes_button.isHidden())
        self.assertTrue(self.page.fetch_hashes_button.isEnabled())

        reported, release = Event(), Event()
        self.addCleanup(release.set)

        def hash_hook(ctx, automatic):
            ctx.report(JobProgress("Console hashes", 1, 2))
            reported.set()
            release.wait()
            ctx.token.check()
            return SyncSummary(rematched=1, remaining_unmatched=1)

        self.sync.hash_hook = hash_hook
        self.page.fetch_hashes_button.click()
        self.poll(reported.is_set)
        self.poll(lambda: "Fetching catalog hashes 1/2" in self.page.status_label.text())
        self.assertFalse(self.page.cancel_button.isHidden())
        self.assertTrue(self.page.cancel_button.isEnabled())
        self.assertFalse(self.page.fetch_hashes_button.isEnabled())
        self.assertEqual(self.sync.hash_calls, [False])
        release.set()
        self.poll(lambda: "1 ROM matched automatically" in self.page.status_label.text())
        self.assertIn("1 remains unmatched", self.page.status_label.text())
        self.poll(lambda: self.page.fetch_hashes_button.isEnabled())

        self.sync.hash_hook = lambda ctx, automatic: SyncSummary(
            rematched=0, remaining_unmatched=1)
        self.page.fetch_hashes_button.click()
        self.poll(lambda: len(self.sync.hash_calls) == 2)
        self.assertEqual(self.sync.hash_calls, [False, False])

    def test_library_18_hint_when_hashes_already_exist(self) -> None:
        """GUI-LIB-18: existing console hashes show the catalog-match explanation."""
        self.add_game(1, 5, "Known")
        self.foundation.catalog.replace_hashes(1, ("deadbeef",), datetime.now(UTC))
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.page.chips[LibraryFilter.NO_ACHIEVEMENTS].click()
        self.poll(lambda: not self.page.hint_panel.isHidden())
        hint = self.page.hint_label.text()
        self.assertIn("not in the RetroAchievements catalog", hint)
        self.assertIn("hack", hint)
        self.assertIn("Match to game", hint)
        self.assertTrue(self.page.fetch_hashes_button.isHidden())

    def test_library_18_hint_for_unhashed_disc_explains_hash_calculation(self) -> None:
        """GUI-LIB-18, LIB-19: a missing digest is not described as a catalog miss."""
        self.add_console(19, "Wii")
        self.add_copy("Compressed.rvz", 19, digest=None)
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: not self.page.hint_panel.isHidden())
        hint = self.page.hint_label.text()
        self.assertIn("could not calculate this file's hash", hint)
        self.assertIn("Dolphin", hint)
        self.assertIn("dolphin-tool", hint)
        self.assertIn("Flatpak", hint)
        self.assertIn("free disk space", hint)
        self.assertIn("Verify hashes", hint)
        self.assertIn("Match to game", hint)
        self.assertNotIn("not in the RetroAchievements catalog", hint)
        self.assertTrue(self.page.fetch_hashes_button.isHidden())

    def test_library_18_hint_handles_mixed_hashed_and_unhashed_entries(self) -> None:
        """GUI-LIB-18, LIB-19: mixed entries show both causes and fetch only for hashed files."""
        self.add_console(19, "Wii")
        self.add_copy("Compressed.rvz", 19, digest=None)
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: not self.page.hint_panel.isHidden())
        hint = self.page.hint_label.text()
        self.assertIn("could not calculate this file's hash", hint)
        self.assertIn("Dolphin", hint)
        self.assertIn("Catalog hashes have not been fetched for Game Boy Advance", hint)
        self.assertNotIn("not in the RetroAchievements catalog", hint)
        self.assertFalse(self.page.fetch_hashes_button.isHidden())

    def test_library_18_hint_handles_mixed_entries_with_existing_console_hashes(self) -> None:
        """GUI-LIB-18, LIB-19: a mix with existing catalog hashes hides the fetch button."""
        self.add_console(19, "Wii")
        self.add_game(1, 5, "Known")
        self.foundation.catalog.replace_hashes(1, ("deadbeef",), datetime.now(UTC))
        self.add_copy("Compressed.rvz", 19, digest=None)
        self.add_copy("Known.gba", 5, digest="aa")
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: not self.page.hint_panel.isHidden())
        hint = self.page.hint_label.text()
        self.assertIn("could not calculate this file's hash", hint)
        self.assertIn("Dolphin", hint)
        self.assertIn("not in the RetroAchievements catalog", hint)
        self.assertTrue(self.page.fetch_hashes_button.isHidden())

    def test_library_19_automatic_fetch_once_per_console_and_verify_fetch(self) -> None:
        """GUI-LIB-19: automatic fetch once per console per session after scan/verify."""
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.library.scan_hook = lambda ctx, folder_id: ScanResult(1, 1, 1, 0, 0, 0)
        self.sync.hash_hook = lambda ctx, automatic: SyncSummary(
            rematched=1, remaining_unmatched=1)
        self.page.scan_all_action.trigger()
        self.poll(lambda: self.sync.hash_calls == [True]
                  and self.foundation.jobs.active() is None)
        self.poll(lambda: "1 ROM matched automatically" in self.page.status_label.text())
        self.assertIn("1 remains unmatched", self.page.status_label.text())
        self.poll(lambda: self.page.scan_button.isEnabled())
        self.page.scan_all_action.trigger()
        self.poll(lambda: len(self.library.scan_calls) == 2)
        self.poll(lambda: self.window._dispatcher.idle)
        pump(30)
        self.assertEqual(self.sync.hash_calls, [True])

        # Verification also schedules automatic retrieval for a new console.
        self.add_copy("Other.sfc", 3, digest="bb")
        self.library.verify_hook = lambda ctx: ScanResult(2, 0, 0, 0, 0, 0)
        self.page.verify_action.trigger()
        self.poll(lambda: len(self.sync.hash_calls) == 2
                  and self.foundation.jobs.active() is None)
        self.assertEqual(self.sync.hash_calls, [True, True])

    def test_library_19_automatic_fetch_failure_and_busy_inline(self) -> None:
        """GUI-LIB-19: failed/busy automatic fetch reports inline retry guidance."""
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.library.scan_hook = lambda ctx, folder_id: ScanResult(1, 1, 1, 0, 0, 0)

        def fail_fetch(ctx, automatic):
            raise TrackerError("offline now")

        self.sync.hash_hook = fail_fetch
        with patch.object(QMessageBox, "warning") as warning:
            self.page.scan_all_action.trigger()
            self.poll(lambda: self.sync.hash_calls == [True])
            self.poll(lambda: "offline now" in self.page.status_label.text())
            self.assertIn("Fetch catalog hashes in the Unmatched filter",
                          self.page.status_label.text())
            self.assertFalse(warning.called)

        release = Event()
        self.addCleanup(release.set)
        self.foundation.jobs.start("Sync Everything", self.alice.id,
                                   lambda ctx: release.wait())
        with patch.object(QMessageBox, "warning") as warning:
            self.page._start_hash_fetch(
                self.alice.id, (5,), automatic=True, bypass=False, manual=False,
                display=self.window.display(), busy_inline=True,
            )
            self.assertIn("Sync Everything", self.page.status_label.text())
            self.assertIn("Unmatched filter later", self.page.status_label.text())
            self.assertFalse(warning.called)
        release.set()
        self.assertTrue(self.foundation.jobs.wait_idle(1))

    def test_library_19_manual_fetch_busy_warns_naming_job(self) -> None:
        """GUI-LIB-18, GUI-STATE-4: explicit fetch during another job warns."""
        self.add_copy("Loose.gba", 5, digest="aa")
        self.load_library()
        self.page.chips[LibraryFilter.PROBLEMS].click()
        self.poll(lambda: not self.page.fetch_hashes_button.isHidden())
        release = Event()
        self.addCleanup(release.set)
        self.foundation.jobs.start("Sync Everything", self.alice.id,
                                   lambda ctx: release.wait())
        with patch.object(QMessageBox, "warning") as warning:
            self.page.fetch_hashes_button.click()
            self.poll(lambda: warning.called)
            self.assertIn("Sync Everything", warning.call_args.args[2])
            self.assertTrue(self.page.fetch_hashes_button.isEnabled())
        self.assertEqual(self.sync.hash_calls, [])
        release.set()
        self.assertTrue(self.foundation.jobs.wait_idle(1))
