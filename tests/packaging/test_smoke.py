from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import smoke  # noqa: E402


class SmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        popen = subprocess.Popen

        def launch_fixture(command: list[str], **kwargs) -> subprocess.Popen[bytes]:
            # Run the Python fixture through the interpreter on either host.
            (script,) = command
            return popen([sys.executable, "-I", script], **kwargs)

        self.enterContext(mock.patch.object(smoke.subprocess, "Popen", launch_fixture))

    def _script(self, directory: Path, name: str, body: str) -> Path:
        path = directory / name
        path.write_text(body, encoding="utf-8")
        return path

    def test_arguments_and_missing_executable_exit_two(self) -> None:
        """DATA-100: wrong arguments and a missing executable exit with 2."""
        self.assertEqual(smoke.main([]), 2)
        self.assertEqual(smoke.main(["one", "two"]), 2)
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing"
            self.assertEqual(smoke.main([str(missing)]), 2)

    def test_isolated_environment_uses_temporary_directories(self) -> None:
        """DATA-98 / DATA-99: child environments isolate data, home and Qt."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            with mock.patch.dict(os.environ, {
                "QT_QPA_PLATFORM": "xcb",
                "PYTHONPATH": "somewhere",
                "APPIMAGE_EXTRACT_AND_RUN": "0",
            }):
                environment, expected = smoke.isolated_environment(
                    base / "attempt", Path("/tmp/TrophyTracker-1.0-x86_64.AppImage"),
                    offscreen=False)
                self.assertEqual(expected, base / "attempt" / ("localappdata" if sys.platform == "win32" else "xdg-data") / "TrophyTracker")
                self.assertEqual(environment["HOME"], str(base / "attempt" / "home"))
                self.assertEqual(environment["LOCALAPPDATA"],
                                 str(base / "attempt" / "localappdata"))
                self.assertEqual(environment["XDG_DATA_HOME"],
                                 str(base / "attempt" / "xdg-data"))
                self.assertNotIn("QT_QPA_PLATFORM", environment)
                self.assertNotIn("PYTHONPATH", environment)
                self.assertEqual(environment["APPIMAGE_EXTRACT_AND_RUN"], "1")
                self.assertFalse(expected.exists())
            environment, _ = smoke.isolated_environment(
                base / "second", base / "TrophyTracker", offscreen=True)
            self.assertEqual(environment["QT_QPA_PLATFORM"], "offscreen")
            self.assertNotIn("APPIMAGE_EXTRACT_AND_RUN", environment)

    def test_early_exit_reports_status_time_and_output_tail(self) -> None:
        """DATA-100: early exit reports status, survival and last 20 lines."""
        with tempfile.TemporaryDirectory() as temporary:
            script = self._script(
                Path(temporary),
                "early",
                "import sys\n"
                "for index in range(30):\n"
                "    print(f'line-{index:02d}')\n"
                "sys.exit(4)\n",
            )
            from io import StringIO
            import contextlib

            captured = StringIO()
            with contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(captured):
                code = smoke.main([str(script)])
            self.assertEqual(code, 1)
            message = captured.getvalue()
            self.assertIn("status 4", message)
            self.assertIn("seconds", message)
            self.assertIn("line-29", message)
            self.assertIn("line-10", message)
            self.assertNotIn("line-00", message)

    def test_healthy_isolated_startup_passes_and_terminates(self) -> None:
        """DATA-98 / DATA-99: surviving process with database and clean crash log passes."""
        with tempfile.TemporaryDirectory() as temporary:
            script = self._script(
                Path(temporary),
                "TrophyTracker",
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "root = Path(os.environ['LOCALAPPDATA' if os.name == 'nt' else 'XDG_DATA_HOME']) / 'TrophyTracker'\n"
                "db = root / 'database' / 'trophytracker.db'\n"
                "db.parent.mkdir(parents=True, exist_ok=True)\n"
                "db.write_text('database')\n"
                "print('started', flush=True)\n"
                "time.sleep(30)\n",
            )
            with mock.patch.object(smoke, "STARTUP_SECONDS", 1.0), \
                    mock.patch.object(smoke, "POLL_SECONDS", 0.05), \
                    mock.patch.object(smoke, "SHUTDOWN_SECONDS", 0.5):
                from io import StringIO
                import contextlib

                captured = StringIO()
                with contextlib.redirect_stdout(captured):
                    code = smoke.main([str(script)])
            self.assertEqual(code, 0)
            self.assertIn("passed", captured.getvalue())

    def test_crash_log_and_missing_database_fail(self) -> None:
        """DATA-99: non-empty crash log or missing database fails the check."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            crash_script = self._script(
                base,
                "TrophyTracker-crash",
                "import os, time\n"
                "from pathlib import Path\n"
                "root = Path(os.environ['LOCALAPPDATA' if os.name == 'nt' else 'XDG_DATA_HOME']) / 'TrophyTracker'\n"
                "(root / 'database').mkdir(parents=True, exist_ok=True)\n"
                "(root / 'database' / 'trophytracker.db').write_text('db')\n"
                "(root / 'logs').mkdir(parents=True, exist_ok=True)\n"
                "(root / 'logs' / 'crash.log').write_text('fatal')\n"
                "time.sleep(30)\n",
            )
            no_db_script = self._script(
                base,
                "TrophyTracker-nodb",
                "import time\ntime.sleep(30)\n",
            )
            with mock.patch.object(smoke, "STARTUP_SECONDS", 1.0), \
                    mock.patch.object(smoke, "POLL_SECONDS", 0.05), \
                    mock.patch.object(smoke, "SHUTDOWN_SECONDS", 0.5):
                from io import StringIO
                import contextlib

                crash_output = StringIO()
                with contextlib.redirect_stderr(crash_output):
                    self.assertEqual(smoke.main([str(crash_script)]), 1)
                self.assertIn("crash log", crash_output.getvalue())
                no_db_output = StringIO()
                with contextlib.redirect_stderr(no_db_output):
                    self.assertEqual(smoke.main([str(no_db_script)]), 1)
                self.assertIn("database was not created", no_db_output.getvalue())

    def test_appimage_sets_extract_and_run(self) -> None:
        """DATA-100: AppImage smoke runs use extraction-and-run mode."""
        with tempfile.TemporaryDirectory() as temporary:
            script = self._script(
                Path(temporary),
                "TrophyTracker-0.1.0-x86_64.AppImage",
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "if os.environ.get('APPIMAGE_EXTRACT_AND_RUN') != '1': sys.exit(8)\n"
                "if os.environ.get('QT_QPA_PLATFORM') != 'offscreen': sys.exit(9)\n"
                "root = Path(os.environ['LOCALAPPDATA' if os.name == 'nt' else 'XDG_DATA_HOME']) / 'TrophyTracker'\n"
                "db = root / 'database' / 'trophytracker.db'\n"
                "db.parent.mkdir(parents=True, exist_ok=True)\n"
                "db.write_text('db')\n"
                "time.sleep(30)\n",
            )
            with mock.patch.object(smoke, "STARTUP_SECONDS", 1.0), \
                    mock.patch.object(smoke, "POLL_SECONDS", 0.05), \
                    mock.patch.object(smoke, "SHUTDOWN_SECONDS", 0.5):
                from io import StringIO
                import contextlib

                with contextlib.redirect_stdout(StringIO()):
                    self.assertEqual(smoke.main([str(script)]), 0)

    def test_windows_retries_early_offscreen_exit_without_flag(self) -> None:
        """DATA-98: Windows retries without forced offscreen after early exit."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            marker = base / "marker.txt"
            script = self._script(
                base,
                "TrophyTracker.exe",
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "marker = Path(os.environ['SMOKE_TEST_MARKER'])\n"
                "if os.environ.get('QT_QPA_PLATFORM') == 'offscreen':\n"
                "    marker.write_text('first')\n"
                "    sys.exit(3)\n"
                "if not marker.exists():\n"
                "    sys.exit(10)\n"
                "root = Path(os.environ['LOCALAPPDATA']) / 'TrophyTracker'\n"
                "db = root / 'database' / 'trophytracker.db'\n"
                "db.parent.mkdir(parents=True, exist_ok=True)\n"
                "db.write_text('db')\n"
                "time.sleep(30)\n",
            )
            with mock.patch.dict(os.environ, {"SMOKE_TEST_MARKER": str(marker)}), \
                    mock.patch.object(smoke.sys, "platform", "win32"), \
                    mock.patch.object(smoke, "STARTUP_SECONDS", 1.0), \
                    mock.patch.object(smoke, "POLL_SECONDS", 0.05), \
                    mock.patch.object(smoke, "SHUTDOWN_SECONDS", 0.5):
                from io import StringIO
                import contextlib

                with contextlib.redirect_stdout(StringIO()), \
                        contextlib.redirect_stderr(StringIO()):
                    self.assertEqual(smoke.main([str(script)]), 0)


if __name__ == "__main__":
    unittest.main()
