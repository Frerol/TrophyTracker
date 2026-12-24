"""Local emulator discovery with bounded, cancellable filesystem searches."""
from collections.abc import Callable, Mapping
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from time import monotonic

from .. import child_process
from ..errors import Cancelled
from ..jobs import Cancellation
from .known import (
    EMULATORS_BY_KEY,
    FLATPAK_IDS,
    KnownEmulator,
    alias_order,
    emulator_for_alias,
)
from .models import DiscoveryResult, EmulatorCandidate

MAX_DEPTH = 7
MAX_DIRECTORIES = 15_000
MAX_SECONDS = 30.0
INVENTORY_TIMEOUT_SECONDS = 5.0

_APP_ID = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}")
_VERSION = re.compile(r"v?\d+(?:\.\d+)*")
_PLATFORM_TOKENS = frozenset({
    "win", "windows", "win32", "win64", "linux", "linux32", "linux64",
    "lin", "unix", "osx", "mac", "macos", "macosx", "darwin", "appimage",
    "portable",
})
_ARCHITECTURE_TOKENS = frozenset({
    "x86", "x64", "x86_64", "amd64", "i386", "i486", "i586", "i686",
    "arm", "arm64", "armv7", "aarch64", "32", "64",
})
_QT_TOKENS = frozenset({"qt"})

_HOME_FOLDERS = frozenset(name.casefold() for name in (
    "Applications", "Emulators", "Games", "Downloads", "Desktop",
    "Aplicativos", "Emuladores", "Jogos", "Transferências",
    "Área de Trabalho",
))
_SKIP_DIRECTORIES = frozenset({
    "node_modules", "__pycache__", ".git", ".venv", "venv", "cache",
    "caches", "trash", "$recycle.bin", "system volume information",
})


def _env_value(environment: Mapping[str, str], name: str, *, insensitive: bool) -> str | None:
    if name in environment:
        return environment[name]
    if insensitive:
        folded = name.casefold()
        for key, value in environment.items():
            if key.casefold() == folded:
                return value
    return None


def _common_roots(environment: Mapping[str, str], home: Path, platform: str) -> list[Path]:
    windows = platform.startswith("win")
    roots: list[Path] = []

    path_value = _env_value(environment, "PATH", insensitive=windows) or ""
    separator = ";" if windows else os.pathsep
    for part in path_value.split(separator):
        if part.strip():
            roots.append(Path(part))

    try:
        with os.scandir(home) as entries:
            for entry in sorted(entries, key=lambda item: item.name.casefold()):
                if entry.name.casefold() not in _HOME_FOLDERS:
                    continue
                try:
                    if entry.is_dir(follow_symlinks=True):
                        roots.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        pass

    if windows:
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            value = _env_value(environment, name, insensitive=True)
            if value and value.strip():
                roots.append(Path(value))
    else:
        roots.append(Path("/opt"))
        roots.extend((
            home / ".local" / "bin",
            home / ".local" / "opt",
            home / "AppImages",
        ))

    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            key = os.path.normcase(os.path.realpath(os.fspath(root)))
        except OSError:
            key = os.path.normcase(os.fspath(root))
        if key in seen:
            continue
        seen.add(key)
        unique.append(root)
    return unique


def _suffix_token(token: str) -> bool:
    return bool(
        token
        and (
            _VERSION.fullmatch(token)
            or token in _PLATFORM_TOKENS
            or token in _ARCHITECTURE_TOKENS
            or token in _QT_TOKENS
        )
    )


def _match_executable(name: str, *, linux: bool) -> KnownEmulator | None:
    lower = name.casefold()
    if lower.endswith(".exe"):
        stem = name[:-4]
    elif lower.endswith(".appimage"):
        stem = name[:-8]
    else:
        stem = name
    lowered = stem.casefold()
    for alias, emulator in alias_order():
        if linux and alias == "dolphin":
            continue
        if lowered == alias:
            return emulator
        if lowered.startswith(alias + "-") or lowered.startswith(alias + "_"):
            remainder = lowered[len(alias) + 1:]
            tokens = re.split(r"[-_]", remainder)
            if tokens and all(_suffix_token(token) for token in tokens):
                return emulator
    return None


def _acceptable_file(path: Path, name: str, platform: str) -> bool:
    lower = name.casefold()
    if lower.endswith(".exe"):
        return True
    if platform.startswith("win"):
        return False
    try:
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _valid_app_id(app_id: str) -> bool:
    return bool(_APP_ID.fullmatch(app_id))


def _parse_flatpak_inventory(text: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) == 1:
            parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        app_id, installation = parts[0].strip(), parts[1].strip()
        if not _valid_app_id(app_id) or not installation:
            continue
        if any(character.isspace() for character in installation):
            continue
        key = (app_id, installation)
        if key in seen:
            continue
        seen.add(key)
        rows.append(key)
    return rows


def _stop_process(process: subprocess.Popen) -> None:
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=0.2)
    except Exception:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=0.2)
        except Exception:
            pass


def _query_flatpak(
    flatpak_executable: str,
    token: Cancellation,
    warnings: list[str],
) -> list[tuple[str, str]]:
    argv = [flatpak_executable, "list", "--app", "--columns=application,installation"]
    try:
        process = child_process.spawn_child(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError:
        warnings.append("The Flatpak inventory could not be read.")
        return []
    deadline = monotonic() + INVENTORY_TIMEOUT_SECONDS
    while True:
        if token.cancelled:
            _stop_process(process)
            token.check()
        remaining = deadline - monotonic()
        if remaining <= 0:
            _stop_process(process)
            warnings.append("The Flatpak inventory lookup timed out.")
            return []
        try:
            output, _error = process.communicate(timeout=min(0.05, remaining))
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            warnings.append("The Flatpak inventory could not be read.")
            return []
        if process.returncode != 0:
            warnings.append("The Flatpak inventory could not be read.")
            return []
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return _parse_flatpak_inventory(output or "")


def _flatpak_emulator(app_id: str, *, linux: bool) -> KnownEmulator | None:
    key = FLATPAK_IDS.get(app_id)
    if key is not None:
        return EMULATORS_BY_KEY[key]
    last = app_id.rsplit(".", 1)[-1].casefold()
    if linux and last == "dolphin":
        return None
    return emulator_for_alias(last)


def _warn(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _scan_tree(
    roots: list[Path],
    console_id: int,
    token: Cancellation,
    publish: Callable[[EmulatorCandidate], None] | None,
    candidates: list[EmulatorCandidate],
    warnings: list[str],
    *,
    platform: str,
    report_missing: bool,
) -> bool:
    linux = not platform.startswith("win")
    seen_executables: set[object] = set()
    started = monotonic()
    directories = 0
    limited = False
    out_of_budget = False

    def emit(candidate: EmulatorCandidate) -> None:
        candidates.append(candidate)
        if publish is not None:
            publish(candidate)

    def budget_exhausted() -> bool:
        nonlocal limited, out_of_budget
        if monotonic() - started >= MAX_SECONDS:
            limited = True
            out_of_budget = True
            return True
        return out_of_budget

    def walk(directory: Path, depth: int) -> None:
        nonlocal directories, limited, out_of_budget
        if budget_exhausted():
            return
        if directories >= MAX_DIRECTORIES:
            limited = True
            out_of_budget = True
            return
        directories += 1
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: (item.name.casefold(), item.name))
        except OSError:
            _warn(warnings, f"Could not search {directory}.")
            return
        for entry in entries:
            token.check()
            if budget_exhausted():
                return
            name = entry.name
            try:
                is_link = entry.is_symlink()
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_directory:
                if name.startswith(".") or name.casefold() in _SKIP_DIRECTORIES:
                    continue
                if depth >= MAX_DEPTH:
                    limited = True
                    continue
                walk(Path(entry.path), depth + 1)
                continue
            if is_link:
                try:
                    if entry.is_dir(follow_symlinks=True):
                        continue
                except OSError:
                    continue
            try:
                if not entry.is_file(follow_symlinks=True):
                    continue
            except OSError:
                continue
            emulator = _match_executable(name, linux=linux)
            if emulator is None or console_id not in emulator.consoles:
                continue
            path = Path(entry.path)
            if not _acceptable_file(path, name, platform):
                continue
            try:
                info = os.stat(path)
            except OSError:
                continue
            if linux:
                key: object = (info.st_dev, info.st_ino)
            else:
                key = os.path.normcase(os.path.realpath(path))
            if key in seen_executables:
                continue
            seen_executables.add(key)
            emit(EmulatorCandidate(emulator.name, path, emulator.needs_core))

    for root in roots:
        token.check()
        if out_of_budget:
            break
        try:
            exists = root.exists()
        except OSError:
            exists = False
        if not exists or not root.is_dir():
            if report_missing:
                _warn(warnings, f"Could not search {root}.")
            continue
        walk(root, 0)
    return limited


def discover(
    console_id: int,
    token: Cancellation,
    *,
    root: Path | None = None,
    publish: Callable[[EmulatorCandidate], None] | None = None,
    environment: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> DiscoveryResult:
    """Find known emulators for one console without executing them."""
    token.check()
    environment = os.environ if environment is None else environment
    home = Path.home() if home is None else home
    platform = sys.platform if platform is None else platform
    linux = not platform.startswith("win")
    warnings: list[str] = []
    candidates: list[EmulatorCandidate] = []

    if root is not None:
        limited = _scan_tree(
            [Path(root)], console_id, token, publish, candidates, warnings,
            platform=platform, report_missing=True,
        )
    else:
        if linux:
            path_value = _env_value(environment, "PATH", insensitive=False) or ""
            flatpak = shutil.which("flatpak", path=path_value)
            if flatpak:
                rows = _query_flatpak(flatpak, token, warnings)
                for app_id, installation in rows:
                    emulator = _flatpak_emulator(app_id, linux=True)
                    if emulator is None or console_id not in emulator.consoles:
                        continue
                    candidate = EmulatorCandidate(
                        emulator.name, Path(flatpak), emulator.needs_core,
                        app_id, installation,
                    )
                    candidates.append(candidate)
                    if publish is not None:
                        publish(candidate)
        roots = _common_roots(environment, home, platform)
        limited = _scan_tree(
            roots, console_id, token, publish, candidates, warnings,
            platform=platform, report_missing=False,
        )

    if limited:
        _warn(warnings, "The emulator search reached its limit before checking every location.")
    return DiscoveryResult(tuple(candidates), limited, tuple(warnings))
