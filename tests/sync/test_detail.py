"""Per-mode game progress decoding and cached hardcore-only snapshots."""
from datetime import UTC, datetime, timedelta

from tests.support import FoundationTest, NOW
from trophytracker.domain import (
    Console, DetailAchievement, Game, GameDetail, ModeUnlock,
)
from trophytracker.jobs import Cancellation
from trophytracker.sync import Sync
from trophytracker.sync.detail import decode_detail

GAME = 42
HARDCORE = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
EARLIER = HARDCORE - timedelta(hours=2)
LATER = HARDCORE + timedelta(hours=2)


def decode(row: dict) -> DetailAchievement:
    response = {
        "ID": GAME,
        "NumAchievements": 1,
        "Achievements": {"7": {"ID": 7, "Title": "One", "Points": 10, **row}},
    }
    return decode_detail(response, GAME, NOW, Cancellation()).achievements[0]


class DetailDecodeTests(FoundationTest):
    def test_decode_hardcore_unlock_also_unlocks_softcore(self) -> None:
        """PLAN-GAME-2, PLAN-GAME-4, PLAN-GAME-5, PLAN-ACH-4."""
        cases = (
            ("hardcore only", {"DateEarnedHardcore": "2026-12-22 20:00:00"},
             ModeUnlock(True, HARDCORE), ModeUnlock(True, None)),
            ("equal dates", {"DateEarned": "2026-12-22 20:00:00",
                             "DateEarnedHardcore": "2026-12-22 20:00:00"},
             ModeUnlock(True, HARDCORE), ModeUnlock(True, None)),
            ("softcore earlier", {"DateEarned": "2026-12-22 18:00:00",
                                  "DateEarnedHardcore": "2026-12-22 20:00:00"},
             ModeUnlock(True, HARDCORE), ModeUnlock(True, EARLIER)),
            ("general date later", {"DateEarned": "2026-12-22 22:00:00",
                                    "DateEarnedHardcore": "2026-12-22 20:00:00"},
             ModeUnlock(True, HARDCORE), ModeUnlock(True, None)),
            ("softcore only", {"DateEarned": "2026-12-22 18:00:00"},
             ModeUnlock(False, None), ModeUnlock(True, EARLIER)),
            ("locked", {}, ModeUnlock(False, None), ModeUnlock(False, None)),
        )
        for name, row, expected_hard, expected_soft in cases:
            with self.subTest(name=name):
                achievement = decode(row)
                self.assertEqual(achievement.hardcore, expected_hard)
                self.assertEqual(achievement.softcore, expected_soft)
        later = decode({"DateEarned": "2026-12-22 22:00:00",
                        "DateEarnedHardcore": "2026-12-22 20:00:00"})
        self.assertNotEqual(later.softcore.date, LATER)


class CachedDetailTests(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.alice = self.add_account()
        self.app.catalog.save_consoles((Console(3, "Super Nintendo"),))
        self.app.catalog.save_games((Game(GAME, 3, "Super Metroid", has_achievements=True),))

    def test_cached_hardcore_only_row_reads_softcore_unlocked_without_refresh(self) -> None:
        """PLAN-GAME-2, PLAN-GAME-5, PLAN-ACH-4."""
        self.app.progress.save_game_detail(self.alice, GAME, GameDetail((
            DetailAchievement(1, "Hardcore only", "Desc", 10, "1",
                              ModeUnlock(True, HARDCORE), ModeUnlock(True), 1),
            DetailAchievement(2, "Unknown", "Desc", 5, "2",
                              ModeUnlock(), ModeUnlock(), 2),
        ), NOW, None, None))
        with self.app.database.transaction(write=True) as db:
            db.execute("UPDATE game_detail_achievement SET softcore=NULL, softcore_at=NULL "
                       "WHERE achievement_id=1")

        class NoNetwork:
            def __init__(self) -> None:
                self.calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("Cached detail must not refresh")

        api = NoNetwork()
        sync = Sync(self.app, api, lambda account, token: 0, clock=lambda: NOW)
        detail = sync.game_detail(self.alice, GAME, Cancellation())
        self.assertEqual(api.calls, 0)
        first, second = detail.achievements
        self.assertEqual(first.hardcore, ModeUnlock(True, HARDCORE))
        self.assertEqual(first.softcore, ModeUnlock(True, None))
        self.assertEqual(second.hardcore, ModeUnlock())
        self.assertEqual(second.softcore, ModeUnlock())
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 30)
