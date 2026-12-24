"""PLAN-GAME-4 ordering, locally grey locked badges and stable row actions."""
from datetime import UTC, datetime
from time import monotonic, sleep

from PySide6.QtCore import QCoreApplication, QEvent, QSize
from PySide6.QtGui import QIcon

from tests.ui_detail.test_detail import APP, GAME, DetailFixture
from trophytracker.artwork import ArtworkImage
from trophytracker.domain import DetailAchievement, GameDetail, ModeUnlock
from trophytracker.ui_detail import AchievementPage, GamePage
from trophytracker.ui_shell.ports import AchievementRoute, GameRoute, Page
from trophytracker.ui_shell.window import MainWindow, WindowState

from PySide6.QtWidgets import QLineEdit, QVBoxLayout


def _image(size: int) -> ArtworkImage:
    data = bytearray(size * size * 4)
    for offset in range(0, len(data), 4):
        data[offset:offset + 4] = bytes((210, 40, 30, 255))
    data[4:8] = bytes((50, 100, 150, 128))
    return ArtworkImage(size, size, bytes(data))


class Origin(Page):
    def __init__(self) -> None:
        super().__init__()
        self.query = QLineEdit("Metroid")
        QVBoxLayout(self).addWidget(self.query)


class BadgeOrderTests(DetailFixture):
    def setUp(self) -> None:
        super().setUp()
        self.badge_calls = []

        def load(request, token):
            self.badge_calls.append(request)
            if request.kind != "award":
                return None
            return _image(request.size)

        self.art.load.side_effect = load
        self.api.data["Achievements"]["35"]["DateEarned"] = "2025-01-02 12:00:00"
        self.window = MainWindow(
            self.services, self.app.accounts.all(), WindowState(), "", QIcon(),
            lambda services, shell: {name: Origin() for name in ("home", "library", "lists", "settings")},
        )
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
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def open_game(self) -> GamePage:
        self.window.open_game(GameRoute(GAME))
        page = self.window._active_page()
        self.wait(lambda: page.local is not None and page.local.progress.checked_at is not None)
        return page

    def wait_row(self, page: GamePage, row: int) -> None:
        self.wait(lambda: (page.table.item(row, 0) is not None
                           and row in page.table._painted
                           and not page.table._pending))

    def scroll_to(self, page: GamePage, row: int) -> None:
        for _ in range(5):
            APP.processEvents()
            sleep(0.002)
        page.table.verticalScrollBar().setValue(row * 58)
        APP.processEvents()

    def icon_color(self, page: GamePage, row: int, x: int = 0):
        icon = page.table.item(row, 0).icon()
        image = icon.pixmap(QSize(36, 36)).toImage()
        return image.pixelColor(x, 0)

    def badge_color(self, page: AchievementPage, x: int = 0):
        image = page.badge.pixmap().toImage()
        return image.pixelColor(x, 0)

    @staticmethod
    def is_grey(color) -> bool:
        return color.red() == color.green() == color.blue()

    def test_unlocked_group_first_in_both_modes_and_points_sort(self) -> None:
        """PLAN-GAME-4."""
        page = self.open_game()
        hardcore_set = [row.id for row in page._rows]
        self.assertEqual(hardcore_set, list(range(1, 43)))
        page.sort.setCurrentIndex(1)
        hardcore_points = [row.id for row in page._rows]
        self.assertEqual(hardcore_points, [1, *range(2, 35), 35, 42, *range(36, 42)])

        page.mode.setCurrentIndex(1)
        softcore_points = [row.id for row in page._rows]
        self.assertEqual(softcore_points, [1, 35, *range(2, 35), 42, *range(36, 42)])
        page.sort.setCurrentIndex(0)
        self.assertEqual([row.id for row in page._rows], list(range(1, 43)))
        page.mode.setCurrentIndex(0)
        self.assertEqual([row.id for row in page._rows], list(range(1, 43)))

    def test_unknown_state_is_grouped_with_locked_and_grey(self) -> None:
        """PLAN-GAME-4."""
        self.app.progress.save_game_detail(self.alice, GAME, GameDetail((
            DetailAchievement(1, "Locked high", "Locked.", 90, "1", ModeUnlock(False), ModeUnlock(False)),
            DetailAchievement(2, "Unknown high", "Unknown.", 80, "2", ModeUnlock(), ModeUnlock()),
            DetailAchievement(3, "Unlocked low", "Unlocked.", 10, "3", ModeUnlock(True), ModeUnlock(True)),
        ), datetime.now(UTC), None, None))
        page = self.open_game()
        page.sort.setCurrentIndex(1)
        self.assertEqual([row.id for row in page._rows], [3, 1, 2])
        self.wait_row(page, 2)
        self.assertTrue(self.is_grey(self.icon_color(page, 2)))
        self.assertEqual(page.table.item(2, 3).text(), "Progress unavailable")

    def test_unlocked_coloured_and_locked_grey_with_alpha(self) -> None:
        """PLAN-GAME-4."""
        page = self.open_game()
        self.wait_row(page, 0)
        unlocked = self.icon_color(page, 0)
        self.assertFalse(self.is_grey(unlocked))
        self.assertEqual(unlocked.alpha(), 255)

        page.filter.setCurrentIndex(2)
        self.wait(lambda: page._rows and page._rows[0].id == 35)
        self.wait_row(page, 0)
        locked = self.icon_color(page, 0)
        self.assertTrue(self.is_grey(locked))
        self.assertEqual(locked.alpha(), 255)
        translucent = self.icon_color(page, 0, 1)
        self.assertTrue(self.is_grey(translucent))
        self.assertEqual(translucent.alpha(), 128)

    def test_mode_switch_updates_order_and_badge_without_redownload(self) -> None:
        """PLAN-GAME-4."""
        page = self.open_game()
        self.scroll_to(page, 34)
        self.wait_row(page, 34)
        self.assertEqual(page._rows[34].id, 35)
        self.assertTrue(self.is_grey(self.icon_color(page, 34)))
        calls = sum(1 for request in self.badge_calls if request.fragment == "/Badge/35.png")
        self.assertEqual(calls, 1)

        page.mode.setCurrentIndex(1)
        self.scroll_to(page, 0)
        self.wait_row(page, 0)
        self.assertEqual(page.table.item(0, 0).text(), "Achievement 01")
        self.assertIn("Unlocked with hardcore", page.table.item(0, 3).text())
        self.assertFalse(self.is_grey(self.icon_color(page, 0)))
        self.scroll_to(page, 34)
        self.wait_row(page, 34)
        self.assertEqual(page.table.item(34, 0).text(), "No Pause")
        self.assertIn("Unlocked in softcore", page.table.item(34, 3).text())
        self.assertEqual(sum(1 for request in self.badge_calls
                             if request.fragment == "/Badge/35.png"), 1)

        page.mode.setCurrentIndex(0)
        self.scroll_to(page, 34)
        self.wait_row(page, 34)
        self.assertTrue(self.is_grey(self.icon_color(page, 34)))
        self.assertEqual(sum(1 for request in self.badge_calls
                             if request.fragment == "/Badge/35.png"), 1)

    def test_selection_filter_and_view_follow_reordered_achievement(self) -> None:
        """PLAN-GAME-4, PLAN-ACH-1."""
        page = self.open_game()
        page.sort.setCurrentIndex(1)
        page.table.selectRow(34)
        self.assertEqual(page._rows[page.table.currentRow()].id, 35)
        page.filter.setCurrentIndex(2)
        self.assertEqual(page._rows[0].id, 35)
        self.assertEqual(page.table.currentRow(), 0)
        self.assertTrue(page.view.isEnabled())

        page.filter.setCurrentIndex(0)
        self.assertEqual(page._rows[page.table.currentRow()].id, 35)
        page.mode.setCurrentIndex(1)
        self.assertEqual(page.table.currentRow(), 1)
        self.assertEqual(page._rows[1].id, 35)
        self.assertTrue(page.view.isEnabled())
        page.view.click()
        achievement = self.window._active_page()
        self.assertIsInstance(achievement, AchievementPage)
        self.wait(lambda: achievement.title.text() == "No Pause")
        self.assertEqual(achievement.achievement_id, 35)

    def test_large_badge_follows_known_mode_or_either_mode_fallback(self) -> None:
        """PLAN-GAME-4, PLAN-ACH-2."""
        page = self.open_game()
        self.window.open_achievement(AchievementRoute(GAME, 35))
        hardcore = self.window._active_page()
        self.wait(lambda: not hardcore.badge.pixmap().isNull())
        self.assertTrue(self.is_grey(self.badge_color(hardcore)))
        self.window.back()
        self.wait(lambda: self.window._active_page() is page)

        page.mode.setCurrentIndex(1)
        self.window.open_achievement(AchievementRoute(GAME, 35))
        softcore = self.window._active_page()
        self.wait(lambda: not softcore.badge.pixmap().isNull())
        self.assertFalse(self.is_grey(self.badge_color(softcore)))
        self.window.back()
        self.wait(lambda: self.window._active_page() is page)

        self.window.navigate("library")
        self.window.open_achievement(AchievementRoute(GAME, 35))
        fallback = self.window._active_page()
        self.wait(lambda: not fallback.badge.pixmap().isNull())
        self.assertFalse(self.is_grey(self.badge_color(fallback)))
