import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from trophytracker.domain import EmulatorConfig
from trophytracker.foundation import Foundation
from trophytracker.launch import Launch, child_environment

from .support import FakeProcess, plain
from ..support import FoundationTest


class EnvironmentTests(unittest.TestCase):
    def _frozen(self, *, platform: str, environment: dict[str, str]) -> dict[str, str]:
        with mock.patch.dict(os.environ, environment, clear=True), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "platform", platform):
            return child_environment()

    def test_source_environment_is_preserved(self) -> None:
        """LIB-49: source runs and Windows preserve the parent environment."""
        original = {
            "LD_LIBRARY_PATH": "/bundled/libs", "LD_LIBRARY_PATH_ORIG": "/host/libs",
            "QT_PLUGIN_PATH": "/qt/plugins", "QT_QPA_PLATFORM_PLUGIN_PATH": "/qt/qpa",
            "HOME": "/home/test",
        }
        with mock.patch.dict(os.environ, original, clear=True), \
                mock.patch.object(sys, "frozen", False, create=True), \
                mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(child_environment(), original)
        windows = {"LD_LIBRARY_PATH": "/bundled", "QT_PLUGIN_PATH": "/qt"}
        self.assertEqual(self._frozen(platform="win32", environment=windows), windows)

    def test_frozen_linux_restores_original_library_path_and_drops_qt_overrides(self) -> None:
        """LIB-49: frozen Linux restores LD_LIBRARY_PATH and removes both Qt plugin overrides."""
        result = self._frozen(platform="linux", environment={
            "LD_LIBRARY_PATH": "/bundle/lib", "LD_LIBRARY_PATH_ORIG": "/host/lib",
            "QT_PLUGIN_PATH": "/bundle/plugins",
            "QT_QPA_PLATFORM_PLUGIN_PATH": "/bundle/qpa",
            "PATH": "/usr/bin",
        })
        self.assertEqual(result, {"LD_LIBRARY_PATH": "/host/lib", "PATH": "/usr/bin"})

    def test_frozen_linux_omits_library_path_without_nonempty_original(self) -> None:
        """LIB-49: no nonempty original library path omits LD_LIBRARY_PATH."""
        for environment in (
            {"LD_LIBRARY_PATH": "/bundle/lib", "PATH": "/usr/bin"},
            {
                "LD_LIBRARY_PATH": "/bundle/lib", "LD_LIBRARY_PATH_ORIG": "",
                "PATH": "/usr/bin",
            },
        ):
            result = self._frozen(platform="linux", environment=environment)
            self.assertEqual(result, {"PATH": "/usr/bin"})

    def test_spawn_receives_child_environment_without_shell(self) -> None:
        """LIB-45, LIB-49: spawning uses an argv list, no shell and the child environment."""
        process = FakeProcess()
        captured = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return process

        with mock.patch("trophytracker.child_process.child_environment",
                        return_value={"TEST_CHILD": "1"}), \
                mock.patch("trophytracker.child_process.subprocess.Popen",
                           side_effect=fake_popen):
            from trophytracker.launch import service
            service._spawn(("emu", "--flag", "rom path.gba"))
        self.assertEqual(captured["argv"], ["emu", "--flag", "rom path.gba"])
        self.assertEqual(captured["kwargs"]["env"], {"TEST_CHILD": "1"})
        self.assertIs(captured["kwargs"]["shell"], False)


if __name__ == "__main__":
    unittest.main()
