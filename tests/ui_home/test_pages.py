"""Baseline Home and Awards GUI requirements using only temporary local data."""
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel, QScrollArea

from tests.support import FoundationTest, NOW
from trophytracker.artwork import ArtRequest, ArtworkImage
from trophytracker.domain import (
    Achievement, AchievementOfTheWeek, Award, Completion, Console, EmulatorConfig, Fingerprint, Game, Notification, ProfileStats,
)
from trophytracker.errors import RequestError, TrackerError, ValidationError
from trophytracker.jobs import Cancellation, JobContext, JobSnapshot, JobState
from trophytracker.launch import LocalSession, MissingEmulatorError, MissingRomError
from trophytracker.library import Library
from trophytracker.sync import ActivityCard, ActivityResult, LiveAchievement, NowPlayingResult
from trophytracker.ui_home import create_awards, create_home
from trophytracker.ui_home.home import _award_style, _freshness
from trophytracker.ui_shell.ports import Display, GameRoute, Page, Services
from trophytracker.ui_shell.theme import apply_theme
from trophytracker.ui_shell.times import exact_time, relative_time

ASSETS = Path(__file__).resolve().parents[2] / "assets"


class Explorer(Page):
    query_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.query = ""
        self.reload = Mock()
        self.refresh = Mock()
        self.filter_state = "installed"
        self.search = Mock()

    def set_query(self, text):
        self.query = text
        self.query_changed.emit(text)


class Shell:
    def __init__(self, foundation):
        self.foundation = foundation
        self.current = Display(None, 0)
        self.dispatch = []
        self.jobs = []
        self.navigate = Mock()
        self.open_detail = Mock()
        self.open_game = Mock()
        self.back = Mock()
        self.notify_changes = Mock()
        self.configure_emulator = Mock()

    def display(self):
        return self.current

    def submit(self, work, success, failure, *, display=None):
        token = Cancellation()
        self.dispatch.append((work, success, failure, display, token))
        return token

    def drain(self):
        while self.dispatch:
            work, success, failure, display, token = self.dispatch.pop(0)
            try:
                result = work(token)
            except TrackerError as error:
                if display == self.current and not token.cancelled:
                    failure(error)
            else:
                if display == self.current and not token.cancelled:
                    success(result)

    def coordinate(self, name, work, success, failure, *, display):
        self.jobs.append((name, work, success, failure, display))
        return SimpleNamespace(id=len(self.jobs))


class PagesTest(FoundationTest):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.account_id = self.add_account()
        self.shell = Shell(self.app)
        self.sync = Mock()
        self.sync.activity.return_value = ActivityResult((), NOW, False, False, 180)
        self.sync.now_playing.return_value = NowPlayingResult("inactive", None, None, None, (), NOW)
        self.art = Mock()
        self.art.load.return_value = None
        self.launch = Mock()
        self.launch.session.return_value = None
        self.library = Library(self.app, Mock())
        self.services = Services(self.app, self.library, self.sync, self.art, self.launch, Mock())
        self.explorer = Explorer()
        self.home = create_home(self.services, self.shell, self.explorer)
        self.manage(self.home)

    def manage(self, page):
        self.addCleanup(self.dispose, page)
        return page

    def dispose(self, page):
        page.set_visible(False)
        page.close()
        page.deleteLater()
        self.qt.processEvents()

    def display(self, account_id=None):
        self.shell.current = Display(self.app.accounts.get(account_id) if account_id else None,
                                     self.shell.current.generation + 1)
        self.home.set_display(self.shell.current)

    def labels(self, widget):
        return [label.text() for label in widget.findChildren(QLabel) if not label.isHidden()]

    def indexed(self, name, game=None, *, exists=True, folder=None):
        path = (folder or self.paths.root) / name
        if exists:
            path.write_bytes(b"fake rom")
        return self.app.roms.save_scan(self.account_id, path, 1, None, Fingerprint(8, 0), NOW, game)

    def test_home_no_account_and_freshness_thresholds(self):
        """GUI-HOME-1/4/11/14, GUI-STATE-1 and GUI-STATE-3."""
        self.assertEqual(self.home._fresh.text(), "No account selected")
        self.assertFalse(self.home._sync_button.isEnabled())
        self.assertIn("Choose or add an account to see your library.", self.labels(self.home))
        self.assertIn("Select an account to track achievements", self.labels(self.home))
        self.assertEqual(_freshness(None, NOW), "Never synced")
        for seconds, expected in [(59, "just now"), (60, "1 min ago"), (3599, "59 min ago"),
                                  (3600, "1 h ago"), (86399, "23 h ago"), (86400, "on 2026-12-22")]:
            self.assertEqual(_freshness(NOW - timedelta(seconds=seconds), NOW), f"Last synced {expected}")

    def test_metrics_and_adaptive_panels(self):
        """PLAN-LOOK-3 and GUI-HOME-4/12: four metrics and responsive panel pairs."""
        stats = ProfileStats(points=12480, true_points=41200, games_beaten=7, games_mastered=3,
                             average=63.25, synced_at=datetime.now(UTC))
        self.app.progress.save_profile(self.account_id, stats, (), ())
        self.display(self.account_id)
        self.home.refresh()
        self.shell.drain()
        self.assertEqual([card.accessibleName().split(", ", 1)[1] for card in self.home._metrics],
                         ["12,480, Hardcore", "41,200, Weighted by rarity", "7", "3, 63.2% average completion"])
        self.home.resize(804, 720)
        self.home.show()
        self.qt.processEvents()
        self.assertEqual(self.home._pair.direction(), QBoxLayout.Direction.LeftToRight)
        self.assertEqual(len({card._value.y() for card in self.home._metrics}), 1)
        self.home.resize(740, 800)
        self.qt.processEvents()
        self.assertEqual(self.home._pair.direction(), QBoxLayout.Direction.TopToBottom)

    def test_explorer_controls_and_preservation(self):
        """PLAN-LOOK-2/3, GUI-HOME-6/7 and GUI-ACCT-4 preserve the embedded explorer."""
        self.home._search.setText("  ")
        self.assertFalse(self.home._expanded)
        self.home.open_explorer()
        self.assertTrue(self.home._expanded)
        self.assertEqual(self.explorer.query, "  ")
        self.explorer.search.hide.assert_called_once_with()
        self.home._search.setText("mario")
        self.explorer.query_changed.emit("metroid")
        self.assertEqual(self.home._search.text(), "metroid")
        self.home.set_visible(False)
        self.home.set_visible(True)
        self.assertTrue(self.home._expanded)
        self.assertEqual(self.explorer.filter_state, "installed")
        self.home.reset_root()
        self.assertFalse(self.home._expanded)
        self.assertEqual(self.home._search.text(), "")
        self.home.open_explorer("new")
        self.display(self.account_id)
        self.assertFalse(self.home._expanded)
        self.assertEqual(self.explorer.query, "")
        self.home.open_explorer("new")
        self.home._back.click()
        self.assertFalse(self.home._expanded)

    def test_profile_sync_busy_failure_success_and_safe_purge(self):
        """GUI-HOME-2/3 and GUI-STATE-4/5, including unreachable ROM roots."""
        self.app.catalog.save_consoles((Console(1, "Mega Drive"),))
        reachable = self.paths.root / "reachable"
        reachable.mkdir()
        unreachable = self.paths.root / "unreachable"
        self.app.roms.save_folder(self.account_id, reachable, 1)
        self.app.roms.save_folder(self.account_id, unreachable, 1)
        missing = self.indexed("missing.rom", exists=False, folder=reachable)
        untouched = self.indexed("temporary.rom", exists=False, folder=unreachable)
        self.display(self.account_id)
        self.home.set_visible(True)
        self.home.refresh()
        self.shell.drain()
        _, work, done, _, _ = self.shell.jobs.pop()
        ctx = JobContext(self.account_id, Cancellation(), Mock())
        done(work(ctx))
        self.sync.profile.assert_called_with(ctx, force=False)
        self.shell.drain()
        with patch.object(type(self.app.jobs), "active", return_value=JobSnapshot(5, "Library scan", None, JobState.RUNNING)):
            self.home._header()
            self.assertFalse(self.home._sync_button.isEnabled())
            self.assertIn("Library scan", self.home._feedback.text())
            self.home.refresh()
            self.shell.drain()
            self.assertEqual(self.shell.jobs, [])
        self.home._header()
        self.home._sync_button.click()
        self.assertEqual(self.home._sync_button.text(), "Syncing…")
        _, _, _, failed, _ = self.shell.jobs.pop()
        failed(RequestError("Offline"))
        self.assertIn("Saved data", self.home._sync_message.body.text())
        self.assertEqual(self.home._sync_message.toolTip(), "Offline")
        self.home._sync_button.click()
        _, work, done, _, _ = self.shell.jobs.pop()
        done(work(ctx))
        self.shell.drain()
        self.sync.profile.assert_called_with(ctx, force=True)
        self.sync.activity.assert_not_called()
        self.assertEqual([copy.id for copy in self.app.roms.copies(self.account_id)], [untouched.id])
        self.assertNotEqual(missing.id, untouched.id)

    def test_continue_order_unknown_progress_and_guarded_play(self):
        """GUI-HOME-8/9/10, GUI-STATE-3 and GUI-WIN-5, Home acceptance order."""
        self.app.catalog.save_consoles((Console(1, "Mega Drive"),))
        self.app.catalog.save_games((Game(10, 1, "Finished"), Game(11, 1, "Unfinished"),
                                     Game(12, 1, "Unknown")))
        self.indexed("finished.rom", 10)
        self.indexed("unfinished.rom", 11)
        self.indexed("unknown.rom", 12)
        loose = self.indexed("Unmatched.rom")
        self.app.roms.record_launch(self.account_id, loose.id, NOW)
        self.app.progress.save_completions(self.account_id, (Completion.from_counts(10, 12, 12),
                                                           Completion.from_counts(11, 0, 12)))
        self.display(self.account_id)
        self.home.refresh()
        self.shell.drain()
        self.assertEqual([row.title for row in self.home._data.entries],
                         ["Unmatched", "Unfinished", "Unknown", "Finished"])
        self.assertIn("No catalog match · Progress unavailable", self.labels(self.home))
        self.assertTrue(any(item.accessibleName() == "0/12 achievements"
                            for item in self.home.findChildren(QLabel)))
        play = next(widget for widget in self.home.findChildren(type(self.home._sync_button))
                    if widget.accessibleName() == "Play Unmatched")
        self.assertFalse(play.isEnabled())
        self.assertIn("Configure an emulator in Settings.", self.labels(self.home))
        self.app.emulators.save(EmulatorConfig(1, self.paths.root / "fake-emulator"))
        self.home.data_changed(frozenset({"emulators"}))
        self.shell.drain()
        play = [widget for widget in self.home.findChildren(type(play))
                if widget.accessibleName() == "Play Unmatched" and widget.isEnabled()][0]
        self.launch.play_copy.return_value = SimpleNamespace(recency_saved=False)
        play.click()
        self.shell.drain()
        self.launch.play_copy.assert_called_once_with(self.account_id, loose.id)
        self.home._forget(loose.id)
        self.shell.drain()
        self.assertTrue(loose.path.is_file())

    def test_requested_activity_stream_failure_and_account_change(self):
        """PLAN-NET-1, GUI-HOME-12, GUI-ACCT-4 and GUI-STATE-2/5."""
        self.display(self.account_id)
        self.home.set_visible(True)
        self.home.refresh()
        self.home._tick()
        self.shell.drain()
        self.sync.activity.assert_not_called()
        panel = self.home._activity
        self.assertIn("Never updated", panel._updated_at.text())
        panel.refresh.click()
        panel.refresh.click()
        self.assertEqual(len(self.shell.dispatch), 1)
        card = ActivityCard("Friend", last_seen=NOW.astimezone(timezone(timedelta(hours=-3))),
                            game_id=10, game_title="Test game", console_name="NES", earned=2, total=10,
                            played_seconds=3900, presence="Level 2")
        work, done, _, _, token = self.shell.dispatch.pop()
        self.sync.activity.side_effect = lambda *args, publish, **kwargs: (
            publish(card) or ActivityResult((card,), NOW, False, False, 180))
        result = work(token)
        panel.drain()
        self.assertIn("Friend", self.labels(panel))
        self.assertIn("2026-12-23 12:00 UTC", [item.toolTip() for item in panel.findChildren(QLabel)])
        self.assertIn("2/10 achievements · Played 1h05m", self.labels(panel))
        done(result)
        self.assertIn("Updated 2026-12-23 12:00 UTC", panel._updated_at.toolTip())
        panel.drain()
        self.assertEqual(self.shell.dispatch, [])
        self.sync.activity.side_effect = RequestError("Offline")
        panel.refresh.click()
        self.shell.drain()
        self.assertIn("Unable to refresh", panel._message.title.text())
        self.assertIn("Friend", self.labels(panel))
        self.assertIn("Updated 2026-12-23 12:00 UTC", panel._updated_at.toolTip())
        panel.refresh.click()
        _, stale, _, _, _ = self.shell.dispatch.pop()
        self.display(self.add_account("Bob"))
        stale(result)
        self.assertNotIn("Friend", self.labels(panel))

    def test_now_playing_aggregates_and_keeps_cached_data(self):
        """GUI-HOME-14/15/16 and GUI-STATE-2/5."""
        first = LiveAchievement(Achievement(1, 10, "First", "Description", 10), NOW, True)
        later = LiveAchievement(Achievement(2, 10, "Later", "Other", 5), NOW + timedelta(seconds=1))
        locked = LiveAchievement(Achievement(3, 10, "Locked", "Secret", 15))
        self.sync.now_playing.return_value = NowPlayingResult(
            "local", 10, "Playing game", "At home", (first, locked, later), NOW, new_unlocks=("Later",))
        self.display(self.account_id)
        self.home.set_visible(True)
        self.assertFalse(self.home._now._refresh.isEnabled())
        self.shell.drain()
        panel = self.home._now
        self.assertIn("Playing game", self.labels(panel))
        self.assertIn("2/3", self.labels(panel))
        self.assertEqual(panel._counts.accessibleName(), "2/3 achievements · 66.7% unlocked")
        self.assertTrue(panel._tabs.isHidden())
        panel._details.click()
        self.assertIn("15/30 points · 1 hardcore unlocked · 10 hardcore points", self.labels(panel))
        self.assertEqual(panel._tabs.tabText(0), "Locked (1)")
        self.assertEqual(panel._tabs.tabText(1), "Unlocked (2)")
        self.assertEqual(panel._lists[1].item(0).text(), "Later · 5 points")
        self.assertEqual(panel._lists[1].item(1).toolTip(), "Description")
        self.assertIn("Hardcore", panel._lists[1].item(1).text())
        self.assertIn("New unlocks: Later", self.labels(panel))
        self.sync.now_playing.side_effect = RequestError("Offline")
        panel._refresh.click()
        self.shell.drain()
        self.assertIn("Refresh failed", panel._message.title.text())
        self.assertIn("2 minutes", panel._message.body.text())
        self.assertEqual(panel._tabs.tabText(1), "Unlocked (2)")
        self.display()
        self.assertTrue(panel._tabs.isHidden())

    def test_session_duration_requires_the_active_local_launch(self):
        """PLAN-LOOK-3: a matching local launch has a duration and remote activity does not."""
        self.launch.session.return_value = LocalSession(
            self.account_id, 1, 10, "Test game", NOW - timedelta(minutes=42), 7)
        self.sync.now_playing.return_value = NowPlayingResult("local", 10, "Test game", None, (), NOW)
        self.display(self.account_id)
        self.home.set_visible(True)
        self.shell.drain()
        panel = self.home._now
        self.assertIn("· session 42 min", self.labels(panel))
        self.assertFalse(panel._live.isHidden())

        self.sync.now_playing.return_value = NowPlayingResult("remote", 11, "Remote game", None, (), NOW)
        panel._refresh.click()
        self.shell.drain()
        self.assertTrue(panel._live.isHidden())
        self.assertEqual(panel._session.text(), "· Recent RA activity")
        self.assertIn("Remote game", self.labels(panel))

    def test_long_panels_expand_in_place(self):
        """PLAN-LOOK-3 and GUI-HOME-8/12: previews are short and nothing is unreachable."""
        self.app.catalog.save_consoles((Console(1, "Mega Drive"),))
        self.app.catalog.save_games(tuple(Game(i, 1, f"Game {i}") for i in range(10, 18)))
        for i in range(10, 18):
            self.indexed(f"{i}.rom", i)
        self.display(self.account_id)
        self.home.refresh()
        self.shell.drain()
        self.assertEqual(self.home._continue_rows.count(), 5)
        self.assertEqual(self.home._all_games.text(), "Show all (8)")
        self.home._all_games.click()
        self.assertEqual(self.home._continue_rows.count(), 8)
        self.home._all_games.click()
        self.assertEqual(self.home._continue_rows.count(), 5)

        cards = tuple(ActivityCard(f"User {i}", last_seen=NOW, game_id=None, game_title=None, console_name=None,
                                   earned=None, total=None, played_seconds=None, presence=None)
                      for i in range(5))
        panel = self.home._activity
        self.sync.activity.side_effect = None
        self.sync.activity.return_value = ActivityResult(cards, NOW, False, False, 180)
        self.home.set_visible(True)
        panel.refresh.click()
        self.shell.drain()
        self.assertNotIn("User 4", self.labels(panel))
        panel._show_all.click()
        self.assertIn("User 4", self.labels(panel))
        self.display()
        self.assertTrue(panel._show_all.isHidden())

    def test_dashboard_fits_the_minimum_window(self):
        """PLAN-LOOK-3: the dashboard is not cut off beside the sidebar at 1024 px."""
        self.sync.now_playing.return_value = NowPlayingResult(
            "local", 10, "Playing game", "At home",
            tuple(LiveAchievement(Achievement(i, 10, "A", "", 1), NOW, True) for i in range(100)), NOW)
        self.launch.session.return_value = LocalSession(
            self.account_id, 1, 10, "Playing game", NOW - timedelta(minutes=42), 7)
        awards = tuple(Award(f"Winter Marathon {i}", kind="Mastery/Completion") for i in range(4))
        self.app.progress.save_profile(self.account_id, ProfileStats(points=1_234_567, synced_at=NOW), (), awards)
        self.addCleanup(self.qt.setStyleSheet, self.qt.styleSheet())
        apply_theme(self.qt, ASSETS)
        self.home.resize(804, 720)
        self.home.show()
        self.display(self.account_id)
        self.home.set_visible(True)
        self.home.refresh()
        self.shell.drain()
        for _ in range(5):
            self.qt.processEvents()
        areas = [area for area in self.home.findChildren(QScrollArea) if area.isVisible()]
        self.assertTrue(areas)
        for area in areas:
            self.assertLessEqual(area.widget().width(), area.viewport().width())

    def test_award_tiles_name_the_reported_kind(self):
        """PLAN-LOOK-3: award colours have text and never invent a tier."""
        self.assertEqual(_award_style(Award("A", event=True)), ("badgeTurquoise", "Event"))
        self.assertEqual(_award_style(Award("B", kind="Mastery/Completion")), ("badgeGold", "Mastery"))
        self.assertEqual(_award_style(Award("C", kind="Game Beaten")), ("badgeSilver", "Game beaten"))
        self.assertEqual(_award_style(Award("D", kind="Patreon Supporter")), ("badgeBronze", "Patreon Supporter"))

    def test_relative_times(self):
        """GUI-HOME-12: brief dates keep an exact UTC time."""
        for age, expected in ((timedelta(seconds=-5), "just now"), (timedelta(minutes=5), "5 min ago"),
                              (timedelta(hours=3), "3 h ago"), (timedelta(days=1), "yesterday"),
                              (timedelta(days=6), "6 days ago"), (timedelta(days=7), "2026-12-16")):
            self.assertEqual(relative_time(NOW - age, NOW), expected)
        self.assertEqual(exact_time(NOW.astimezone(timezone(timedelta(hours=-3)))), "2026-12-23 12:00 UTC")

    def test_awards_counts_new_progress_and_mark_read(self):
        """PLAN-NET-4, GUI-HOME-17, GUI-AWD-1/2/3/4/5 and GUI-SHELL-7."""
        self.app.catalog.save_consoles((Console(101, "Events"),))
        self.app.catalog.save_games(tuple(Game(i, 101, f"Event {i}") for i in range(20, 24)))
        self.app.progress.save_profile(
            self.account_id, ProfileStats(synced_at=NOW),
            (Completion.from_counts(20, 4, 12), Completion.from_counts(21, 0, 12)),
            tuple(Award(f"Badge {i}", f"/Badge/{i}.png") for i in range(6))
            + (Award("Award A", event=True), Award("Award B", event=True)))
        self.app.progress.save_achievement_of_the_week(AchievementOfTheWeek("Weekly", "Weekly game", None, NOW))
        for i in (20, 21):
            self.app.progress.save_notice(self.account_id, Notification("event", i, f"Event {i}", NOW))
        self.display(self.account_id)
        self.home.refresh()
        self.shell.drain()
        self.assertEqual(self.home._unread.text(), "2 unread events")
        self.home._award_button.click()
        page = self.manage(self.shell.open_detail.call_args.args[0])
        page.set_visible(True)
        page.refresh()
        self.shell.drain()
        self.assertEqual([page._tabs.tabText(i) for i in range(3)], ["Badges (6)", "Event awards (2)", "Events (4)"])
        self.assertIn("Event 20", page._notice.text())
        self.assertIn("Event 21", page._notice.text())
        view = page._views[2]
        self.assertTrue(view.item(0).text().startswith("NEW"))
        self.assertIn("4/12 achievements", view.item(0).data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertEqual(view.count(), 1)
        self.assertIn("Weekly game", page._weekly.text())
        self.assertIn("2026-12-23", page._weekly.text())
        self.assertEqual([page._all_events.item(i).text() for i in range(4)], [f"Event {i}" for i in range(20, 24)])
        self.assertTrue(page._all_events.item(1).font().bold())
        page._all_events.itemClicked.emit(page._all_events.item(1))
        self.shell.open_game.assert_called_once_with(GameRoute(21))
        page._mark.click()
        self.shell.drain()
        self.assertTrue(page._notice.isHidden())
        self.assertTrue(self.home._unread.isHidden())
        self.assertFalse(view.item(0).text().startswith("NEW"))
        self.assertFalse(page._all_events.item(1).font().bold())
        self.assertEqual(self.app.progress.notices(self.account_id, unread_only=True), ())
        self.assertIn("Alt+Left", page.findChildren(type(self.home._sync_button))[0].toolTip())

    def test_award_artwork_is_demand_loaded_and_failed_images_are_cached(self):
        """GUI-AWD-2 and GUI-STATE-1."""
        page = self.manage(create_awards(self.services, self.shell))
        self.assertIn("Choose an account", page._account.text())
        self.assertEqual(page._tabs.tabText(2), "Events (0)")
        self.display(self.account_id)
        page.set_display(self.shell.current)
        self.app.progress.save_profile(self.account_id, ProfileStats(), (),
                                       tuple(Award(f"Award {i}", f"/Badge/{i}.png") for i in range(60)))
        page.set_visible(True)
        page.refresh()
        self.shell.drain()
        self.art.load.assert_not_called()
        page.resize(460, 420)
        page.show()
        self.qt.processEvents()
        self.shell.drain()
        self.assertGreater(self.art.load.call_count, 0)
        self.assertLess(self.art.load.call_count, 60)
        count = self.art.load.call_count
        page._views[0].viewport().repaint()
        self.shell.drain()
        self.assertEqual(self.art.load.call_count, count)
        page._tabs.setCurrentIndex(2)
        self.qt.processEvents()
        self.assertIn("Sync Catalog and Profile", page._empty[2].text())

    def test_activity_omits_unavailable_counts_but_shows_known_zero(self):
        """GUI-HOME-12 and SYNC-44: only available count pairs are displayed."""
        self.display(self.account_id)
        panel = self.home._activity
        unknown = ActivityCard("Unknown", game_id=20, total=12, played_seconds=3600)
        zero = ActivityCard("Zero", game_id=21, earned=0, total=15)
        self.sync.activity.return_value = ActivityResult((unknown, zero), NOW, False, False, 180)
        panel.refresh.click()
        self.shell.drain()
        self.assertEqual([text for text in self.labels(panel) if " achievements" in text],
                         ["0/15 achievements"])
        self.assertIn("Played 1h00m", self.labels(panel))

    def test_partial_activity_keeps_zero_counts(self):
        """PLAN-NET-1 and SYNC-44/46: partial refresh preserves known same-game progress."""
        self.display(self.account_id)
        panel = self.home._activity
        other = ActivityCard("Earlier", last_seen=NOW - timedelta(minutes=15))
        old = ActivityCard("Later", last_seen=NOW, game_id=20, game_title="Test", console_name="NES",
                           earned=0, total=12)
        self.sync.activity.return_value = ActivityResult((other, old), NOW, False, False, 180)
        panel.refresh.click()
        self.shell.drain()
        caption = self.labels(panel)
        self.assertLess(caption.index("Later"), caption.index("Earlier"))
        fresh = ActivityCard("Later", last_seen=NOW, game_id=20, game_title="Test", console_name="NES",
                             presence="New presence")
        self.sync.activity.return_value = ActivityResult((fresh, other), NOW, True, False, 360)
        panel.refresh.click()
        self.shell.drain()
        self.assertIn("partially updated", panel._message.title.text())
        self.assertIn("0/12 achievements", self.labels(panel))
        self.assertIn("New presence", self.labels(panel))
        self.sync.activity.return_value = ActivityResult((old,), NOW, False, False, 180)
        panel.refresh.click()
        self.shell.drain()
        self.assertTrue(panel._message.isHidden())
        self.assertNotIn("Earlier", self.labels(panel))

    def test_launch_guard_and_cover_picker_failure(self):
        """GUI-HOME-10, GUI-DLG-1/2 and GUI-STATE-5 with missing file and bad image."""
        self.app.catalog.save_consoles((Console(1, "NES"),))
        self.app.emulators.save(EmulatorConfig(1, self.paths.root / "fake-emulator"))
        copy = self.indexed("Unmatched.rom")
        self.display(self.account_id)
        self.home.refresh()
        self.shell.drain()
        play = next(widget for widget in self.home.findChildren(type(self.home._sync_button))
                    if widget.accessibleName() == "Play Unmatched")
        with patch.object(self.home, "_confirm", return_value=True):
            self.launch.play_copy.side_effect = MissingEmulatorError(1)
            play.click()
            self.shell.drain()
            self.shell.configure_emulator.assert_called_once_with(1)
        invalid = self.paths.root / "invalid.png"
        invalid.write_bytes(b"not an image")
        self.art.choose_cover.side_effect = ValidationError("Could not read the file as an image.")
        with patch("trophytracker.ui_home.home.QFileDialog.getOpenFileName",
                   return_value=(str(invalid), "")) as picker, patch.object(self.home, "_warn") as warn:
            self.home._choose_cover(copy.id)
            self.shell.drain()
            self.assertIn("*.png *.jpg *.jpeg *.bmp *.gif", picker.call_args.args[-1])
            self.art.choose_cover.assert_called_once()
            self.assertIn("Could not read", str(warn.call_args.args[-1]))
        self.assertEqual(self.app.roms.copy(self.account_id, copy.id), copy)
        with patch.object(self.home, "_confirm", return_value=False) as confirm:
            self.launch.play_copy.side_effect = MissingRomError(copy.path)
            play.click()
            self.shell.drain()
            confirm.assert_called_once()
        self.assertEqual(self.app.roms.copy(self.account_id, copy.id), copy)

    def test_award_artwork_lru_cap(self):
        """GUI-AWD-2 bounds decoded artwork and retains recently painted images."""
        page = self.manage(create_awards(self.services, self.shell))
        self.display(self.account_id)
        page.set_display(self.shell.current)
        page.set_visible(True)
        self.art.load.return_value = ArtworkImage(64, 64, b"\0" * (64 * 64 * 4))
        requests = [ArtRequest("award", 64, fragment=f"/Badge/{i}.png") for i in range(129)]
        for request in requests[:128]:
            page.image(request)
        self.shell.drain()
        self.assertEqual(page.image(requests[0]).width(), 64)
        page.image(requests[-1])
        self.shell.drain()
        self.assertEqual(len(page._images), 128)
        self.assertNotIn(requests[1], page._images)
        self.assertIn(requests[0], page._images)
