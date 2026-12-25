"""Game and achievement detail requirements with a fake API and temporary storage."""
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from tests.support import FoundationTest, NOW
from trophytracker.database import Database
from trophytracker.domain import Achievement, Console, EmulatorConfig, Fingerprint, Game, ModeUnlock, Unlock
from trophytracker.errors import AuthenticationError, Cancelled, NotFoundError, RateLimitError, RequestError
from trophytracker.jobs import Cancellation
from trophytracker.launch import Launch
from trophytracker.sync import Sync
from trophytracker.ui_detail import AchievementPage, GamePage
from trophytracker.ui_detail.data import read_local
from trophytracker.ui_detail.screens import summary_text
from trophytracker.ui_shell.ports import AchievementRoute, GameRoute, Page, Services
from trophytracker.ui_shell.window import MainWindow, WindowState

APP = QApplication.instance() or QApplication([])
GAME = 42


def response() -> dict:
    rows = {}
    for index in range(1, 43):
        points = 60 if index == 1 else 10
        row = {"ID": index, "Title": f"Achievement {index:02d}", "Points": points,
               "Description": "Explore the depths of Zebes.", "BadgeName": str(index), "DisplayOrder": index}
        if index <= 34:
            row["DateEarnedHardcore"] = "2026-12-22 20:00:00"
            row["DateEarned"] = "2026-12-22 20:00:00"
        if index == 35:
            row.update(Title="No Pause", Points=50, Description="Finish without pausing.")
        if 36 <= index <= 41:
            row["Points"] = 8
        if index == 42:
            row["Points"] = 12
        rows[str(index)] = row
    return {"ID": GAME, "NumAchievements": 42, "Achievements": rows, "ForumTopicID": 12}


class FakeApi:
    def __init__(self) -> None:
        self.data = response()
        self.error = None
        self.calls = []
        self.before_return = None
        self.comments = {"Count": 0, "Total": 0, "Results": []}
        self.comment_calls = []

    def get(self, endpoint, credentials, parameters, token):
        if endpoint == "API_GetComments.php":
            self.comment_calls.append(parameters)
            if self.error:
                raise self.error
            return self.comments
        self.calls.append((endpoint, credentials.account.id, parameters))
        if self.before_return:
            self.before_return()
        if self.error:
            raise self.error
        return self.data


class DetailFixture(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.alice = self.add_account()
        self.app.accounts.activate(self.alice)
        self.app.catalog.save_consoles((Console(3, "Super Nintendo"),))
        self.app.catalog.save_games((Game(GAME, 3, "Super Metroid", has_achievements=True),))
        self.api = FakeApi()
        self.now = datetime.now(UTC)
        self.sync = Sync(self.app, self.api, lambda account, token: 0, clock=lambda: self.now)
        self.launch = Launch(self.app)
        self.art = Mock()
        self.art.load.return_value = None
        self.services = Services(self.app, None, self.sync, self.art, self.launch, None)

    def cache(self, *, force: bool = False):
        return self.sync.game_detail(self.alice, GAME, Cancellation(), force=force)

    def rom(self) -> Path:
        path = self.paths.root / "Super Metroid.sfc"
        path.touch()
        self.app.roms.save_scan(self.alice, path, 3, None, Fingerprint(0, 0), NOW, None)
        copy = self.app.roms.by_path(self.alice, path)
        self.app.roms.set_match(self.alice, copy.id, GAME, manual=True)
        return path


class DetailDataTests(DetailFixture):
    def test_mode_dates_freshness_and_account_isolation(self) -> None:
        """PLAN-GAME-5, PLAN-GAME-6, PLAN-ACH-4."""
        rows = self.api.data["Achievements"]
        rows["1"]["DateEarned"] = "2025-01-01 12:00:00"
        rows["35"]["DateEarned"] = "2025-01-02 12:00:00"
        del rows["42"]["Points"]
        detail = self.cache()
        self.assertEqual(self.api.calls, [("API_GetGameInfoAndUserProgress.php", self.alice,
                                           {"u": "Alice", "g": GAME})])
        first, same, soft = detail.achievements[0], detail.achievements[1], detail.achievements[34]
        self.assertLess(first.softcore.date, first.hardcore.date)
        self.assertTrue(first.softcore.unlocked)
        self.assertEqual(same.softcore, ModeUnlock(True, None))
        self.assertFalse(soft.hardcore.unlocked)
        self.assertTrue(soft.softcore.unlocked)
        self.assertIsNone(detail.achievements[-1].points)
        self.now += timedelta(minutes=9, seconds=59)
        self.assertEqual(self.cache(), detail)
        self.assertEqual(len(self.api.calls), 1)
        self.now += timedelta(seconds=1)
        self.assertEqual(self.cache().checked_at, self.now)
        self.cache(force=True)
        self.assertEqual(len(self.api.calls), 3)
        bob = self.add_account("Bob")
        self.assertIsNone(self.app.progress.game_detail(bob, GAME))

    def test_failed_or_cancelled_fetch_leaves_last_good_snapshot(self) -> None:
        """PLAN-GAME-5, PLAN-ACH-3."""
        snapshot = self.cache()
        for error in (RequestError("Offline"), RateLimitError("Rate limited"),
                      AuthenticationError("Unauthorized")):
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.api.error = error
                self.cache(force=True)
        self.api.error = None
        self.api.data["Achievements"].pop("2")
        with self.assertRaises(RequestError):
            self.cache(force=True)
        self.api.data = response()
        token = Cancellation()
        self.api.before_return = token.cancel
        with self.assertRaises(Cancelled):
            self.sync.game_detail(self.alice, GAME, token, force=True)
        self.assertEqual(self.app.progress.game_detail(self.alice, GAME), snapshot)

    def test_removed_account_cannot_publish_response(self) -> None:
        """PLAN-GAME-5."""
        self.cache()
        def remove() -> None:
            with self.app.database.transaction(write=True) as db:
                db.execute("DELETE FROM account WHERE id=?", (self.alice,))

        self.api.before_return = remove
        with self.assertRaises(NotFoundError):
            self.cache(force=True)
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM game_detail_achievement").fetchone()[0], 0)

    def test_v28_upgrade_preserves_legacy_dates_without_cross_mode_inference(self) -> None:
        """PLAN-ACH-4, DATA-82."""
        self.app.catalog.save_achievements(GAME, (Achievement(35, GAME, "No Pause", "", 50),))
        self.app.progress.save_unlocks(self.alice, (Unlock(35, NOW, True),))
        with self.app.database.transaction(write=True) as db:
            db.execute("DROP TABLE game_detail_achievement")
            db.execute("DROP TABLE game_detail")
            db.execute("DROP TABLE play_session")
            db.execute("PRAGMA user_version=28")
        Database(self.paths.database).initialize()
        saved = read_local(self.services, self.alice, GAME, Cancellation()).progress.achievements[0]
        self.assertEqual(saved.hardcore.date, NOW)
        self.assertEqual(saved.softcore, ModeUnlock(True, None))
        self.assertEqual(self.app.accounts.get(self.alice).username, "Alice")

    def test_successful_empty_set_is_cached(self) -> None:
        """PLAN-GAME-5, PLAN-GAME-6."""
        self.api.data.update(NumAchievements=0, Achievements={})
        detail = self.cache()
        self.assertEqual(detail.achievements, ())
        self.assertEqual(self.cache(), detail)
        self.assertEqual(len(self.api.calls), 1)


class Origin(Page):
    def __init__(self) -> None:
        super().__init__()
        self.query = QLineEdit("Metroid")
        QVBoxLayout(self).addWidget(self.query)


class DetailWindowTests(DetailFixture):
    def setUp(self) -> None:
        super().setUp()
        self.window = MainWindow(self.services, self.app.accounts.all(), WindowState(), "", QIcon(),
                                 lambda services, shell: {name: Origin() for name in
                                                          ("home", "library", "lists", "settings")})
        self.addCleanup(self.finish_window)
        self.window.show()
        self.window.navigate("library")

    def wait(self, predicate) -> None:
        deadline = monotonic() + 2
        while not predicate() and monotonic() < deadline:
            APP.processEvents()
            sleep(0.002)
        self.assertTrue(predicate())

    def finish_window(self) -> None:
        self.window.close()
        self.wait(lambda: not self.window.isVisible())
        self.dispose(self.window)

    def dispose(self, widget) -> None:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def open_game(self) -> GamePage:
        self.window.open_game(GameRoute(GAME))
        page = self.window._active_page()
        self.wait(lambda: page.local is not None and page.local.progress.checked_at is not None)
        return page

    def test_hardcore_acceptance_filters_and_contextual_back(self) -> None:
        """PLAN-GAME-1 through PLAN-GAME-4, PLAN-ACH-1 and PLAN-ACH-2."""
        rom = self.rom()
        self.app.emulators.save(EmulatorConfig(3, self.paths.root / "snes9x"))
        root = self.window._active_page()
        root.query.setSelection(0, 3)
        page = self.open_game()
        self.assertTrue(self.window._nav["library"].isChecked())
        self.assertIn("Back to Library", page.back_button.text())
        self.assertEqual(page.summaries[True].summary, "34/42 achievements · 390/500 points")
        self.assertEqual(str(rom), page.rom_path.toolTip())
        self.assertTrue(page.play.isVisible())
        page.filter.setCurrentIndex(2)
        page.sort.setCurrentIndex(1)
        self.assertEqual(page.table.rowCount(), 8)
        self.assertEqual(page.table.item(0, 0).text(), "No Pause")
        page.table.selectRow(0)
        QTest.keyClick(page.table, Qt.Key.Key_Return)
        achievement = self.window._active_page()
        self.assertIsInstance(achievement, AchievementPage)
        self.wait(lambda: achievement.title.text() == "No Pause")
        self.assertIn("Super Metroid achievements", achievement.back_button.text())
        self.assertIn("50 points", achievement.points.text())
        self.assertIn("not unlocked for Alice", achievement.account_progress.text())
        for chip in (achievement.hard_state, achievement.soft_state):
            self.assertIn("Locked · No unlock date recorded", chip.text())
        QTest.keyClick(achievement, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        self.wait(lambda: self.window._active_page() is page)
        self.assertEqual((page.hardcore, page.filter.currentIndex(), page.sort.currentIndex()), (True, 2, 1))
        self.assertEqual(page.table.currentRow(), 0)
        page.back_button.click()
        self.assertIs(self.window._active_page(), root)
        self.assertEqual(root.query.selectedText(), "Met")

    def test_comments_load_by_themselves_and_are_read_only(self) -> None:
        """PLAN-COMMENT-1, PLAN-LOOK-5: plain text, author, date and a link to the website."""
        self.api.comments = {"Count": 2, "Total": 30, "Results": [
            {"User": "MarbleFox", "Submitted": "2026-12-20T11:22:23.000000Z", "CommentText": "<b>Go left</b> first"},
            {"User": "KiteNorth", "Submitted": None, "CommentText": "Second"},
            {"User": "Empty", "Submitted": None, "CommentText": " "}]}
        page = self.open_game()
        self.wait(lambda: page.comments_panel.comments is not None)
        self.assertEqual(self.api.comment_calls, [{"t": 1, "i": GAME, "c": 25, "sort": "-submitted"}])
        self.assertEqual(page.tabs.tabText(1), "Comments 30")
        page.tabs.setCurrentIndex(1)
        texts = [label.text() for label in page.comments_panel.findChildren(QLabel)]
        self.assertTrue(any("&lt;b&gt;Go left&lt;/b&gt; first" in text for text in texts))
        self.assertIn("MarbleFox", texts)
        self.assertIn("Date unavailable", texts)
        self.assertNotIn("Empty", texts)
        self.assertIn("2 most recent", page.comments_panel.note.text())
        self.assertEqual(page.comments_panel.findChildren(QLineEdit), [])

        self.window.open_achievement(AchievementRoute(GAME, 35))
        achievement = self.window._active_page()
        self.wait(lambda: achievement.comments_panel.comments is not None)
        self.assertEqual(self.api.comment_calls[-1]["t"], 2)
        self.assertEqual(self.api.comment_calls[-1]["i"], 35)
        for width in (1024, 1240):
            self.window.resize(width, 720)
            APP.processEvents()
            self.assertEqual(achievement.columns.indexOf(achievement.comments_panel) >= 0, width == 1024)
        self.window.back()
        self.assertEqual(len(self.api.comment_calls), 2)
        # Opening the game again within ten minutes uses the comments in memory.
        self.window.back()
        page = self.open_game()
        self.wait(lambda: page.comments_panel.comments is not None)
        self.assertEqual(len(self.api.comment_calls), 2)
        page.refresh_button.click()
        self.wait(lambda: len(self.api.comment_calls) == 3)

    def test_comment_links_open_in_the_browser_and_other_markup_stays_text(self) -> None:
        """PLAN-COMMENT-1: only web addresses become links."""
        from trophytracker.ui_detail.comments import CommentText, comment_html
        address = "https://retroachievements.org/game/1?a=1&b=2"
        html = comment_html(f"See ({address}), or www.example.com/a_(b).")
        self.assertIn('href="https://retroachievements.org/game/1?a=1&amp;b=2"', html)
        self.assertIn("</a>), or", html)
        self.assertIn('href="https://www.example.com/a_(b)"', html)
        for unsafe in ('<a href="file:///etc/passwd">x</a>', "javascript:alert(1)", "file:///etc/passwd",
                       '<img src="https://example.com/x.png">', "https://"):
            with self.subTest(unsafe):
                self.assertNotIn("<img", comment_html(unsafe))
                self.assertNotIn('href="file', comment_html(unsafe))
                self.assertNotIn('href="javascript', comment_html(unsafe))
        long = "https://example.com/" + "x" * 90
        self.assertIn(f'href="{long}"', comment_html(long))
        self.assertIn("…</a>", comment_html(long))

        text = CommentText(address)
        self.addCleanup(self.dispose, text)
        with patch("trophytracker.ui_detail.comments.QDesktopServices.openUrl") as open_url:
            text.resize(500, 40)
            text.show()
            APP.processEvents()
            QTest.mouseClick(text, Qt.MouseButton.LeftButton, pos=QPoint(30, 20))
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].toString(), address)
            text.linkActivated.emit("file:///etc/passwd")
            open_url.assert_called_once()

    def test_comment_failure_keeps_the_page_usable(self) -> None:
        """PLAN-COMMENT-1, PLAN-LOOK-8."""
        self.cache()
        self.api.error = RequestError("API_GetComments.php failed to connect.")
        page = self.open_game()
        panel = page.comments_panel
        self.wait(lambda: panel.problem.title.text() == "Could not load comments")
        self.assertNotIn("API_", panel.problem.body.text())
        self.assertEqual(page.table.rowCount(), 42)
        self.api.error = None
        panel.problem.findChild(QPushButton).click()
        self.wait(lambda: panel.comments is not None)
        self.assertEqual(panel.note.text(), "No comments yet.")
        self.assertTrue(panel.problem.isHidden())

    def test_rows_open_once_by_mouse_and_describe_themselves(self) -> None:
        """PLAN-GAME-4, PLAN-LOOK-5, GUI-ACCESS-1."""
        page = self.open_game()
        self.assertEqual(page.summaries[True].summary, "34/42 achievements · 390/500 points")
        # The list uses the whole height beside the game panel.
        self.wait(lambda: page.table.mapTo(page, page.table.rect().bottomLeft()).y()
                  >= page.side.geometry().bottom() - 2)
        text = page.table.item(0, 0).data(Qt.ItemDataRole.AccessibleTextRole)
        self.assertIn("points. Unlocked in hardcore.", text)
        with patch.object(self.window, "open_achievement") as opened:
            QTest.mouseClick(page.table.viewport(), Qt.MouseButton.LeftButton,
                             pos=page.table.visualItemRect(page.table.item(1, 0)).center())
        opened.assert_called_once_with(AchievementRoute(GAME, page._rows[1].id))

    def test_cached_offline_uninstalled_and_softcore_only(self) -> None:
        """PLAN-GAME-3, PLAN-GAME-5, PLAN-ACH-2, PLAN-ACH-3, PLAN-LOOK-5."""
        self.api.data["Achievements"]["35"]["DateEarned"] = "2025-01-02 12:00:00"
        self.cache()
        self.api.error = RequestError("Connection unavailable.")
        page = self.open_game()
        self.assertTrue(page.play.isHidden())
        self.assertIn("not in your library", page.installation.text())
        stamp = page.fresh.text()
        page.refresh_button.click()
        self.wait(lambda: "Connection unavailable" in page.problem.body.text())
        self.assertEqual(stamp, page.fresh.text())
        self.assertEqual(page.table.rowCount(), 42)
        page.mode.click()
        page.filter.setCurrentIndex(1)
        self.assertEqual(page.table.rowCount(), 35)
        no_pause = next(index for index, row in enumerate(page._rows) if row.id == 35)
        page.table.setCurrentCell(no_pause, 0)
        with patch("trophytracker.ui_detail.page.QDesktopServices.openUrl") as open_url:
            page.ra.click()
        self.assertEqual(open_url.call_args.args[0].toString(), f"https://retroachievements.org/game/{GAME}")
        with patch("trophytracker.ui_detail.page.QDesktopServices.openUrl") as open_url:
            page.comments.click()
        self.assertEqual(open_url.call_args.args[0].toString(),
                         f"https://retroachievements.org/game/{GAME}/comments")
        QTest.keyClick(page.table, Qt.Key.Key_Return)
        achievement = self.window._active_page()
        self.wait(lambda: achievement.title.text() == "No Pause")
        with patch("trophytracker.ui_detail.page.QDesktopServices.openUrl") as open_url:
            achievement.comments.click()
        self.assertEqual(open_url.call_args.args[0].toString(),
                         "https://retroachievements.org/achievement/35/comments")
        self.assertIn("Softcore · Unlocked · 2025-01-02", achievement.soft_state.text())
        self.assertIn("Hardcore · Locked", achievement.hard_state.text())
        self.assertIn("does not detect unlocks", " ".join(label.text() for label in achievement.findChildren(type(achievement.title))))
        with patch("trophytracker.ui_detail.page.QDesktopServices.openUrl") as open_url:
            achievement.ra.click()
        self.assertEqual(open_url.call_args.args[0].toString(), "https://retroachievements.org/achievement/35")

    def test_hardcore_unlock_reads_naturally_in_softcore_detail(self) -> None:
        """PLAN-GAME-2, PLAN-GAME-4, PLAN-ACH-2, PLAN-ACH-4."""
        page = self.open_game()
        self.assertEqual(page.table.item(0, 3).text(), "Unlocked in hardcore")
        page.table.selectRow(0)
        QTest.keyClick(page.table, Qt.Key.Key_Return)
        hardcore = self.window._active_page()
        self.wait(lambda: hardcore.title.text() == "Achievement 01")
        self.assertEqual(hardcore.pill.text(), "Unlocked in hardcore")
        self.assertEqual(hardcore.soft_state.text(), "Softcore · Unlocked with hardcore")
        self.assertIn("Hardcore · Unlocked · 2026-12-22", hardcore.hard_state.text())
        self.window.back()
        self.wait(lambda: self.window._active_page() is page)

        page.mode.click()
        self.assertEqual(page.summaries[False].summary, "34/42 achievements · 390/500 points")
        self.assertEqual(page._rows[0].id, 1)
        self.assertEqual(page.table.item(0, 3).text(), "Unlocked with hardcore")
        page.table.selectRow(0)
        QTest.keyClick(page.table, Qt.Key.Key_Return)
        softcore = self.window._active_page()
        self.wait(lambda: softcore.title.text() == "Achievement 01")
        self.assertEqual(softcore.pill.text(), "Unlocked with hardcore")
        self.assertEqual(softcore.soft_state.text(), "Softcore · Unlocked with hardcore")
        self.assertIn("Hardcore · Unlocked · 2026-12-22", softcore.hard_state.text())
        self.assertNotIn("Unavailable", softcore.soft_state.text())
        self.assertNotIn("No unlock date", softcore.soft_state.text())
        self.assertEqual(softcore.game_info.text().splitlines()[1], "Softcore · Unlocked with hardcore")
        self.assertIn("Unlocked for Alice", softcore.account_progress.text())

    def test_cold_offline_and_authentication_feedback(self) -> None:
        """PLAN-GAME-5, PLAN-GAME-6."""
        self.window.resize(1024, 720)
        self.api.error = AuthenticationError("Failed")
        self.window.open_game(GameRoute(GAME))
        page = self.window._active_page()
        self.wait(lambda: "not available offline" in page.problem.body.text())
        self.assertIn("Check its API key", page.problem.body.text())
        self.assertFalse(page.accounts.isHidden())
        self.assertTrue(page.retry.isHidden())
        self.assertTrue(page.empty.isHidden())
        self.assertEqual(page.summaries[True].summary, "Progress not loaded yet")
        self.assertEqual([page.filter.itemText(index) for index in range(page.filter.count())],
                         ["All", "Unlocked", "Missing"])
        self.assertIsNone(self.app.progress.game_detail(self.alice, GAME))

    def test_partial_unknown_summary_never_shows_zero(self) -> None:
        """PLAN-GAME-6."""
        self.api.data["Achievements"]["1"].pop("Points")
        self.cache()
        self.api.error = RequestError("Offline")
        page = self.open_game()
        self.assertIn("achievements", page.summaries[True].summary)
        self.assertIn("Points unavailable", page.summaries[True].summary)
        self.assertNotIn("/0 points", page.summaries[True].summary)
        self.assertNotIn("Unavailable/Unavailable", page.summaries[True].summary)
        self.assertEqual(summary_text(34, 42, None, 500), "34/42 achievements · Points unavailable")
        self.assertEqual(summary_text(None, None, 100, 500), "Achievements unavailable · 100/500 points")
        self.assertEqual(summary_text(None, None, None, None), "Progress not loaded yet")

    def test_event_opening_loads_counts_and_keeps_unknown_progress_when_offline(self) -> None:
        """PLAN-NET-4: a cold event's counts stay unknown until its on-demand lookup succeeds."""
        self.app.catalog.save_consoles((Console(101, "Events"),))
        self.app.catalog.save_games((Game(91, 101, "Community Event"),))
        self.api.error = RequestError("Offline")
        self.window.open_game(GameRoute(91))
        page = self.window._active_page()
        self.wait(lambda: "Offline" in page.problem.body.text())
        self.assertEqual(page.event_progress.text(), "Event progress unknown")
        self.assertEqual(self.api.calls[-1][2], {"u": "Alice", "g": 91})
        self.api.error = None
        self.api.data = {"ID": 91, "NumAwardedToUser": 0, "NumAchievements": 12}
        page.refresh_button.click()
        self.wait(lambda: "0/12 achievements" in page.event_progress.text())
        self.assertEqual(page.empty.title.text(), "Achievement list unavailable.")
        self.assertEqual(len(self.api.calls), 2)

    def test_game_cover_uses_library_request_and_console_placeholder(self) -> None:
        """PLAN-GAME-2, LIB-30."""
        path = self.rom()
        page = self.open_game()
        self.assertIn("SNES", page.cover.text())
        requests = [call.args[0] for call in self.art.load.call_args_list
                    if call.args[0].kind == "rom"]
        self.assertTrue(requests)
        request = requests[-1]
        copy = self.app.roms.by_path(self.alice, path)
        self.assertEqual(request.game, self.app.catalog.game(GAME))
        self.assertEqual(request.rom, copy)
        self.assertEqual(request.console_name, "Super Nintendo")
        self.assertEqual(request.title, "Super Metroid")

    def test_progress_failure_hides_endpoint_name(self) -> None:
        """SYNC-06, PLAN-GAME-5."""
        self.cache()
        for error, expected in (
            (RequestError("API_GetGameInfoAndUserProgress.php failed to connect."),
             "RetroAchievements failed to connect."),
            (RateLimitError("API_GetGameInfoAndUserProgress.php was rate limited."),
             "RetroAchievements was rate limited."),
        ):
            with self.subTest(error=error):
                self.api.error = error
                page = self.open_game()
                page.refresh_button.click()
                self.wait(lambda: expected in page.problem.body.text())
                self.assertNotIn("API_", page.problem.body.text())
                self.assertNotIn(".php", page.problem.body.text())

    def test_emulator_configuration_and_visible_badge_budget(self) -> None:
        """PLAN-GAME-3, PLAN-GAME-6."""
        self.rom()
        page = self.open_game()
        self.wait(lambda: not page.table._pending and any(
            call.args[0].kind == "award" for call in self.art.load.call_args_list))
        badges = [call.args[0] for call in self.art.load.call_args_list if call.args[0].kind == "award"]
        self.assertLess(len(badges), 42)
        self.assertTrue(page.play.isHidden())
        self.assertTrue(page.configure.isVisible())
        with patch.object(self.window, "configure_emulator") as configure:
            page.configure.click()
        configure.assert_called_once_with(3)

    def test_account_switch_drops_nested_details(self) -> None:
        """PLAN-GAME-1, PLAN-ACH-1, GUI-ACCT-4."""
        self.open_game()
        self.window.open_achievement(AchievementRoute(GAME, 35))
        bob = self.app.accounts.get(self.add_account("Bob"))
        self.window._change_display(bob, home=True)
        self.assertEqual(self.window._details, [])
        self.assertEqual(self.window.display().account, bob)
        self.assertEqual(self.window._destination, "home")

    def test_available_copy_launch_and_add_to_list(self) -> None:
        """PLAN-GAME-3, PLAN-ACH-3."""
        self.rom()
        self.app.emulators.save(EmulatorConfig(3, self.paths.root / "fake-emulator"))
        backlog = self.app.lists.create(self.alice, "Backlog")
        page = self.open_game()
        page.add.click()
        from PySide6.QtWidgets import QMenu
        self.wait(lambda: bool(page.add.findChildren(QMenu)))
        menu = page.add.findChild(QMenu)
        next(action for action in menu.actions() if action.text() == "Backlog").trigger()
        menu.close()
        self.wait(lambda: page.status.text() == "Game added to list.")
        self.assertEqual(self.app.lists.memberships(self.alice, GAME), (backlog.id,))
        from trophytracker.errors import LaunchError
        with patch.object(self.launch, "play_game", side_effect=LaunchError("Could not start emulator.")) as play:
            page.play.click()
            self.wait(lambda: page.status.text() == "Could not start emulator.")
        play.assert_called_once_with(self.alice, GAME)
        self.assertTrue(page.configure.isVisible())

    def test_catalog_and_list_activation_preserve_existing_actions(self) -> None:
        """PLAN-GAME-1, GUI-EXP-7."""
        from trophytracker.ui_catalog.table import GameTable
        from trophytracker.domain import CatalogRow
        shell = Mock()
        row = CatalogRow(self.app.catalog.game(GAME), None, False)
        for explorer in (True, False):
            table = GameTable(explorer, self.services, shell)
            self.addCleanup(self.dispose, table)
            table.resize(740, 300)
            table.show()
            table.replace((row,), {3: "Super Nintendo"})
            table.setCurrentIndex(table.rows.index(0, 0))
            actions = Mock()
            table.action_requested.connect(actions)
            QTest.keyClick(table, Qt.Key.Key_Return)
            shell.open_game.assert_called_once_with(GameRoute(GAME))
            shell.reset_mock()
            QTest.keyClick(table, Qt.Key.Key_Space)
            actions.assert_called_once_with(GAME)
            pos = table.visualRect(table.currentIndex()).center()
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            if explorer:
                QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            shell.open_game.assert_called_once_with(GameRoute(GAME))
            shell.reset_mock()
            table.open_selected()
            shell.open_game.assert_called_once_with(GameRoute(GAME))
            shell.reset_mock()

    def test_return_retains_achievement_scroll_and_filter(self) -> None:
        """PLAN-ACH-1."""
        page = self.open_game()
        page.mode.click()
        page.sort.setCurrentIndex(2)
        page.table.setCurrentCell(21, 0)
        scroll = page.table.verticalScrollBar()
        scroll.setValue(900)
        previous = scroll.value()
        self.assertGreater(previous, 0)
        QTest.keyClick(page.table, Qt.Key.Key_Return)
        achievement = self.window._active_page()
        self.wait(lambda: achievement.local is not None)
        achievement.back_button.click()
        self.wait(lambda: page._read is None)
        self.assertEqual(scroll.value(), previous)
        self.assertEqual(page.table.currentRow(), 21)
        self.assertEqual((page.hardcore, page.sort.currentIndex()), (False, 2))

    def test_library_click_enter_and_menu_keep_play_separate(self) -> None:
        """PLAN-GAME-1, PLAN-GAME-3."""
        from trophytracker.ui_library import create_library
        shell = Mock()
        shell.display.return_value = self.window.display()
        self.rom()
        page = create_library(self.services, shell)
        self.addCleanup(self.dispose, page)
        page.resize(800, 640)
        page.show()
        page.content_stack.setCurrentWidget(page.grid)
        entries = self.app.roms.entries(self.alice)
        page.grid.set_data(entries, {3: "Super Nintendo"}, {3})
        APP.processEvents()
        with patch.object(page, "_play_entry") as play:
            QTest.mouseClick(page.grid.viewport(), Qt.MouseButton.LeftButton,
                             pos=page.grid.play_rect(0).center())
        play.assert_called_once_with(entries[0])
        shell.open_game.assert_not_called()

        QTest.mouseClick(page.grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=page.grid.card_rect(0).topLeft() + QPoint(24, 24))
        shell.open_game.assert_called_once_with(GameRoute(GAME))
        shell.open_game.reset_mock()
        QTest.keyClick(page.grid, Qt.Key.Key_Return)
        shell.open_game.assert_called_once_with(GameRoute(GAME))
        shell.open_game.reset_mock()
        menu = page.build_context_menu(0)
        next(action for action in menu.actions() if action.text() == "View achievements").trigger()
        shell.open_game.assert_called_once_with(GameRoute(GAME))

    def test_continue_playing_row_and_button_route_in_app(self) -> None:
        """PLAN-GAME-1 and PLAN-LOOK-3: the redesigned Home still opens game detail."""
        from trophytracker.ui_catalog import create_explorer
        from trophytracker.ui_home import create_home
        from trophytracker.ui_home.home import _HomeData
        from trophytracker.ui_shell.components import TitleLink
        shell = Mock()
        shell.display.return_value = self.window.display()
        self.rom()
        page = create_home(self.services, shell, create_explorer(self.services, shell))
        self.addCleanup(self.dispose, page)
        entries = self.app.roms.entries(self.alice)
        row = page._continue_row(entries[0], _HomeData(None, entries, {3: "Super Nintendo"},
                                                      frozenset(), 0, 0, 0, ()))
        self.addCleanup(self.dispose, row)
        row.show()
        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
        shell.open_game.assert_called_once_with(GameRoute(GAME))
        shell.open_game.reset_mock()
        details = next(button for button in row.findChildren(TitleLink)
                       if button.accessibleName() == f"View achievements for {entries[0].title}")
        self.assertEqual(details.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        QTest.keyClick(details, Qt.Key.Key_Space)
        shell.open_game.assert_called_once_with(GameRoute(GAME))
