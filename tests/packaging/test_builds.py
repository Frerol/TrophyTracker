from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from tests.packaging.test_manifest import PACKAGING, REPOSITORY

import build_linux  # noqa: E402
import build_windows  # noqa: E402
import tt_manifest  # noqa: E402


def _is_executable(path: Path) -> bool:
    return bool(path.stat().st_mode & stat.S_IXUSR)


class LinuxBuildTests(unittest.TestCase):
    def test_linux_cli_requires_appimage_inputs_unless_folder_only(self) -> None:
        """DATA-92: AppImage build requires a supplied tool and runtime."""
        self.assertEqual(build_linux.main([]), 2)
        self.assertEqual(build_linux.main(["--folder-only", "--appimage-tool", "x"]), 2)

    def test_rahasher_license_error_aborts_before_bundler(self) -> None:
        """DATA-96: incomplete RAHasher notices abort before analysis/output."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            dist = base / "dist"
            work = base / "work"
            tool = base / "appimagetool"
            runtime = base / "runtime"
            tool.write_text("tool", encoding="utf-8")
            runtime.write_text("runtime", encoding="utf-8")
            with mock.patch.object(tt_manifest, "rahasher_inputs",
                                   side_effect=tt_manifest.PackagingError(
                                       "RAHasher-SOURCE.txt is missing")), \
                    mock.patch.object(build_linux.subprocess, "run") as run:
                code = build_linux.main([
                    "--appimage-tool", str(tool), "--runtime", str(runtime),
                    "--dist-dir", str(dist), "--work-dir", str(work),
                ])
            self.assertEqual(code, 1)
            run.assert_not_called()
            self.assertFalse(dist.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "AppDir staging requires Linux file modes")
    def test_prepare_appdir_embeds_launcher_desktop_and_icon(self) -> None:
        """DATA-92: AppImage staging embeds AppRun, desktop entry and icon."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            dist = base / "dist"
            folder = dist / "TrophyTracker"
            (folder / "_internal").mkdir(parents=True)
            executable = folder / "TrophyTracker"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / "_internal" / "marker.txt").write_text("data", encoding="utf-8")
            appdir = build_linux.prepare_appdir(
                REPOSITORY, dist, base / "TrophyTracker.AppDir", "1.2.3")
            apprun = appdir / "AppRun"
            self.assertTrue(_is_executable(apprun))
            self.assertIn("usr/bin/TrophyTracker", apprun.read_text(encoding="utf-8"))
            self.assertTrue(_is_executable(appdir / "usr" / "bin" / "TrophyTracker"))
            desktop = (appdir / "trophytracker.desktop").read_text(encoding="utf-8")
            self.assertIn("Name=TrophyTracker", desktop)
            self.assertIn("Exec=TrophyTracker", desktop)
            self.assertIn("Icon=trophytracker", desktop)
            self.assertIn("X-AppImage-Version=1.2.3", desktop)
            self.assertEqual((appdir / "trophytracker.png").read_bytes(),
                             (REPOSITORY / "assets" / "branding" / "icon.png").read_bytes())

    @unittest.skipUnless(sys.platform.startswith("linux"), "AppImage packaging requires Linux file modes")
    def test_appimage_replacement_is_atomic(self) -> None:
        """DATA-92: an existing AppImage is replaced only after a full build."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            dist = base / "dist"
            folder = dist / "TrophyTracker"
            folder.mkdir(parents=True)
            (folder / "TrophyTracker").write_text("#!/bin/sh\n", encoding="utf-8")
            tool = base / "appimagetool"
            tool.write_text("fake", encoding="utf-8")
            runtime = base / "runtime"
            runtime.write_text("runtime", encoding="utf-8")
            final = tt_manifest.appimage_path(dist, "1.2.3")
            final.write_bytes(b"old-image")
            work = base / "work"
            commands: list[list[str]] = []

            def failing(command: list[str], **_: object) -> subprocess.CompletedProcess:
                commands.append(command)
                Path(command[-1]).write_bytes(b"partial")
                return subprocess.CompletedProcess(command, 1)

            with self.assertRaises(tt_manifest.PackagingError):
                build_linux.package_appimage(
                    REPOSITORY, dist, "1.2.3", tool, runtime,
                    work_dir=work, runner=failing)
            self.assertEqual(final.read_bytes(), b"old-image")
            self.assertEqual([p.name for p in dist.iterdir() if p.name.startswith(".")], [])
            self.assertIn("--runtime-file", commands[0])
            self.assertEqual(commands[0][commands[0].index("--runtime-file") + 1], str(runtime))
            self.assertEqual(commands[0][-1].endswith(".tmp"), True)

            def succeeding(command: list[str], **_: object) -> subprocess.CompletedProcess:
                Path(command[-1]).write_bytes(b"new-image")
                return subprocess.CompletedProcess(command, 0)

            result = build_linux.package_appimage(
                REPOSITORY, dist, "1.2.3", tool, runtime,
                work_dir=work, runner=succeeding)
            self.assertEqual(result, final)
            self.assertEqual(final.read_bytes(), b"new-image")
            self.assertTrue(_is_executable(final))
            self.assertEqual([p.name for p in dist.iterdir() if p.name.startswith(".")], [])

    def test_appimage_rejects_missing_tool_or_runtime(self) -> None:
        """DATA-92: missing AppImage build inputs fail before bundling."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            folder = base / "dist" / "TrophyTracker"
            folder.mkdir(parents=True)
            (folder / "TrophyTracker").write_text("x", encoding="utf-8")
            runtime = base / "runtime"
            runtime.write_text("r", encoding="utf-8")
            with self.assertRaises(tt_manifest.PackagingError):
                build_linux.package_appimage(
                    REPOSITORY, base / "dist", "1.0.0",
                    base / "missing-tool", runtime, runner=lambda *a, **k: None)
            with self.assertRaises(tt_manifest.PackagingError):
                build_linux.package_appimage(
                    REPOSITORY, base / "dist", "1.0.0",
                    runtime, base / "missing-runtime", runner=lambda *a, **k: None)


class WindowsBuildTests(unittest.TestCase):
    def test_rahasher_license_error_aborts_before_bundler(self) -> None:
        """DATA-96: Windows helper notices are enforced before analysis/output."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            dist = base / "dist"
            work = base / "work"
            with mock.patch.object(tt_manifest, "rahasher_inputs",
                                   side_effect=tt_manifest.PackagingError(
                                       "RAHasher-COPYING.txt is missing")), \
                    mock.patch.object(build_windows.subprocess, "run") as run:
                code = build_windows.main([
                    "--dist-dir", str(dist), "--work-dir", str(work)])
            self.assertEqual(code, 1)
            run.assert_not_called()
            self.assertFalse(dist.exists())

    @unittest.skipIf(sys.platform == "win32", "Linux-only guard check")
    def test_windows_build_refuses_non_windows_host(self) -> None:
        """DATA-93: Windows portable builds run on Windows."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            with mock.patch.object(build_windows.subprocess, "run") as run:
                code = build_windows.main([
                    "--dist-dir", str(base / "dist"), "--work-dir", str(base / "work")])
            self.assertEqual(code, 1)
            run.assert_not_called()

    def test_portable_zip_layout(self) -> None:
        """DATA-93: ZIP contains the TrophyTracker folder with exe and _internal."""
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            folder = base / "dist" / "windows" / "TrophyTracker"
            (folder / "_internal").mkdir(parents=True)
            (folder / "TrophyTracker.exe").write_bytes(b"exe")
            (folder / "_internal" / "data.txt").write_text("data", encoding="utf-8")
            archive_path = base / "dist" / "TrophyTracker-1.2.3-windows-x86_64-portable.zip"
            result = build_windows.create_portable_zip(folder, archive_path)
            self.assertEqual(result, archive_path)
            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())
            self.assertIn("TrophyTracker/TrophyTracker.exe", names)
            self.assertIn("TrophyTracker/_internal/data.txt", names)
            self.assertTrue(all(name.startswith("TrophyTracker/") for name in names))


if __name__ == "__main__":
    unittest.main()
