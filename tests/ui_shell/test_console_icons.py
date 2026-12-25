"""Bundled console artwork."""
from pathlib import Path
import re
import unittest

from PySide6.QtWidgets import QApplication

from trophytracker.console_names import OFFLINE_CONSOLE_NAMES
from trophytracker.ui_shell import console_icons

ASSETS = Path(__file__).resolve().parents[2] / "assets"


class ConsoleIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.qt = QApplication.instance() or QApplication([])

    def test_every_bundled_icon_loads_and_belongs_to_a_known_console(self) -> None:
        """PLAN-LOOK-7: each icon is valid, local and used by one console."""
        previous = dict(console_icons._renderers)
        self.addCleanup(console_icons._renderers.update, previous)
        self.addCleanup(console_icons._renderers.clear)
        console_icons.load_console_icons(ASSETS)
        self.assertEqual(set(console_icons._renderers), set(console_icons._FILES))
        self.assertLessEqual(set(console_icons._FILES), set(OFFLINE_CONSOLE_NAMES))
        folder = ASSETS / "consoles"
        self.assertEqual(sorted(console_icons._FILES.values()), sorted(path.name for path in folder.glob("*.svg")))
        for path in folder.glob("*.svg"):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"<script|<foreignObject|href=[\"'](?!#)|url\([\"']?http", text), path.name)

    def test_wii_and_gamecube_use_artwork_and_other_consoles_use_initials(self) -> None:
        """PLAN-LOOK-7: artwork where one exists and initials elsewhere."""
        previous = dict(console_icons._renderers)
        self.addCleanup(console_icons._renderers.update, previous)
        self.addCleanup(console_icons._renderers.clear)
        console_icons.load_console_icons(ASSETS)
        for console_id, name in ((16, "GameCube"), (19, "Wii")):
            self.assertFalse(console_icons.console_tile(console_id, name).pixmap().isNull(), name)
        self.assertEqual(console_icons.console_tile(13, "Atari Lynx")._tile_text, "LYNX")
        self.assertTrue(console_icons.console_tile(13, "Atari Lynx").pixmap().isNull())
