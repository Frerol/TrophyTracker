#!/usr/bin/env python3
"""Build the portable Windows folder and ZIP archive for TrophyTracker."""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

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
        str(dist / "windows"),
        "--workpath",
        str(work),
        str(root / "packaging" / "TrophyTracker.spec"),
    ]


def build_folder(root: Path, dist: Path, work: Path, *,
                 runner: Runner | None = None) -> Path:
    """Run PyInstaller for the windowed Windows onedir bundle."""
    run = subprocess.run if runner is None else runner
    (dist / "windows").mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["TT_PACKAGING_PLATFORM"] = "windows"
    completed = run(
        _pyinstaller_command(root, dist, work),
        cwd=str(root),
        env=environment,
    )
    if completed.returncode != 0:
        raise tt_manifest.PackagingError(
            f"PyInstaller failed with exit status {completed.returncode}.")
    executable = tt_manifest.windows_executable_path(dist)
    internal = executable.parent / "_internal"
    if not executable.is_file() or not internal.is_dir():
        raise tt_manifest.PackagingError(
            f"Expected Windows portable folder was not created: {executable.parent}")
    return executable


def create_portable_zip(folder: Path, destination: Path) -> Path:
    """Archive the portable folder with a top-level TrophyTracker directory."""
    if not folder.is_dir():
        raise tt_manifest.PackagingError(f"Portable folder was not found: {folder}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp",
                                    dir=destination.parent)
    os.close(handle)
    temporary = Path(name)
    temporary.unlink()
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(folder.rglob("*")):
                relative = path.relative_to(folder)
                arcname = (Path(folder.name) / relative).as_posix()
                if path.is_dir():
                    info = zipfile.ZipInfo(arcname + "/")
                    archive.writestr(info, b"")
                else:
                    archive.write(path, arcname)
        os.replace(temporary, destination)
        return destination
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_windows.py",
        description="Build the TrophyTracker portable Windows folder and ZIP.")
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

    root = tt_manifest.repository_root()
    dist = args.dist_dir if args.dist_dir is not None else root / "dist"
    work = (args.work_dir if args.work_dir is not None
            else root / "build" / "pyinstaller-windows")
    try:
        # Validate the manifest and helper licensing before any output or bundler run.
        tt_manifest.build_manifest(root, "windows")
        if tt_manifest.host_platform() != "windows":
            raise tt_manifest.PackagingError("Windows builds must run on Windows.")
        version = tt_manifest.application_version(root)
        build_folder(root, dist, work)
        folder = tt_manifest.windows_folder_path(dist)
        archive = create_portable_zip(folder, tt_manifest.windows_zip_path(dist, version))
        print(archive)
        return 0
    except (tt_manifest.PackagingError, OSError, ValueError) as error:
        print(f"Windows packaging failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
