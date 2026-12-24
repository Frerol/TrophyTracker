import os
from threading import Lock
import unittest
from unittest.mock import patch

from trophytracker import child_process


class ChildProcessTests(unittest.TestCase):
    def test_frozen_linux_restores_child_paths(self) -> None:
        """LIB-49."""
        bundled = {"PATH": "system", "LD_LIBRARY_PATH": "bundle", "QT_PLUGIN_PATH": "bundle",
                   "QT_QPA_PLATFORM_PLUGIN_PATH": "bundle"}
        for original in (None, "", "host"):
            parent = dict(bundled)
            if original is not None:
                parent["LD_LIBRARY_PATH_ORIG"] = original
            expected = {"PATH": "system"}
            if original:
                expected["LD_LIBRARY_PATH"] = original
            with self.subTest(original=original), patch.object(child_process.sys, "frozen", True, create=True), (
                patch.object(child_process.sys, "platform", "linux")
            ), patch.dict(os.environ, parent, clear=True), patch.object(child_process.subprocess, "Popen") as popen:
                self.assertIs(child_process.spawn_child(("external",)), popen.return_value)
                popen.assert_called_once_with(("external",), env=expected, shell=False)
                self.assertEqual(dict(os.environ), parent)

    def test_frozen_windows_guard_covers_spawn_and_restoration(self) -> None:
        """LIB-49, frozen Windows child process integration."""
        for error in (None, OSError("process creation failed")):
            calls = []
            lock = Lock()

            def set_directory(path):
                self.assertTrue(lock.locked())
                calls.append(path)

            def popen(*args, **kwargs):
                self.assertTrue(lock.locked())
                calls.append("spawn")
                if error:
                    raise error
                return process

            process = object()
            with self.subTest(error=error), (
                patch.multiple(child_process.sys, frozen=True, platform="win32", _MEIPASS="bundle", create=True)
            ), patch.object(child_process, "_spawn_lock", lock), (
                patch.object(child_process, "_set_dll_directory", side_effect=set_directory)
            ), patch.object(child_process.subprocess, "Popen", side_effect=popen) as spawn:
                if error:
                    with self.assertRaises(OSError):
                        child_process.spawn_child(("external",), env={"PATH": "host"})
                else:
                    self.assertIs(child_process.spawn_child(("external",), env={"PATH": "host"}), process)
                spawn.assert_called_once_with(("external",), env={"PATH": "host"}, shell=False)
            self.assertEqual(calls, [None, "spawn", "bundle"])
            self.assertFalse(lock.locked())

    def test_source_run_passes_through_environment(self) -> None:
        """LIB-49."""
        parent = {"PATH": "system", "LD_LIBRARY_PATH": "host", "QT_PLUGIN_PATH": "host"}
        with patch.object(child_process.sys, "frozen", False, create=True), (
            patch.dict(os.environ, parent, clear=True)
        ), patch.object(child_process.subprocess, "Popen") as popen:
            child_process.spawn_child(("external",), text=True)
            popen.assert_called_once_with(("external",), env=parent, shell=False, text=True)
