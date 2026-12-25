"""Explorer and Lists acceptance tests with isolated storage and fake workers."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QMessageBox, QSpinBox

from tests.support import FoundationTest, NOW
from trophytracker.artwork import ArtworkImage
from trophytracker.domain import Completion, Console, Fingerprint, Game, GameType
from trophytracker.errors import BusyError, RateLimitError, StorageError, TrackerError
from trophytracker.jobs import Cancellation, JobContext, JobHandle, JobProgress, JobSnapshot, JobState
from trophytracker.sync import SyncSummary
from trophytracker.ui_catalog import create_explorer, create_lists
from trophytracker.ui_shell.ports import Display
from trophytracker.ui_shell.sync_settings import SyncSettings


class FakeShell:
    def __init__(self) -> None:
        self.queue = []
        self.changes = []
        self.destinations = []
        self.coordinated = None
        self.busy = None

    def submit(self, work, success, failure, *, display=None):
        token = Cancellation()
        self.queue.append((work, success, failure, token, display))
        return token

    def drain(self) -> None:
        while self.queue:
            work, success, failure, token, _ = self.queue.pop(0)
            try:
                success(work(token))
            except TrackerError as error:
                failure(error)

    def notify_changes(self, areas) -> None:
        self.changes.append(areas)

    def navigate(self, destination) -> None:
        self.destinations.append(destination)

    def coordinate(self, name, work, success, failure, *, display):
        if self.busy:
            raise BusyError(self.busy)
        handle = JobHandle(1, Cancellation())
        self.coordinated = name, work, success, failure, display, handle
        return handle


class FakeArtwork:
    def __init__(self) -> None:
        self.ids = []
        self.fail = set()

    def load(self, request, token):
        self.ids.append(request.game.id)
        if request.game.id in self.fail:
            return None
        edge = request.size
        return ArtworkImage(edge, edge, b"\x00\x11\x22\xff" * (edge * edge))


class FakeSync:
    def __init__(self) -> None:
        self.expanded = []
        self.catalog = []

    def combined(self, ctx):
        return SyncSummary(new_events=1)

    def fetch_catalog(self, ctx, console_ids):
        self.catalog.append(console_ids)
        return SyncSummary(consoles=len(console_ids))

    def medians(self, ctx):
        return SyncSummary(values=3)

    def hashes(self, ctx, *, expanded=False):
        self.expanded.append(expanded)
        return SyncSummary(values=8)


class CatalogPagesTest(FoundationTest):
    @classmethod
    def setUpClass(cls) -> None:
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        super().setUp()
        self.alice = self.app.accounts.save("Alice", "fake-key")
        self.bob = self.app.accounts.save("Bob", "fake-key")
        self.display = Display(self.alice, 1)
        self.shell = FakeShell()
        self.shell.display = lambda: self.display
        self.art = FakeArtwork()
        self.sync = FakeSync()
        self.services = SimpleNamespace(foundation=self.app, artwork=self.art, sync=self.sync)
        self.app.catalog.save_consoles((Console(1, "SNES"), Console(2, "NES")))
        self.app.catalog.save_games([
            Game(1, 1, "Alpha", median_seconds=1500),
            Game(2, 2, "Beta", median_seconds=5400, game_type=GameType.HACK),
            Game(3, 1, "Gamma"),
            *[Game(i, 1, f"ZZ {i:02}") for i in range(4, 13)],
        ])

    def explorer(self):
        page = create_explorer(self.services, self.shell)
        self.addCleanup(page.close)
        page.set_display(self.display)
        page.resize(760, 420)
        page.show()
        page.set_visible(True)
        self.shell.drain()
        return page

    def lists(self):
        page = create_lists(self.services, self.shell)
        self.addCleanup(page.close)
        page.set_display(self.display)
        page.resize(760, 420)
        page.show()
        page.refresh()
        self.shell.drain()
        return page

    def ids(self, page) -> list[int]:
        return [row.game.id for row in page.table.rows.rows]

    def test_explorer_filters_count_and_unconditional_exclusions(self) -> None:
        """GUI-EXP-1/5/6/10: median acceptance and finished/blocked exclusions."""
        blocked = self.app.lists.blocked(self.alice.id)
        self.app.lists.add(self.alice.id, blocked.id, 4)
        self.app.progress.save_completions(self.alice.id, (Completion(5, 50, "beaten-hardcore"), Completion(6, 100)))
        page = self.explorer()
        self.assertEqual("9 of 12 games in local catalog · Coverage unknown", page.count.text())
        self.assertFalse(set(self.ids(page)) & {4, 5, 6})
        page.median.click()
        dialog = QApplication.activePopupWidget()
        spin = dialog.findChild(QSpinBox)
        self.assertEqual((1, 600, 30), (spin.minimum(), spin.maximum(), spin.value()))
        next(button for button in dialog.findChildren(type(page.median)) if button.text() == "Apply").click()
        self.shell.drain()
        self.assertEqual([1], self.ids(page))
        self.assertEqual("1 of 12 games in local catalog · Coverage unknown", page.count.text())
        self.assertEqual("25m", page.table.rows.index(0, 3).data())
        page.set_display(Display(None, 2))
        self.assertEqual([], self.ids(page))
        self.assertEqual("0 of 0 games", page.count.text())

    def test_explorer_checklists_union_and_reset(self) -> None:
        """GUI-EXP-4/5, GUI-DLG-3 and GUI-ACCESS-1/2: checklist and wrapping."""
        first = self.app.lists.create(self.alice.id, "Backlog")
        second = self.app.lists.create(self.alice.id, "Favorites")
        self.app.lists.add(self.alice.id, first.id, 1)
        self.app.lists.add(self.alice.id, second.id, 2)
        page = self.explorer()
        page.console.click()
        popup = QApplication.activePopupWidget()
        items = popup.findChild(QListWidget)
        all_consoles = items.item(0)
        items.item(1).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(Qt.CheckState.Unchecked, all_consoles.checkState())
        items.item(2).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(popup.isVisible())
        self.assertEqual("2 consoles", page.console.text())
        all_consoles.setCheckState(Qt.CheckState.Checked)
        self.assertEqual("All Consoles", page.console.text())
        all_consoles.setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(Qt.CheckState.Checked, all_consoles.checkState())
        QTest.keyClick(items, Qt.Key.Key_Escape)
        page.type.click()
        popup = QApplication.activePopupWidget()
        items = popup.findChild(QListWidget)
        items.item(3).setCheckState(Qt.CheckState.Checked)
        self.shell.drain()
        self.assertEqual([2], self.ids(page))
        popup.close()
        page._reset_filters()
        page.lists.click()
        popup = QApplication.activePopupWidget()
        items = popup.findChild(QListWidget)
        for index in range(items.count()):
            items.item(index).setCheckState(Qt.CheckState.Checked)
        self.shell.drain()
        self.assertEqual([1, 2], self.ids(page))
        popup.close()
        page.installed.click()
        self.shell.drain()
        self.assertEqual([], self.ids(page))
        page._reset_filters()
        self.shell.drain()
        self.assertEqual(12, len(self.ids(page)))
        page.resize(330, 640)
        self.qt.processEvents()
        self.assertGreater(page.lists.y(), page.console.y())

    def test_search_debounce_enter_and_stale_response(self) -> None:
        """GUI-EXP-3/9, GUI-STATE-2/5: Enter, failed reads and versioned results."""
        page = self.explorer()
        page.set_query("Alpha")
        self.assertTrue(page._debounce.isActive())
        self.assertEqual(150, page._debounce.interval())
        page.search.returnPressed.emit()
        old = self.shell.queue.pop()
        stale = old[0](old[3])
        page.set_query("Beta")
        QTest.qWait(170)
        self.shell.drain()
        old[1](stale)
        self.assertEqual([2], self.ids(page))
        self.assertEqual("1 of 12 games in local catalog · Coverage unknown", page.count.text())
        page.refresh()
        request = self.shell.queue.pop()
        request[2](StorageError("Test failure"))
        self.assertIn("Could not refresh", page.count.text())
        self.assertEqual([2], self.ids(page))

    def test_numeric_sort_preserves_identity_and_zero(self) -> None:
        """GUI-EXP-1/2, GUI-STATE-3 and GUI-ACCESS-3: typed sorting and captions."""
        self.app.progress.save_completions(self.alice.id, (Completion(1, 0), Completion(2, 22)))
        page = self.explorer()
        page.table.setCurrentIndex(page.table.rows.index(1, 0))
        header = page.table.horizontalHeader()
        header.sectionClicked.emit(3)
        self.assertEqual([1, 2], self.ids(page)[-2:])
        self.assertEqual(2, page.table.rows.rows[page.table.currentIndex().row()].game.id)
        header.sectionClicked.emit(3)
        self.assertEqual([2, 1], self.ids(page)[:2])
        header.sectionClicked.emit(5)
        self.assertEqual([1, 2], self.ids(page)[-2:])
        self.assertEqual("0%", page.table.rows.index(10, 5).data())
        self.assertEqual("Progress unavailable", page.table.rows.index(0, 5).data())
        self.assertEqual(48, page.table.rowHeight(0))

    def test_menu_checked_membership_and_block(self) -> None:
        """GUI-EXP-7: checked membership is additive and Block immediately hides."""
        backlog = self.app.lists.create(self.alice.id, "Backlog")
        self.app.lists.add(self.alice.id, backlog.id, 1)
        page = self.explorer()
        page.table.setCurrentIndex(page.table.rows.index(0, 0))
        QTest.keyClick(page.table, Qt.Key.Key_Space)
        self.shell.drain()
        menu = page._menu
        self.assertTrue(menu.actions()[0].isChecked())
        menu.actions()[0].trigger()
        self.shell.drain()
        self.assertIn(backlog.id, self.app.lists.memberships(self.alice.id, 1))
        page._open_actions(1)
        self.shell.drain()
        page._menu.actions()[-1].trigger()
        self.shell.drain()
        self.assertNotIn(1, self.ids(page))
        self.assertIn(self.app.lists.blocked(self.alice.id).id, self.app.lists.memberships(self.alice.id, 1))

    def test_settings_sync_progress_cancel_busy_and_event_invalidation(self) -> None:
        """PLAN-SET-2, PLAN-SYS-6, GUI-EXP-8 and GUI-STATE-4."""
        panel = SyncSettings(self.services, self.shell)
        panel.show()
        self.addCleanup(panel.close)
        self.assertTrue(panel.progress.isHidden())
        self.shell.busy = "Verify hashes"
        with patch.object(QMessageBox, "warning") as warning:
            panel.buttons[1].click()
        warning.assert_not_called()
        self.assertIn("Verify hashes", panel.busy.text())
        self.shell.busy = None
        panel.buttons[1].click()
        self.assertTrue(panel.progress.isVisible())
        self.assertTrue(all(not button.isEnabled() for button in panel.buttons))
        name, _, _, _, _, _ = self.shell.coordinated
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.RUNNING,
                                      JobProgress("Profile", 25, 100)))
        self.assertIn("Profile · 25/100", panel.busy.text())
        high = panel.progress.value()
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.RUNNING,
                                      JobProgress("Profile", 1, 100)))
        self.assertEqual(high, panel.progress.value())
        with patch.object(JobHandle, "cancel") as cancel:
            panel.cancel.click()
        cancel.assert_called_once()
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.CANCELLED))
        self.assertTrue(panel.progress.isHidden())
        self.assertTrue(all(button.isEnabled() for button in panel.buttons))
        self.assertIn("cancelled", panel.result.text())
        self.assertIn("events", self.shell.changes[-1])

        panel.buttons[1].click()
        name, work, done, _, _, _ = self.shell.coordinated
        result = work(JobContext(self.alice.id, Cancellation(), lambda _: None))
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.SUCCEEDED))
        done(result)
        self.assertEqual(100, panel.progress.value())
        self.assertIn("events synchronized", panel.result.text())

        panel.buttons[1].click()
        name, _, _, failed, _, _ = self.shell.coordinated
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.FAILED))
        failed(RateLimitError("Try again at 12:10.", 600))
        self.assertIn("rate limit", panel.feedback.title.text())
        self.assertIn("12:10", panel.feedback.body.text())

    def test_missing_console_offer_partial_count_and_explicit_full_request_count(self) -> None:
        """PLAN-NET-3: partial results identify missing lists and full fetch confirms its size."""
        self.app.catalog.save_registry((Console(1, "SNES"), Console(2, "NES"), Console(101, "Events")))
        self.app.catalog.save_console_list(1, (), NOW)
        page = self.explorer()
        self.assertIn("Partial catalog", page.count.text())
        page._set_consoles((2,))
        self.shell.drain()
        self.assertIn("Game lists not fetched for NES", page.count.text())
        self.assertTrue(page._fetch_missing.isVisible())
        page._fetch_missing.click()
        name, work, _, _, _, _ = self.shell.coordinated
        self.assertEqual(work(JobContext(self.alice.id, Cancellation(), lambda _: None)).consoles, 1)
        self.assertEqual(self.sync.catalog, [(2,)])
        page.job_changed(JobSnapshot(1, name, self.alice.id, JobState.SUCCEEDED))

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as question:
            page._all_consoles.click()
        self.assertIn("3 Web API requests", question.call_args.args[2])
        self.assertEqual(self.sync.catalog, [(2,)])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page._all_consoles.click()
        _, work, _, _, _, _ = self.shell.coordinated
        self.assertEqual(work(JobContext(self.alice.id, Cancellation(), lambda _: None)).consoles, 3)
        self.assertEqual(self.sync.catalog[-1], (1, 2, 101))

    def test_settings_hash_modes_and_median_summary(self) -> None:
        """PLAN-SET-2, GUI-EXP-8 errata and GUI-DLG-2: hash modes and inline results."""
        panel = SyncSettings(self.services, self.shell)
        panel.show()
        self.addCleanup(panel.close)
        for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
            with patch.object(QMessageBox, "question", return_value=answer) as question:
                panel.buttons[3].click()
            self.assertEqual(QMessageBox.StandardButton.No, question.call_args.args[-1])
            name, work, success, _, _, _ = self.shell.coordinated
            result = work(JobContext(self.alice.id, Cancellation(), lambda _: None))
            panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.SUCCEEDED))
            with patch.object(QMessageBox, "information") as info:
                success(result)
            info.assert_not_called()
            self.assertIn("8 games received hashes", panel.result.text())
            self.assertIn("rechecked", panel.result.text())
        self.assertEqual([False, True], self.sync.expanded)
        panel.buttons[2].click()
        name, work, success, _, _, _ = self.shell.coordinated
        panel.job_changed(JobSnapshot(1, name, self.alice.id, JobState.SUCCEEDED))
        success(work(JobContext(self.alice.id, Cancellation(), lambda _: None)))
        self.assertIn("3 games received median times", panel.result.text())

    def test_visible_artwork_and_failure_backoff(self) -> None:
        """GUI-EXP-9 and GUI-LST-4: bounded visible loading and failure retry."""
        self.app.catalog.save_games(Game(i, 1, f"Game {i:04}") for i in range(100, 400))
        page = self.explorer()
        self.art.fail.add(1)
        for _ in range(6):
            self.qt.processEvents()
            self.shell.drain()
        self.assertIn(1, self.art.ids)
        self.assertNotIn(399, self.art.ids)
        self.assertEqual(1, self.art.ids.count(1))
        self.assertNotIn(1, page.table.covers)
        with patch("trophytracker.ui_catalog.table.monotonic",
                   return_value=page.table._failed[1] + 1):
            page.table._load_visible()
            self.shell.drain()
        self.assertEqual(2, self.art.ids.count(1))

    def test_lists_default_to_first_user_list_and_preserve_blocked_selection(self) -> None:
        """GUI-LST-1: user-list default and retained explicit selection."""
        self.app.lists.create(self.alice.id, "Zeta")
        alpha = self.app.lists.create(self.alice.id, "Alpha")
        page = self.lists()
        self.assertEqual(page.selector.currentData(), alpha.id)
        blocked = self.app.lists.blocked(self.alice.id)
        page.selector.setCurrentIndex(page.selector.findData(blocked.id))
        self.shell.drain()
        page.refresh()
        self.shell.drain()
        self.assertEqual(page.selector.currentData(), blocked.id)

    def test_lists_create_duplicate_rename_remove_and_delete(self) -> None:
        """GUI-LST-1/2/3 and GUI-DLG-2: CRUD with safe confirmation and file preservation."""
        page = self.lists()
        self.assertFalse(page.rename.isEnabled())
        self.assertFalse(page.delete.isEnabled())
        self.assertEqual("Unblock this game", page.table.rows.action)
        with patch("trophytracker.ui_catalog.lists_page.QInputDialog.getText",
                   return_value=("Speedruns", True)):
            page.new.click()
            self.shell.drain()
        self.assertEqual("Speedruns", page.selector.currentText())
        selected = page.selector.currentData()
        self.app.lists.add(self.alice.id, selected, 1)
        self.app.lists.add(self.alice.id, selected, 2)
        rom = self.paths.root / "fixture.rom"
        rom.write_bytes(b"fake")
        self.app.roms.save_scan(self.alice.id, rom, 1, None, Fingerprint(4, 1),
                                datetime.now(UTC), 1)
        page.refresh()
        self.shell.drain()
        self.assertEqual("Alpha (SNES)", page.table.rows.index(0, 0).data())
        self.assertEqual(76, page.table.rowHeight(0))
        self.assertEqual("Remove from this list", page.table.rows.index(0, 1).data())
        page.table.action_requested.emit(1)
        self.shell.drain()
        self.assertEqual([2], self.ids(page))
        self.assertEqual(["Blocked", "Speedruns"], [x.name for x in self.app.lists.definitions(self.alice.id)])
        self.assertTrue(rom.exists())
        with patch("trophytracker.ui_catalog.lists_page.QInputDialog.getText",
                   return_value=(" blocked ", True)), patch.object(QMessageBox, "warning") as warning:
            page.rename.click()
            self.shell.drain()
        self.assertIn("already exists", warning.call_args.args[-1])
        with patch("trophytracker.ui_catalog.lists_page.QInputDialog.getText",
                   return_value=("Runs", True)) as dialog:
            page.rename.click()
            self.shell.drain()
        self.assertEqual("Speedruns", dialog.call_args.kwargs["text"])
        self.assertEqual("Runs", page.selector.currentText())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as question:
            page.delete.click()
            self.shell.drain()
        self.assertEqual(QMessageBox.StandardButton.No, question.call_args.args[-1])
        self.assertEqual("Blocked", page.selector.currentText())
        self.assertTrue(rom.exists())
        self.assertIsNotNone(self.app.roms.by_path(self.alice.id, rom))

    def test_lists_scroll_and_account_switch(self) -> None:
        """GUI-LST-1/4, GUI-STATE-1, GUI-SHELL-6: retained scroll and account isolation."""
        custom = self.app.lists.create(self.alice.id, "Backlog")
        for game_id in range(1, 13):
            self.app.lists.add(self.alice.id, custom.id, game_id)
        page = self.lists()
        page.selector.setCurrentIndex(page.selector.findData(custom.id))
        self.shell.drain()
        scroll = page.table.verticalScrollBar()
        scroll.setValue(300)
        page.table.setCurrentIndex(page.table.rows.index(5, 0))
        scroll.setValue(300)
        page.refresh()
        self.shell.drain()
        self.assertEqual(300, scroll.value())
        self.assertEqual(5, page.table.currentIndex().row())
        page.selector.setCurrentIndex(0)
        self.shell.drain()
        self.assertEqual(0, scroll.value())
        self.assertIn("Nothing", page.status.text())
        page.set_display(Display(self.bob, 2))
        self.shell.drain()
        self.assertEqual(1, page.selector.count())
        page.set_display(Display(None, 3))
        self.assertEqual(0, page.selector.count())
        self.assertIn("Choose an account", page.status.text())
        page.settings.click()
        self.assertEqual(["settings"], self.shell.destinations)
        with patch.object(QMessageBox, "warning") as warning:
            page.new.click()
        self.assertIn("Sign in", warning.call_args.args[-1])

    def test_installed_filter_and_list_unblocking(self) -> None:
        """GUI-EXP-5/6 and GUI-LST-3: installed filtering and virtual row unblocking."""
        blocked = self.app.lists.blocked(self.alice.id)
        self.app.lists.add(self.alice.id, blocked.id, 1)
        for game_id in (1, 2):
            rom = self.paths.root / f"{game_id}.rom"
            rom.write_bytes(b"fake")
            self.app.roms.save_scan(self.alice.id, rom, game_id, None, Fingerprint(4, 1),
                                    datetime.now(UTC), game_id)
        explorer = self.explorer()
        explorer.installed.click()
        self.shell.drain()
        self.assertEqual([2], self.ids(explorer))
        self.assertEqual("Yes", explorer.table.rows.index(0, 4).data())
        lists = self.lists()
        index = lists.table.rows.index(0, 1)
        self.assertEqual("Unblock this game", index.data(Qt.ItemDataRole.ToolTipRole))
        QTest.mouseClick(lists.table.viewport(), Qt.MouseButton.LeftButton,
                         pos=lists.table.visualRect(index).center())
        self.shell.drain()
        self.assertEqual([], self.ids(lists))
        explorer.data_changed(frozenset({"lists"}))
        self.shell.drain()
        self.assertEqual([1, 2], self.ids(explorer))
        self.assertTrue((self.paths.root / "1.rom").is_file())

    def test_stale_account_read_cannot_restore_memberships(self) -> None:
        """GUI-ACCT-7 and GUI-LST-1: stale account callbacks preserve current rows."""
        self.app.lists.create(self.alice.id, "Alice only")
        page = self.lists()
        page.refresh()
        work, success, _, token, _ = self.shell.queue.pop()
        stale = work(token)
        page.set_display(Display(self.bob, 2))
        self.shell.drain()
        success(stale)
        self.assertEqual(["Blocked"], [page.selector.itemText(i) for i in range(page.selector.count())])
