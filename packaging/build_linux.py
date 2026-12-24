#!/usr/bin/env python3
"""Build the Linux onedir bundle and optional AppImage for TrophyTracker."""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import tt_manifest

Runner = Callable[..., subprocess.CompletedProcess]


def _pyinstaller_command(root: Path, dist: Path, work: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(dist),
        "--workpath",
        str(work),
        str(root / "packaging" / "TrophyTracker.spec"),
    ]


def _make_executable(path: Path) -> None:
    if path.exists():
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_folder(root: Path, dist: Path, work: Path, *, platform: str = "linux",
                 runner: Runner | None = None) -> Path:
    """Run PyInstaller for a onedir build and return its executable path."""
    run = subprocess.run if runner is None else runner
    dist.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["TT_PACKAGING_PLATFORM"] = platform
    completed = run(
        _pyinstaller_command(root, dist, work),
        cwd=str(root),
        env=environment,
    )
    if completed.returncode != 0:
        raise tt_manifest.PackagingError(
            f"PyInstaller failed with exit status {completed.returncode}.")
    executable = (tt_manifest.linux_executable_path(dist) if platform == "linux"
                  else tt_manifest.windows_executable_path(dist))
    if not executable.is_file():
        raise tt_manifest.PackagingError(f"Expected bundled executable was not created: {executable}")
    if platform == "linux":
        for source, relative in tt_manifest.rahasher_inputs(root, "linux"):
            if source.name == "RAHasher":
                _make_executable(executable.parent / "_internal" / relative)
    return executable


def prepare_appdir(root: Path, dist: Path, appdir: Path, version: str) -> Path:
    """Create an AppDir embedding AppRun, desktop entry and icon."""
    folder = tt_manifest.linux_folder_path(dist)
    if not folder.is_dir():
        raise tt_manifest.PackagingError(
            f"Linux folder bundle is missing; build the onedir bundle first: {folder}")
    if appdir.exists():
        shutil.rmtree(appdir)
    appdir.mkdir(parents=True)
    usr_bin = appdir / "usr" / "bin"
    shutil.copytree(folder, usr_bin, symlinks=True)
    executable = usr_bin / "TrophyTracker"
    if not executable.is_file():
        raise tt_manifest.PackagingError(f"Linux executable is missing from AppDir: {executable}")
    _make_executable(executable)

    apprun = appdir / "AppRun"
    apprun.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        'exec "$HERE/usr/bin/TrophyTracker" "$@"\n',
        encoding="utf-8",
    )
    apprun.chmod(0o755)

    desktop = appdir / "trophytracker.desktop"
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=TrophyTracker\n"
        "Comment=RetroAchievements desktop companion\n"
        "Exec=TrophyTracker\n"
        "Icon=trophytracker\n"
        "Terminal=false\n"
        "Categories=Game;Utility;\n"
        f"X-AppImage-Version={version}\n",
        encoding="utf-8",
    )
    icon_source = root / "assets" / "branding" / "icon.png"
    if not icon_source.is_file():
        raise tt_manifest.PackagingError(f"Application icon is missing: {icon_source}")
    shutil.copy2(icon_source, appdir / "trophytracker.png")
    return appdir


def package_appimage(root: Path, dist: Path, version: str, appimage_tool: Path,
                     runtime: Path, *, work_dir: Path | None = None,
                     runner: Runner | None = None) -> Path:
    """Create an AppImage and atomically replace any previous final artifact."""
    if not appimage_tool.is_file():
        raise tt_manifest.PackagingError(f"AppImage tool was not found: {appimage_tool}")
    if not runtime.is_file():
        raise tt_manifest.PackagingError(f"AppImage runtime was not found: {runtime}")
    run = subprocess.run if runner is None else runner
    staging_parent = work_dir if work_dir is not None else None
    if staging_parent is not None:
        staging_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="trophytracker-appimage-",
                                     dir=staging_parent) as temporary:
        appdir = prepare_appdir(root, dist, Path(temporary) / "TrophyTracker.AppDir", version)
        final = tt_manifest.appimage_path(dist, version)
        final.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=f".{final.name}.", suffix=".tmp",
                                        dir=final.parent)
        os.close(handle)
        temporary_output = Path(name)
        temporary_output.unlink()
        try:
            environment = os.environ.copy()
            environment["ARCH"] = "x86_64"
            completed = run(
                [
                    str(appimage_tool),
                    "--no-appstream",
                    "--runtime-file",
                    str(runtime),
                    str(appdir),
                    str(temporary_output),
                ],
                cwd=str(root),
                env=environment,
            )
            if completed.returncode != 0:
                raise tt_manifest.PackagingError(
                    f"AppImage tool failed with exit status {completed.returncode}.")
            if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
                raise tt_manifest.PackagingError("AppImage tool did not create an output image.")
            _make_executable(temporary_output)
            os.replace(temporary_output, final)
            return final
        finally:
            if temporary_output.exists():
                temporary_output.unlink()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_linux.py",
        description="Build the TrophyTracker Linux folder bundle and AppImage.")
    parser.add_argument("--appimage-tool", type=Path,
                        help="Path to the AppImage tool used to assemble the image")
    parser.add_argument("--runtime", type=Path,
                        help="Path to the AppImage runtime file")
    parser.add_argument("--folder-only", action="store_true",
                        help="Stop after the onedir folder bundle")
    parser.add_argument("--dist-dir", type=Path, default=None,
                        help="Override the dist output directory")
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="Override the PyInstaller work directory")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2

    if args.folder_only:
        if args.appimage_tool is not None or args.runtime is not None:
            print("--appimage-tool and --runtime cannot be used with --folder-only.",
                  file=sys.stderr)
            return 2
    elif args.appimage_tool is None or args.runtime is None:
        print("--appimage-tool and --runtime are required for an AppImage build.",
              file=sys.stderr)
        return 2

    root = tt_manifest.repository_root()
    dist = args.dist_dir if args.dist_dir is not None else root / "dist"
    work = args.work_dir if args.work_dir is not None else root / "build" / "pyinstaller-linux"
    appimage_tool = args.appimage_tool.resolve() if args.appimage_tool is not None else None
    runtime = args.runtime.resolve() if args.runtime is not None else None

    try:
        # Validate all inputs, including RAHasher notices, before any output is made.
        tt_manifest.build_manifest(root, "linux")
        if appimage_tool is not None and not appimage_tool.is_file():
            raise tt_manifest.PackagingError(f"AppImage tool was not found: {appimage_tool}")
        if runtime is not None and not runtime.is_file():
            raise tt_manifest.PackagingError(f"AppImage runtime was not found: {runtime}")
        version = tt_manifest.application_version(root)
        executable = build_folder(root, dist, work, platform="linux")
        if args.folder_only:
            print(executable)
            return 0
        assert appimage_tool is not None and runtime is not None
        artifact = package_appimage(root, dist, version, appimage_tool, runtime,
                                    work_dir=work)
        print(artifact)
        return 0
    except (tt_manifest.PackagingError, OSError, ValueError) as error:
        print(f"Linux packaging failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
