"""Local emulator discovery with bounded, cancellable filesystem searches."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
_EMUDECK_SETTINGS_PATHS = (
    (".config", "EmuDeck", "settings.sh"),
    ("emudeck", "settings.sh"),
)
_EMUDECK_SETTINGS_LIMIT = 256 * 1024


@dataclass(frozen=True, slots=True)
class EmuDeckConfiguration:
    emulation_path: Path | None = None
    cloud_sync: bool = False


def _unquote_setting(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return ""
    if text[0] in ("'", '"'):
        quote = text[0]
        characters: list[str] = []
        index = 1
        while index < len(text):
            character = text[index]
            if quote == '"' and character == "\\" and index + 1 < len(text):
                following = text[index + 1]
                if following in ('"', "\\", "$", "`"):
                    characters.append(following)
                    index += 2
                    continue
            if character == quote:
                remainder = text[index + 1:].strip()
                if remainder and not remainder.startswith("#"):
                    return None
                return "".join(characters)
            characters.append(character)
            index += 1
        return None
    characters = []
    for index, character in enumerate(text):
        if character == "#" and (index == 0 or text[index - 1].isspace()):
            break
        characters.append(character)
    return "".join(characters).strip()


def _expand_setting_path(value: str, home: Path) -> Path | None:
    if not value:
        return None
    if value == "~":
        return home
    if value.startswith("~/") or value.startswith("~\\"):
        return home / value[2:]
    for prefix in ("$HOME", "${HOME}"):
        if value.startswith(prefix):
            remainder = value[len(prefix):]
            if not remainder:
                return home
            if remainder.startswith("/"):
                return home / remainder[1:]
            return None
    path = Path(value)
    if not path.is_absolute():
        return None
    return path


def _parse_emudeck_settings_text(
    text: str, home: Path,
) -> tuple[Path | None, bool | None]:
    emulation_path: Path | None = None
    cloud_sync: bool | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export") and (
            len(line) == 6 or line[6].isspace()
        ):
            line = line[6:].lstrip()
        key, separator, rest = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        if key not in ("emulationPath", "cloud_sync_status"):
            continue
        value = _unquote_setting(rest)
        if value is None:
            continue
        if key == "emulationPath":
            parsed = _expand_setting_path(value, home)
            if parsed is not None:
                emulation_path = parsed
        elif cloud_sync is None:
            cloud_sync = value.strip().casefold() == "true"
    return emulation_path, cloud_sync


def _read_emudeck_settings_text(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(_EMUDECK_SETTINGS_LIMIT)
    except OSError:
        return None
    return data.decode("utf-8-sig", errors="replace")


def _read_emudeck_configuration(home: Path) -> EmuDeckConfiguration:
    emulation_path: Path | None = None
    cloud_sync: bool | None = None
    for parts in _EMUDECK_SETTINGS_PATHS:
        text = _read_emudeck_settings_text(home.joinpath(*parts))
        if text is None:
            continue
        found_path, found_cloud = _parse_emudeck_settings_text(text, home)
        if emulation_path is None and found_path is not None:
            emulation_path = found_path
        if cloud_sync is None and found_cloud is not None:
            cloud_sync = found_cloud
    return EmuDeckConfiguration(emulation_path, bool(cloud_sync))


def _emudeck_launchers_folder(
    home: Path, configuration: EmuDeckConfiguration | None = None,
) -> Path:
    settings = (
        _read_emudeck_configuration(home)
        if configuration is None else configuration
    )
    base = (
        settings.emulation_path
        if settings.emulation_path is not None
        else home / "Emulation"
    )
    return base / "tools" / "launchers"


# EmuDeck uses short folder names independent of the display name or locale.
_EMUDECK_ROM_DIRECTORIES = {
    1: "genesis", 2: "n64", 3: "snes", 4: "gb", 5: "gba", 6: "gbc",
    7: "nes", 8: "pcengine", 9: "segacd", 10: "sega32x", 11: "mastersystem",
    12: "psx", 13: "atarilynx", 14: "ngp", 15: "gamegear", 16: "gc",
    17: "atarijaguar", 18: "nds", 19: "wii", 20: "wiiu", 21: "ps2",
    25: "atari2600", 27: "arcade", 28: "virtualboy", 29: "msx", 30: "c64",
    35: "amiga", 39: "saturn", 40: "dreamcast", 41: "psp", 43: "3do",
    44: "colecovision", 46: "vectrex", 50: "atari5200", 51: "atari7800",
    53: "wonderswan", 56: "neogeocd", 59: "zxspectrum", 62: "n3ds",
    76: "pcenginecd", 81: "fds", 82: "ps3",
}


def emudeck_rom_folder(console_id: int, executable: Path, *, home: Path,
                       platform: str) -> Path | None:
    directory = _EMUDECK_ROM_DIRECTORIES.get(console_id)
    if (directory is None or not platform.startswith("linux")
            or executable.suffix.casefold() != ".sh"
            or emulator_for_alias(executable.stem.casefold()) is None):
        return None
    launchers = _emudeck_launchers_folder(home)
    if _path_key(executable.parent) != _path_key(launchers):
        return None
    folder = launchers.parent.parent / "roms" / directory
    try:
        return folder if executable.is_file() and folder.is_dir() else None
    except OSError:
        return None


def _path_key(path: Path) -> str:
    try:
        return os.path.normcase(os.path.realpath(os.fspath(path)))
    except OSError:
        return os.path.normcase(os.fspath(path))


def _launcher_candidates(
    folder: Path | None,
    console_id: int,
    token: Cancellation,
    recommended: bool,
) -> list[EmulatorCandidate]:
    if folder is None:
        return []
    try:
        with os.scandir(folder) as iterator:
            entries = sorted(iterator, key=lambda item: (item.name.casefold(), item.name))
    except OSError:
        return []
    results: list[EmulatorCandidate] = []
    for entry in entries:
        token.check()
        name = entry.name
        if not name.casefold().endswith(".sh"):
            continue
        try:
            if not entry.is_file(follow_symlinks=True):
                continue
        except OSError:
            continue
        emulator = _match_executable(name[:-3], linux=True)
        if emulator is None or console_id not in emulator.consoles:
            continue
        path = Path(entry.path)
        try:
            if not os.access(path, os.X_OK):
                continue
        except OSError:
            continue
        results.append(EmulatorCandidate(
            emulator.name, path, emulator.needs_core,
            emudeck_launcher=True, recommended=recommended,
        ))
    return results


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

    # Windows lists its own folders in PATH. They hold no emulators and would
    # use up the whole search budget before any other location.
    system = _env_value(environment, "SystemRoot", insensitive=True) if windows else None
    system_key = _path_key(Path(system)) if system and system.strip() else None

    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = _path_key(root)
        if system_key is not None and (key == system_key or key.startswith(system_key + os.sep)):
            continue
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


def emulator_display_name(executable: Path, flatpak_id: str | None = None) -> str:
    if flatpak_id:
        key = FLATPAK_IDS.get(flatpak_id)
        return EMULATORS_BY_KEY[key].name if key else executable.name
    filename = executable.name
    name = executable.stem if executable.suffix.casefold() == ".sh" else filename
    emulator = _match_executable(name, linux=False)
    return emulator.name if emulator else filename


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
    emit: Callable[[EmulatorCandidate], None],
    warnings: list[str],
    *,
    platform: str,
    report_missing: bool,
    launcher_directories: frozenset[str] = frozenset(),
    launcher_recommended: bool = False,
) -> bool:
    linux = not platform.startswith("win")
    seen_executables: set[object] = set()
    started = monotonic()
    directories = 0
    limited = False
    out_of_budget = False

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
        in_launchers = _path_key(directory) in launcher_directories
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
            launcher = in_launchers and name.casefold().endswith(".sh")
            if launcher:
                emulator = _match_executable(name[:-3], linux=True)
            else:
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
            if launcher:
                emit(EmulatorCandidate(
                    emulator.name, path, emulator.needs_core,
                    emudeck_launcher=True, recommended=launcher_recommended,
                ))
            else:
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
    configuration = (
        _read_emudeck_configuration(home) if linux else EmuDeckConfiguration()
    )
    launchers_folder = (
        _emudeck_launchers_folder(home, configuration) if linux else None
    )

    def emit(candidate: EmulatorCandidate) -> None:
        candidates.append(candidate)
        if publish is not None:
            publish(candidate)

    if root is not None:
        launcher_directories = (
            frozenset({_path_key(launchers_folder)})
            if launchers_folder is not None else frozenset()
        )
        limited = _scan_tree(
            [Path(root)], console_id, token, emit, warnings,
            platform=platform, report_missing=True,
            launcher_directories=launcher_directories,
            launcher_recommended=configuration.cloud_sync,
        )
    else:
        launcher_candidates = _launcher_candidates(
            launchers_folder, console_id, token, configuration.cloud_sync,
        )
        if linux and configuration.cloud_sync:
            for candidate in launcher_candidates:
                emit(candidate)
            launcher_candidates = []
        pending_launchers = list(launcher_candidates)

        def emit_direct(candidate: EmulatorCandidate) -> None:
            emit(candidate)
            if not pending_launchers:
                return
            for index, launcher in enumerate(pending_launchers):
                if launcher.name == candidate.name:
                    emit(launcher)
                    pending_launchers.pop(index)
                    break

        if linux:
            path_value = _env_value(environment, "PATH", insensitive=False) or ""
            flatpak = shutil.which("flatpak", path=path_value)
            if flatpak:
                rows = _query_flatpak(flatpak, token, warnings)
                for app_id, installation in rows:
                    emulator = _flatpak_emulator(app_id, linux=True)
                    if emulator is None or console_id not in emulator.consoles:
                        continue
                    emit_direct(EmulatorCandidate(
                        emulator.name, Path(flatpak), emulator.needs_core,
                        app_id, installation,
                    ))
        roots = _common_roots(environment, home, platform)
        limited = _scan_tree(
            roots, console_id, token, emit_direct, warnings,
            platform=platform, report_missing=False,
        )
        for launcher in pending_launchers:
            emit(launcher)

    if limited:
        _warn(warnings, "The emulator search reached its limit before checking every location.")
    return DiscoveryResult(tuple(candidates), limited, tuple(warnings))
