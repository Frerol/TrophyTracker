from collections import deque
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

from tests.support import FoundationTest, NOW
from trophytracker.domain import Achievement, Completion, Console, EmulatorConfig, Fingerprint, Game, GameType, MetadataKind, Outcome
from trophytracker.errors import AuthenticationError, BusyError, Cancelled, NotFoundError, RateLimitError, RequestError, ValidationError
from trophytracker.jobs import Cancellation, JobContext, JobState
from trophytracker.sync import Sync


class FakeApi:
    def __init__(self):
        self.responses = deque()
        self.calls = []

    def add(self, endpoint, response):
        self.responses.append((f"API_{endpoint}.php", response))

    def get(self, endpoint, credentials, parameters, token, *, bulk=False):
        token.check()
        self.calls.append((endpoint, credentials.account.username, parameters, bulk))
        expected, response = self.responses.popleft()
        if expected != endpoint:
            raise AssertionError(f"Expected {expected}, received {endpoint}")
        if callable(response):
            response = response()
        if isinstance(response, Exception):
            raise response
        return response


def game_row(game_id, title=None, count=5):
    return {"ID": game_id, "Title": title or f"Game {game_id}", "ImageIcon": "/Images/game.png",
            "NumAchievements": count}


def event_progress(earned=0, total=5):
    return {"NumAwardedToUser": earned, "NumAchievements": total}


def presence(game_id=843, time="2026-12-23 11:59:00", message="Playing"):
    return {"LastGameID": game_id, "RichPresenceMsgDate": time, "RichPresenceMsg": message,
            "UserPic": "/UserPic/name.png", "LastGame": {"Title": "Game", "ConsoleName": "System",
                                                       "ImageIcon": "/Images/game.png"}}


class SyncTest(FoundationTest):
    def setUp(self):
        super().setUp()
        self.account = self.add_account("MapleArc")
        self.api = FakeApi()
        self.now = NOW
        self.reports = []
        self.ctx = JobContext(self.account, Cancellation(), self.reports.append)
        self.sync = Sync(self.app, self.api, self.rematch, clock=lambda: self.now)
        self.app.catalog.save_consoles((Console(27, "System"), Console(28, "Other")))

    def tearDown(self):
        self.assertFalse(self.api.responses, "Unused fake responses")

    def rematch(self, account_id, token):
        count = 0
        for copy in self.app.roms.copies(account_id):
            token.check()
            if copy.game_id is None and copy.digest:
                matches = self.app.catalog.hash_matches(copy.digest)
                if len(matches) == 1:
                    count += self.app.roms.rematch_unmatched(account_id, copy.id, copy.digest, matches[0].id)
        return count

    def rom(self, name, console, digest, game_id=None):
        return self.app.roms.save_scan(self.account, self.paths.root / name, console, digest,
                                       Fingerprint(10, 1), NOW, game_id)

    def profile_responses(self, completion, awards=()):
        self.api.add("GetUserProfile", {"TotalPoints": 123, "TotalTruePoints": 246, "UserPic": "/avatar.png"})
        self.api.add("GetUserCompletionProgress", completion)
        self.api.add("GetUserAwards", {"VisibleUserAwards": list(awards)})

    def test_plan_net_3_4_scoped_combined_and_discovery(self):
        """PLAN-NET-3, PLAN-NET-4, SYNC-21/37/38/40: scoped, reusable catalog and discovery."""
        self.api.add("GetGameList", [game_row(910)])
        self.api.add("GetAchievementOfTheWeek", {})
        self.assertEqual(self.sync.events(self.ctx).new_events, 0)
        self.app.catalog.save_games([Game(843, 27, "Original", detail_sync=NOW),
                                     Game(900, 28, "Cached", catalog_sync=NOW)])
        self.app.catalog.save_achievements(843, [Achievement(10, 843, "Detail", "", 5)])
        self.app.emulators.save(EmulatorConfig(27, self.paths.root / "emulator"))
        self.app.roms.save_folder(self.account, self.paths.root / "folder", 3)
        unmatched = self.rom("new.rom", 4, "aa")
        self.api.add("GetConsoleIDs", [{"ID": key, "Name": str(key)} for key in (3, 4, 27, 28, 101, 102)])
        self.api.add("GetGameList", [])
        self.api.add("GetGameList", [dict(game_row(847), Hashes=["AA"])])
        self.api.add("GetGameList", [game_row(843, " ~HaCk ~ Game"), game_row(844, "[sUbSeT - Extra]"),
                                     {"ID": 845, "Title": "No set"}])
        self.api.add("GetGameList", [game_row(910), game_row(911, "Fresh event")])
        self.profile_responses([{"GameID": 911, "ConsoleID": 101, "NumAwarded": 2, "MaxPossible": 3}])
        self.api.add("GetAchievementOfTheWeek", {"Achievement": {"Title": "Weekly challenge"},
                                                 "Game": {"Title": "Weekly game"},
                                                 "Console": {"Title": "Weekly console"},
                                                 "StartAt": "2026-12-23 12:00:00",
                                                 "Unlocks": [{"User": "FixtureOtherPlayer"}]})
        first = len(self.api.calls)
        result = self.sync.combined(self.ctx)
        calls = self.api.calls[first:]
        self.assertEqual(len(calls), 9)
        self.assertEqual([call[2] for call in calls[1:5]],
                         [{"i": key, "f": 1, "h": 1} for key in (3, 4, 27, 101)])
        self.assertEqual([call[0] for call in calls[5:]], [
            "API_GetUserProfile.php", "API_GetUserCompletionProgress.php",
            "API_GetUserAwards.php", "API_GetAchievementOfTheWeek.php",
        ])
        self.assertEqual(result.new_events, 1)
        self.assertEqual(result.rematched, 1)
        self.assertEqual(self.app.roms.copy(self.account, unmatched.id).game_id, 847)
        self.assertEqual(self.app.catalog.list_coverage(), {3, 4, 27, 28, 101})
        game = self.app.catalog.game(843)
        self.assertEqual(game.game_type, GameType.HACK)
        self.assertEqual(game.detail_sync, NOW)
        self.assertEqual(game.url, "https://retroachievements.org/game/843")
        self.assertEqual(self.app.catalog.achievements(843)[0].title, "Detail")
        self.assertEqual({row.game.id for row in self.app.catalog.search(self.account)}, {843, 847, 900})
        self.assertIn(("Profile", 3), [(report.phase, report.completed) for report in self.reports])
        notices = self.app.progress.notices(self.account, unread_only=True)
        self.assertEqual([(item.game_id, item.message) for item in notices], [(911, "Fresh event")])
        self.assertEqual(self.app.progress.completion(self.account, 911).unlocked, 2)
        self.assertIsNone(self.app.progress.completion(self.account, 910))
        weekly = self.app.progress.achievement_of_the_week()
        self.assertEqual((weekly.achievement, weekly.game, weekly.console, weekly.starts_at),
                         ("Weekly challenge", "Weekly game", "Weekly console", NOW))
        with self.app.database.transaction() as db:
            stored = db.execute("SELECT value FROM global_pref WHERE key='events.achievement_of_the_week'").fetchone()[0]
        self.assertNotIn("FixtureOtherPlayer", stored)
        self.app.progress.mark_read(self.account, kind="event")
        self.api.add("GetGameList", [game_row(911, "Renamed")])
        self.api.add("GetAchievementOfTheWeek", {"Achievement": None, "Game": None, "Console": None, "StartAt": None})
        self.assertEqual(self.sync.events(self.ctx).new_events, 0)
        self.assertIsNone(self.app.progress.achievement_of_the_week())
        self.assertFalse(self.app.progress.notices(self.account, unread_only=True))

    def test_plan_net_3_missing_stale_and_empty_console_lists(self):
        """PLAN-NET-3: offline failure keeps old catalog, empty success has a fetch time."""
        self.app.catalog.save_games([Game(843, 27, "Legacy game", catalog_sync=NOW)])
        self.api.add("GetGameList", RequestError("Offline"))
        with self.assertRaisesRegex(RequestError, "Offline"):
            self.sync.fetch_catalog(self.ctx, (27,), if_stale=True)
        self.assertIsNone(self.app.catalog.console_list_fetched_at(27))
        self.assertEqual(self.app.catalog.game(843).title, "Legacy game")
        self.api.add("GetGameList", [])
        self.assertEqual(self.sync.fetch_catalog(self.ctx, (28,), if_stale=True).consoles, 1)
        self.assertEqual(self.app.catalog.list_coverage(), {27, 28})
        self.assertEqual(self.sync.fetch_catalog(self.ctx, (28,), if_stale=True).consoles, 0)
        self.rom("unmatched.rom", 28, "ff")
        self.assertEqual(self.sync.console_hashes(self.ctx, automatic=True).consoles, 0)
        self.now += timedelta(days=30)
        self.api.add("GetGameList", [game_row(844)])
        self.assertEqual(self.sync.fetch_catalog(self.ctx, (28, 28), if_stale=True).consoles, 1)
        self.assertEqual(self.app.catalog.console_list_fetched_at(28), self.now)

    def test_sync_13_14_15_29_30_31_32_33_34_profile_pages_and_freshness(self):
        """PLAN-NET-4: request 500 rows and advance by a short page's actual size."""
        self.app.catalog.save_games([Game(843, 27, "Local")])
        self.api.add("GetUserProfile", {"TotalPoints": 10, "TotalTruePoints": 44, "UserPic": "/avatar.png"})
        relevant = [
            {"GameID": 843, "Title": "Local", "HighestAwardKind": "mastered", "NumAwarded": 1, "MaxPossible": 2},
            {"GameID": 851, "Title": "Remote", "HighestAwardKind": "completed", "NumAwarded": 9, "MaxPossible": 10},
            {"GameID": 852, "Title": "[Subset - Extra]", "HighestAwardKind": "beaten-softcore",
             "NumAwarded": 0, "MaxPossible": 8},
            {"GameID": 853, "Title": "Event", "ConsoleID": 101, "NumAwarded": 10, "MaxPossible": 10},
        ]
        pads = [{"GameID": i, "Title": f"Game {i}"} for i in range(1, 123)]
        self.api.add("GetUserCompletionProgress", {"Total": 126, "Results": pads[:100]})
        self.api.add("GetUserCompletionProgress", {"Total": 126, "Results": pads[100:] + relevant})
        self.api.add("GetUserAwards", {"VisibleUserAwards": [
            {"Title": "Event", "AwardType": "Game Beaten", "ConsoleID": 101},
            {"Title": "Regular", "AwardType": "Mastery/Completion", "ConsoleID": 27,
             "AwardedAt": "2026-12-23T09:00:00-03:00", "ImageIcon": "/badge.png"},
            {"Title": "Other"},
        ]})
        self.sync.profile(self.ctx)
        profile = self.app.progress.profile(self.account)
        self.assertEqual((profile.points, profile.hardcore_points, profile.true_points), (10, 10, 44))
        self.assertEqual((profile.games_beaten, profile.games_mastered, profile.average), (3, 1, 70.0))
        self.assertEqual(profile.avatar, "https://i.retroachievements.org/avatar.png")
        self.assertEqual(self.api.calls[2][2], {"u": "MapleArc", "c": 500, "o": 100})
        self.assertEqual(self.app.progress.completion(self.account, 843).percentage, 50)
        self.assertIsNone(self.app.progress.completion(self.account, 851))
        self.assertEqual([award.event for award in self.app.progress.awards(self.account)], [True, False, True])
        self.assertEqual(self.app.progress.awards(self.account)[1].awarded_at, NOW)
        self.now += timedelta(hours=5, minutes=59)
        self.sync.profile(self.ctx, force=False)
        self.assertEqual(len(self.api.calls), 4)
        self.profile_responses([{"GameID": 1, "NumAwarded": 15, "MaxPossible": 10},
                                {"GameID": 2, "NumAwarded": 0, "MaxPossible": 10}])
        self.sync.profile(self.ctx)
        profile = self.app.progress.profile(self.account)
        self.assertEqual(profile.average, 50)
        self.assertEqual(profile.synced_at, self.now)
        self.assertFalse(self.app.progress.awards(self.account))

    def test_sync_14_29_profile_failure_leaves_complete_snapshot_intact(self):
        self.profile_responses([])
        self.sync.profile(self.ctx)
        self.now += timedelta(hours=6)
        self.api.add("GetUserProfile", {"TotalPoints": 9})
        self.api.add("GetUserCompletionProgress", {"Results": [], "Total": 100})
        self.api.add("GetUserAwards", RequestError("Awards unavailable"))
        with self.assertRaises(RequestError):
            self.sync.profile(self.ctx, force=False)
        self.assertEqual(self.app.progress.profile(self.account).synced_at, NOW)
        self.assertEqual(self.app.accounts.get(self.account).last_sync, NOW)

    def test_sync_10_11_12_23_24_expanded_mode_and_median(self):
        self.app.catalog.save_games([Game(843, 27, "A"), Game(844, 27, "B")])
        self.api.add("GetGameExtended", {"ID": 843, "Title": "New title", "ConsoleID": 27,
                                        "Achievements": {"123": {"Title": "One", "Description": "Desc",
                                                                 "Points": 5, "BadgeName": "00001"}}})
        self.api.add("GetGameProgression", {"MedianTimeToBeatHardcore": 450, "TimesUsedInHardcoreBeatMedian": 7})
        self.api.add("GetGameHashes", {"Results": [{"MD5": "AA12"}, {"MD5": " "}]})
        self.api.add("GetGameExtended", {"ID": 844, "Achievements": {}})
        summary = self.sync.hashes(self.ctx, expanded=True)
        self.assertEqual((summary.games, summary.values), (2, 1))
        self.assertEqual(self.api.calls[1][2], {"i": 843, "h": 1})
        self.assertEqual(self.app.catalog.achievements(843), (Achievement(123, 843, "One", "Desc", 5, "00001"),))
        self.assertEqual(self.app.catalog.game(843).median_seconds, 450)
        self.assertEqual(self.app.catalog.game(843).median_samples, 7)
        self.assertEqual(self.app.catalog.hashes(843), ("aa12",))
        self.assertIsNone(self.app.catalog.game(844).detail_sync)
        self.api.add("GetGameProgression", {})
        self.assertEqual(self.sync.medians(self.ctx).values, 0)
        self.assertEqual(self.app.catalog.metadata_fetch(844, MetadataKind.MEDIAN).outcome, Outcome.EMPTY)

    def test_sync_25_26_backfill_priority_freshness_and_replacement(self):
        self.app.catalog.save_games([Game(804, 28, "Empty"), Game(805, 27, "Installed"),
                                     Game(806, 27, "Same console"), Game(801, 28, "Other console")])
        self.rom("installed.rom", 27, "ff", 805)
        self.app.catalog.replace_hashes(804, (), NOW - timedelta(days=29))
        self.app.catalog.replace_hashes(805, ("known",), NOW)
        self.app.catalog.record_failure(805, MetadataKind.HASHES, NOW - timedelta(days=1))
        self.api.add("GetGameHashes", RequestError("Unavailable"))
        self.api.add("GetGameHashes", {"Results": [{"MD5": "AA12"}, {"MD5": "aa12"}]})
        self.api.add("GetGameHashes", {})
        result = self.sync.hashes(self.ctx)
        self.assertEqual([call[2]["i"] for call in self.api.calls], [805, 806, 801])
        self.assertEqual((result.values, result.failures), (1, 1))
        self.assertEqual(self.app.catalog.hashes(805), ("known",))
        self.assertEqual(self.app.catalog.hashes(806), ("aa12",))
        self.now += timedelta(days=1)
        for _ in range(2):
            self.api.add("GetGameHashes", {})
        self.sync.hashes(self.ctx)
        self.assertEqual([call[2]["i"] for call in self.api.calls[-2:]], [805, 804])
        self.assertFalse(self.app.catalog.hashes(805))
        for _ in range(4):
            self.api.add("GetGameProgression", {"MedianTimeToBeatHardcore": 100})
        self.assertEqual(self.sync.medians(self.ctx).values, 4)
        self.assertEqual([call[2]["i"] for call in self.api.calls[-4:]], [805, 806, 801, 804])

    def test_sync_09_27_28_partial_console_fetch_rechecks_and_manual_retry(self):
        copy = self.rom("unmatched.rom", 27, "aa12")
        self.rom("other.rom", 28, "bb12")
        self.api.add("GetGameList", [dict(game_row(806), Hashes=[" ", "AA12"]), game_row(807)])
        self.api.add("GetGameList", RequestError("Console unavailable"))
        result = self.sync.console_hashes(self.ctx, automatic=True)
        self.assertEqual(self.api.calls[0][2], {"i": 27, "f": 1, "h": 1})
        self.assertEqual((result.consoles, result.failures, result.rematched, result.remaining_unmatched), (1, 1, 1, 1))
        self.assertEqual(self.app.roms.copy(self.account, copy.id).game_id, 806)
        self.assertEqual(self.app.catalog.metadata_fetch(807, MetadataKind.HASHES).outcome, Outcome.EMPTY)
        self.sync.console_hashes(self.ctx, automatic=True)
        self.api.add("GetGameList", [dict(game_row(808), Hashes=["BB12"])])
        self.assertEqual(self.sync.console_hashes(self.ctx).rematched, 1)

    def test_sync_28_41_cancelled_console_fetch_rechecks_committed_hashes(self):
        self.rom("first.rom", 27, "aa")
        self.rom("second.rom", 28, "bb")
        self.api.add("GetGameList", [dict(game_row(805), Hashes=["AA"])])
        def cancel():
            self.ctx.token.cancel()
            return []
        self.api.add("GetGameList", cancel)
        with self.assertRaises(Cancelled):
            self.sync.console_hashes(self.ctx)
        self.assertEqual(self.app.roms.copies(self.account, game_id=805)[0].digest, "aa")

    def test_plan_net_4_event_progress_orders_hides_legacy_zero_and_opens_on_demand(self):
        """PLAN-NET-4, SYNC-36: participation comes from profile or an opened event."""
        self.api.add("GetGameList", [game_row(910, "B"), game_row(911, "A"), game_row(912, "C"),
                                     game_row(913, "D")])
        self.api.add("GetAchievementOfTheWeek", RequestError("Unavailable"))
        result = self.sync.events(self.ctx)
        self.assertEqual(result.failures, 1)
        self.assertIn("Achievement of the Week", result.notice)
        self.app.progress.save_completions(self.account, (Completion.from_counts(912, 0, 5),
                                                         Completion.from_counts(913, 4, 5)))
        self.assertIsNone(next(row.completion for row in self.app.catalog.events(self.account) if row.game.id == 912))
        self.profile_responses([{"GameID": 910, "ConsoleID": 101, "NumAwarded": 2, "MaxPossible": 3},
                                {"GameID": 911, "ConsoleID": 101, "NumAwarded": 4, "MaxPossible": 5}])
        self.sync.profile(self.ctx)
        events = self.app.catalog.events(self.account)
        self.assertEqual([row.game.id for row in events], [911, 910, 912, 913])
        self.assertIsNone(events[2].completion)
        self.assertIsNone(events[3].completion)
        self.api.add("GetGameInfoAndUserProgress", RequestError("Offline"))
        with self.assertRaises(RequestError):
            self.sync.game_detail(self.account, 912, self.ctx.token)
        self.assertIsNone(self.app.progress.completion(self.account, 912))
        self.api.add("GetGameInfoAndUserProgress", {"ID": 912, **event_progress(0, 5)})
        detail = self.sync.game_detail(self.account, 912, self.ctx.token)
        self.assertEqual((detail.completion.unlocked, detail.completion.total), (0, 5))
        self.assertIsNone(self.app.catalog.events(self.account)[2].completion)
        self.api.add("GetGameInfoAndUserProgress", {"ID": 912, **event_progress(3, 5)})
        self.sync.game_detail(self.account, 912, self.ctx.token, force=True)
        self.assertEqual([row.game.id for row in self.app.catalog.events(self.account)], [911, 910, 912, 913])

    def test_sync_37_38_interrupted_catalog_event_remains_eligible(self):
        self.api.add("GetGameList", [game_row(910)])
        self.api.add("GetAchievementOfTheWeek", {})
        self.sync.events(self.ctx)
        self.api.add("GetConsoleIDs", [{"ID": 101, "Name": "Events"}])
        self.api.add("GetGameList", [game_row(910), game_row(911)])
        self.api.add("GetUserProfile", RequestError("Profile unavailable"))
        with self.assertRaises(RequestError):
            self.sync.combined(self.ctx)
        self.assertFalse(self.app.progress.notices(self.account))
        other = self.add_account("Other")
        self.api.add("GetGameList", [game_row(910), game_row(911)])
        self.api.add("GetAchievementOfTheWeek", {})
        self.assertEqual(self.sync.events(JobContext(other, Cancellation(), self.reports.append)).new_events, 1)
        self.assertFalse(self.app.progress.notices(self.account))
        self.assertEqual([notice.game_id for notice in self.app.progress.notices(other)], [911])

    def test_plan_net_2_rate_limit_stops_catalog_loops_with_partial_data(self):
        """PLAN-NET-2/3: scoped, full and matching runs stop on the first deferred console."""
        for mode in ("combined", "full", "matching"):
            with self.subTest(mode=mode):
                self.setUp()
                self.rom("first.rom", 27, "aa")
                self.rom("second.rom", 28, "bb")
                self.rom("third.rom", 29, "cc")
                if mode == "combined":
                    self.api.add("GetConsoleIDs", [{"ID": key, "Name": str(key)} for key in (27, 28, 29, 101)])
                self.api.add("GetGameList", [dict(game_row(805), Hashes=["AA"])])
                self.api.add("GetGameList", RateLimitError("Rate limited. Try again at 12:10.", 600))
                with self.assertRaisesRegex(RateLimitError, "12:10"):
                    if mode == "full":
                        self.sync.fetch_catalog(self.ctx, (27, 28, 29))
                    elif mode == "combined":
                        self.sync.combined(self.ctx)
                    else:
                        self.sync.console_hashes(self.ctx)
                self.assertEqual([call[2]["i"] for call in self.api.calls if call[0] == "API_GetGameList.php"], [27, 28])
                self.assertEqual(self.app.catalog.list_coverage(), {27})
                self.assertEqual(self.app.roms.copies(self.account, game_id=805)[0].digest, "aa")
                self.assertIsNone(self.app.progress.profile(self.account))

    def test_plan_net_2_rate_limit_stops_each_metadata_backfill(self):
        """PLAN-NET-2: hash, expanded hash and median loops leave later games untouched."""
        for mode in ("hashes", "expanded", "medians"):
            with self.subTest(mode=mode):
                self.setUp()
                self.app.catalog.save_games([Game(805, 27, "A"), Game(806, 27, "B"), Game(807, 27, "C")])
                if mode == "expanded":
                    for game_id in (805, 806):
                        self.api.add("GetGameExtended", {"ID": game_id, "ConsoleID": 27, "Title": "Game",
                                                        "Achievements": {"1": {"Title": "Achievement"}}})
                        if game_id == 805:
                            self.api.add("GetGameProgression", {"MedianTimeToBeatHardcore": 15})
                            self.api.add("GetGameHashes", {"Results": [{"MD5": "AA"}]})
                elif mode == "medians":
                    self.api.add("GetGameProgression", {"MedianTimeToBeatHardcore": 15})
                else:
                    self.api.add("GetGameHashes", {"Results": [{"MD5": "AA"}]})
                endpoint = "GetGameHashes" if mode == "hashes" else "GetGameProgression"
                self.api.add(endpoint, RateLimitError("Rate limited", 86400))
                with self.assertRaises(RateLimitError):
                    if mode == "medians":
                        self.sync.medians(self.ctx)
                    else:
                        self.sync.hashes(self.ctx, expanded=mode == "expanded")
                self.assertEqual(self.api.calls[-1][2]["i"], 806)
                self.assertNotIn(807, [call[2]["i"] for call in self.api.calls])
                if mode == "medians":
                    self.assertEqual(self.app.catalog.game(805).median_seconds, 15)
                else:
                    self.assertEqual(self.app.catalog.hashes(805), ("aa",))

    def test_plan_net_2_completion_page_deferral_keeps_previous_profile(self):
        """PLAN-NET-2/4: a deferred page leaves the complete profile snapshot intact."""
        self.profile_responses([])
        self.sync.profile(self.ctx)
        self.now += timedelta(hours=7)
        self.api.add("GetUserProfile", {"TotalPoints": 500})
        self.api.add("GetUserCompletionProgress", {"Total": 4, "Results": [{"GameID": 1}, {"GameID": 2}]})
        self.api.add("GetUserCompletionProgress", RateLimitError("Rate limited", 600))
        with self.assertRaises(RateLimitError):
            self.sync.profile(self.ctx)
        self.assertEqual([call[2]["o"] for call in self.api.calls[-2:]], [0, 2])
        self.assertEqual(self.app.progress.profile(self.account).points, 123)
        self.assertEqual(self.app.progress.profile(self.account).synced_at, NOW)

    def test_plan_net_4_optional_weekly_deferral_after_account_switch(self):
        """PLAN-NET-2/4, SYNC-42: optional weekly failure preserves the initiating account's work."""
        self.app.accounts.activate(self.account)
        self.api.add("GetGameList", [game_row(910)])
        self.api.add("GetAchievementOfTheWeek", {})
        self.sync.events(self.ctx)
        other = self.add_account("Other")
        self.api.add("GetConsoleIDs", [{"ID": 101, "Name": "Events"}])
        self.api.add("GetGameList", [game_row(910), game_row(911)])

        def switch_account():
            self.app.accounts.activate(other)
            return {"TotalPoints": 71}

        self.api.add("GetUserProfile", switch_account)
        self.api.add("GetUserCompletionProgress", [{"GameID": 911, "ConsoleID": 101,
                                                    "NumAwarded": 1, "MaxPossible": 5}])
        self.api.add("GetUserAwards", {"VisibleUserAwards": []})
        self.api.add("GetAchievementOfTheWeek", RateLimitError("Try again at 12:10.", 600))
        result = self.sync.combined(self.ctx)
        self.assertEqual(result.notice, "Try again at 12:10.")
        self.assertEqual(result.new_events, 1)
        self.assertTrue(all(call[1] == "MapleArc" for call in self.api.calls))
        self.assertEqual(self.app.progress.profile(self.account).points, 71)
        self.assertEqual(self.app.progress.completion(self.account, 911).unlocked, 1)
        self.assertIsNone(self.app.progress.completion(other, 911))
        self.assertFalse(self.app.progress.notices(other))

    def test_sync_39_40_41_same_coordinator_and_resume_after_cancel(self):
        self.app.catalog.save_games([Game(843, 27, "A"), Game(844, 27, "B")])
        self.api.add("GetGameHashes", {"Results": [{"MD5": "AA"}]})

        def cancel():
            self.ctx.token.cancel()
            return {"Results": [{"MD5": "BB"}]}

        self.api.add("GetGameHashes", cancel)
        with self.assertRaises(Cancelled):
            self.sync.hashes(self.ctx)
        self.assertEqual(self.app.catalog.hashes(843), ("aa",))
        with self.assertRaises(ValidationError):
            self.sync.combined(JobContext(None, Cancellation(), self.reports.append))
        self.api.add("GetGameHashes", {"Results": [{"MD5": "BB"}]})
        jobs = self.app.jobs
        release = Event()
        self.addCleanup(release.set)
        scan = jobs.start("Library scan", self.account, lambda ctx: release.wait())
        with self.assertRaises(BusyError) as exc:
            jobs.start("Hashes", self.account, self.sync.hashes)
        self.assertEqual(exc.exception.running, "Library scan")
        release.set()
        scan.result(timeout=2)
        self.assertTrue(jobs.wait_idle(2))
        result = jobs.start("Hashes", self.account, self.sync.hashes).result(timeout=2)
        self.assertEqual(result.games, 1)
        self.assertEqual(self.api.calls[-1][2], {"i": 844})
        self.assertIn(JobState.SUCCEEDED, [update.state for update in jobs.updates()])

    def test_sync_42_account_deleted_during_event_lookup(self):
        """PLAN-NET-4, SYNC-42: removal during event discovery drops account-specific work."""
        other = self.add_account("Other")
        def remove():
            self.app.accounts.remove(self.account)
            self.app.accounts.activate(other)
            return [game_row(910), game_row(911)]
        self.api.add("GetGameList", remove)
        with self.assertRaises(NotFoundError):
            self.sync.events(self.ctx)
        self.assertIsNone(self.app.progress.completion(other, 910))
        self.assertFalse(self.app.progress.notices(other))
        with self.assertRaises(NotFoundError):
            self.app.accounts.get(self.account)

    def test_sync_07_16_17_18_43_44_45_46_activity_retains_same_game_and_recovers(self):
        self.api.add("GetUsersIFollow", {"Results": [{"User": "maplearc"}, {"User": "FernArc"}, {"User": "Unknown"}]})
        self.api.add("GetUserSummary", presence())
        self.api.add("GetGameInfoAndUserProgress", {**event_progress(6, 12), "UserTotalPlaytime": 3700})
        self.api.add("GetUserSummary", presence(844, "2026-12-23T09:00:00-03:00"))
        self.api.add("GetGameInfoAndUserProgress", event_progress())
        self.api.add("GetUserSummary", {"RichPresenceMsgDate": "bad"})
        seen = []
        first = self.sync.activity(self.account, self.ctx.token, publish=seen.append)
        self.assertEqual(self.api.calls[0][2], {"c": 30, "o": 0})
        self.assertEqual(self.api.calls[3][2], {"u": "FernArc", "g": 1, "a": 1})
        self.assertEqual(self.api.calls[4][1:3], ("MapleArc", {"u": "FernArc", "g": 844}))
        self.assertEqual([card.username for card in seen], ["MapleArc", "FernArc", "Unknown"])
        self.assertEqual([card.username for card in first.cards], ["FernArc", "MapleArc", "Unknown"])
        maple = first.cards[1]
        self.assertEqual((maple.earned, maple.total, maple.played_seconds), (6, 12, 3700))
        self.assertEqual(maple.last_seen.tzinfo, NOW.tzinfo)
        self.assertEqual(maple.avatar, "https://i.retroachievements.org/UserPic/name.png")
        self.assertIsNone(first.cards[2].total)
        self.assertEqual(first.retry_seconds, 180)
        self.api.add("GetUsersIFollow", RequestError("Following unavailable"))
        self.api.add("GetUserSummary", presence(message="New presence"))
        self.api.add("GetGameInfoAndUserProgress", RequestError("Game unavailable"))
        partial = self.sync.activity(self.account, self.ctx.token, previous=first)
        self.assertTrue(partial.partial)
        self.assertEqual(partial.retry_seconds, 360)
        self.assertEqual((partial.cards[1].presence, partial.cards[1].earned), ("New presence", 6))
        self.api.add("GetUsersIFollow", {"Results": [{"User": "FernArc"}]})
        self.api.add("GetUserSummary", AuthenticationError("Invalid credentials"))
        failed = self.sync.activity(self.account, self.ctx.token, previous=partial)
        self.assertTrue(failed.failed)
        self.assertEqual(failed.retry_seconds, 720)
        self.assertEqual(failed.cards, partial.cards)
        self.api.add("GetUsersIFollow", {"Results": []})
        self.api.add("GetUserSummary", {})
        result = self.sync.activity(self.account, self.ctx.token, previous=failed)
        self.assertEqual(result.retry_seconds, 180)
        self.assertEqual([card.username for card in result.cards], ["MapleArc"])
        self.assertTrue(all(not call[3] for call in self.api.calls))

    def test_sync_44_activity_distinguishes_unknown_counts_from_zero(self):
        for response, expected in (
            ({}, (None, None)),
            ({"NumAchievements": 12}, (None, 12)),
            ({"NumAwardedToUser": 4}, (4, None)),
            ({"NumAwardedToUser": "unknown", "NumAchievements": 12}, (None, 12)),
            (event_progress(0, 12), (0, 12)),
        ):
            with self.subTest(response=response):
                self.api.add("GetUsersIFollow", {"Results": []})
                self.api.add("GetUserSummary", presence())
                self.api.add("GetGameInfoAndUserProgress", response)
                published = []
                result = self.sync.activity(self.account, self.ctx.token, publish=published.append)
                self.assertEqual(tuple(published), result.cards)
                self.assertEqual((published[0].earned, published[0].total), expected)

    def test_sync_46_summary_failure_keeps_failed_user_and_rate_limit_stops(self):
        """PLAN-NET-2, SYNC-46: retain cards and stop before looking up the next followed user."""
        self.api.add("GetUsersIFollow", {"Results": [{"User": "FernArc"}]})
        self.api.add("GetUserSummary", {})
        self.api.add("GetUserSummary", {})
        first = self.sync.activity(self.account, self.ctx.token)
        self.api.add("GetUsersIFollow", {"Results": [{"User": "FernArc"}, {"User": "Third"}]})
        self.api.add("GetUserSummary", RequestError("Summary unavailable"))
        self.api.add("GetUserSummary", presence())
        self.api.add("GetGameInfoAndUserProgress", RateLimitError("Rate limited", 86400))
        partial = self.sync.activity(self.account, self.ctx.token, previous=first)
        self.assertTrue(partial.partial)
        self.assertEqual({card.username for card in partial.cards}, {"MapleArc", "FernArc"})
        self.assertIn("Rate limited", partial.error)
        self.assertTrue(partial.rate_limited)
        self.assertEqual(partial.retry_seconds, 86400)

    def test_sync_47_48_49_local_selection_and_missing_set(self):
        local = SimpleNamespace(account_id=self.account, game_id=810, title="Local",
                                started_at=NOW - timedelta(minutes=5))
        self.api.add("GetUserSummary", presence(time="2026-12-23 11:54:00"))
        self.api.add("GetGameInfoAndUserProgress", {"Achievements": {}})
        result = self.sync.now_playing(self.account, self.ctx.token, local=local)
        self.assertEqual((result.source, result.game_id, result.title), ("local", 810, "Game 810"))
        self.assertIn("unavailable", result.notice)
        self.api.add("GetUserSummary", presence(time="2026-12-23 11:57:00"))
        self.api.add("GetGameInfoAndUserProgress", {"Title": "Remote"})
        result = self.sync.now_playing(self.account, self.ctx.token, local=local)
        self.assertEqual((result.source, result.game_id, result.title), ("remote", 843, "Remote"))
        local.game_id = None
        self.api.add("GetUserSummary", presence(time="2026-12-23 12:01:00"))
        result = self.sync.now_playing(self.account, self.ctx.token, local=local)
        self.assertIsNone(result.game_id)
        self.assertIn("Match this ROM", result.notice)
        self.api.add("GetUserSummary", presence(time="2026-12-23 11:49:00"))
        self.assertEqual(self.sync.now_playing(self.account, self.ctx.token).source, "inactive")

    def test_sync_18_50_51_52_53_core_unlocks_and_failure_backoff(self):
        self.app.catalog.save_games([Game(843, 27, "Catalog title")])
        self.app.progress.save_completions(self.account, (Completion.from_counts(843, 0, 2, "mastered"),))
        progress = {"Achievements": {
            "1": {"Flags": "3", "Title": "First", "Description": "Desc", "Points": 5,
                  "DateEarned": "2026-12-23 10:00:00", "DateEarnedHardcore": "2026-12-23 11:00:00"},
            "2": {"Title": "Second", "Points": 10},
            "3": {"Flags": 5, "Title": "Unofficial", "DateEarned": "2026-12-23 11:00:00"},
        }}
        self.api.add("GetUserSummary", presence())
        self.api.add("GetGameInfoAndUserProgress", progress)
        first = self.sync.now_playing(self.account, self.ctx.token)
        self.assertEqual(len(first.achievements), 2)
        self.assertTrue(first.achievements[0].hardcore)
        self.assertEqual(first.achievements[0].definition.description, "Desc")
        self.assertEqual(first.achievements[0].earned_at.hour, 11)
        self.assertFalse(first.new_unlocks)
        completion = self.app.progress.completion(self.account, 843)
        self.assertEqual((completion.percentage, completion.award), (50, "mastered"))
        self.assertEqual(self.app.progress.unlocks(self.account, 843)[0].softcore_at.hour, 10)
        self.api.add("GetUserSummary", RequestError("Timed out"))
        failed = self.sync.now_playing(self.account, self.ctx.token, previous=first)
        self.assertEqual(failed.achievements, first.achievements)
        self.assertEqual(failed.retry_seconds, 120)
        self.assertIn("Timed out", failed.notice)
        progress["Achievements"]["2"]["DateEarned"] = "2026-12-23 11:30:00"
        self.api.add("GetUserSummary", presence())
        self.api.add("GetGameInfoAndUserProgress", progress)
        second = self.sync.now_playing(self.account, self.ctx.token, previous=failed)
        self.assertEqual(second.new_unlocks, ("Second",))
        self.assertEqual(second.achievements[0].definition.id, 2)
        self.assertEqual(second.retry_seconds, 60)
        progress["Achievements"]["2"]["DateEarnedHardcore"] = "2026-12-23 11:40:00"
        self.api.add("GetUserSummary", presence())
        self.api.add("GetGameInfoAndUserProgress", progress)
        third = self.sync.now_playing(self.account, self.ctx.token, previous=second)
        self.assertEqual(third.new_unlocks, ("Second",))

    def test_sync_48_52_53_remote_boundary_uncataloged_progress_and_retry_cap(self):
        self.api.add("GetUserSummary", presence(time="2026-12-23 11:50:00"))
        self.api.add("GetGameInfoAndUserProgress", {"Achievements": {
            "42": {"ID": 43, "Flags": 3, "Title": "Unlocked", "DateEarned": "2026-12-23 11:40:00"},
        }})
        result = self.sync.now_playing(self.account, self.ctx.token)
        self.assertEqual((result.game_id, result.source, result.title), (843, "remote", "Game 843"))
        self.assertEqual(result.achievements[0].definition.id, 43)
        self.assertIsNone(self.app.catalog.game(843))
        self.assertIsNone(self.app.progress.completion(self.account, 843))
        for expected in (120, 240, 480, 900, 900):
            self.api.add("GetUserSummary", RateLimitError("Rate limited"))
            result = self.sync.now_playing(self.account, self.ctx.token, previous=result)
            self.assertEqual(result.retry_seconds, expected)

    def test_sync_46_activity_retry_cap_and_complete_failure(self):
        result = None
        for expected in (360, 720, 1440, 1500, 1500):
            self.api.add("GetUsersIFollow", RequestError("Following unavailable"))
            self.api.add("GetUserSummary", RequestError("Summary unavailable"))
            result = self.sync.activity(self.account, self.ctx.token, previous=result)
            self.assertTrue(result.failed)
            self.assertFalse(result.partial)
            self.assertFalse(result.cards)
            self.assertEqual(result.retry_seconds, expected)
