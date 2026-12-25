"""Offline discovery of installed RetroArch cores that serve a console."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import sys

from ..jobs import Cancellation
from .discovery import _match_executable

MAX_FILES = 1000
MAX_FILE_BYTES = 256 * 1024
_CORE_SUFFIXES = (".so", ".dll", ".dylib")
_FLATPAK_APP = "org.libretro.RetroArch"
_FLATPAK_CONFIG = ".var/app/org.libretro.RetroArch/config/retroarch"

# RetroAchievements console IDs mapped to Libretro database platform names.
# Only consoles with a known RetroArch database name are mapped.
CONSOLE_DATABASES: dict[int, tuple[str, ...]] = {
    1: ("Sega - Mega Drive - Genesis",),
    2: ("Nintendo - Nintendo 64", "Nintendo - 64DD"),
    3: (
        "Nintendo - Super Nintendo Entertainment System",
        "Nintendo - Super Famicom",
        "Nintendo - Sufami Turbo",
        "Nintendo - Satellaview",
    ),
    4: ("Nintendo - Game Boy",),
    5: ("Nintendo - Game Boy Advance",),
    6: ("Nintendo - Game Boy Color",),
    7: ("Nintendo - Nintendo Entertainment System", "Nintendo - Famicom"),
    8: ("NEC - PC Engine - TurboGrafx 16", "NEC - PC Engine SuperGrafx"),
    9: ("Sega - Mega-CD - Sega CD",),
    10: ("Sega - 32X",),
    11: ("Sega - Master System - Mark III",),
    12: ("Sony - PlayStation",),
    13: ("Atari - Lynx",),
    14: ("SNK - Neo Geo Pocket", "SNK - Neo Geo Pocket Color"),
    15: ("Sega - Game Gear",),
    16: ("Nintendo - GameCube",),
    17: ("Atari - Jaguar",),
    18: (
        "Nintendo - Nintendo DS",
        "Nintendo - Nintendo DS (Download Play)",
        "Nintendo - Nintendo DSi",
        "Nintendo - Nintendo DSi Decrypted",
        "Nintendo - Nintendo DSi (Digital)",
    ),
    19: ("Nintendo - Wii", "Nintendo - Wii (Digital)"),
    21: ("Sony - PlayStation 2",),
    23: ("Magnavox - Odyssey2", "Philips - Videopac+"),
    24: ("Nintendo - Pokemon Mini", "Nintendo - Pokémon Mini"),
    25: ("Atari - 2600",),
    26: ("DOS",),
    27: (
        "MAME",
        "FBNeo - Arcade Games",
        "MAME 2003-Plus",
        "MAME 2003",
        "MAME 2010",
        "MAME 2014",
        "MAME 2015",
        "MAME 2016",
        "Sega - Naomi",
        "Sega - Naomi 2",
        "Atomiswave",
    ),
    28: ("Nintendo - Virtual Boy",),
    29: ("Microsoft - MSX", "Microsoft - MSX2"),
    30: ("Commodore - 64",),
    33: ("Sega - SG-1000",),
    35: ("Commodore - Amiga", "Commodore - CD32", "Commodore - CDTV"),
    37: ("Amstrad - CPC", "Amstrad - GX4000"),
    39: ("Sega - Saturn",),
    40: ("Sega - Dreamcast",),
    41: ("Sony - PlayStation Portable",),
    43: ("The 3DO Company - 3DO", "3DO"),
    44: ("Coleco - ColecoVision",),
    45: ("Mattel - Intellivision",),
    46: ("GCE - Vectrex",),
    47: ("NEC - PC-88",),
    48: ("NEC - PC-98",),
    49: ("NEC - PC-FX",),
    50: ("Atari - 5200",),
    51: ("Atari - 7800",),
    52: ("Sharp - X68000",),
    53: ("Bandai - WonderSwan", "Bandai - WonderSwan Color"),
    56: ("SNK - Neo Geo CD",),
    57: ("Fairchild - Channel F",),
    59: ("Sinclair - ZX Spectrum", "Sinclair - ZX Spectrum +3"),
    62: ("Nintendo - Nintendo 3DS",),
    63: ("Watara - Supervision",),
    65: ("TIC-80",),
    66: ("Thomson - MOTO",),
    68: ("Sega - PICO",),
    76: ("NEC - PC Engine CD - TurboGrafx-CD",),
    77: ("Atari - Jaguar CD",),
    81: ("Nintendo - Family Computer Disk System",),
}

# Only defaults with one widely accepted core are listed.
DEFAULT_CORES: dict[int, str] = {
    1: "Genesis Plus GX",
    3: "Snes9x",
    5: "mGBA",
}


@dataclass(frozen=True, slots=True)
class InstalledCore:
    name: str
    path: Path
    info_path: Path | None = None


@dataclass(frozen=True, slots=True)
class CoreDiscoveryResult:
    is_retroarch: bool = False
    cores: tuple[InstalledCore, ...] = ()
    default: Path | None = None
    cores_directory: Path | None = None
    info_directory: Path | None = None


_COMMON_CORE_NAMES = {
    "bsnes": "bsnes", "desmume": "DeSmuME", "fceumm": "FCEUmm",
    "genesis_plus_gx": "Genesis Plus GX", "gambatte": "Gambatte", "mgba": "mGBA",
    "mupen64plus_next": "Mupen64Plus-Next", "pcsx_rearmed": "PCSX ReARMed",
    "snes9x": "Snes9x", "vba_next": "VBA Next",
}


def core_display_name(path: Path) -> str:
    """Name common cores whose installed metadata is unavailable."""
    stem = path.stem.casefold().removesuffix("_libretro")
    return _COMMON_CORE_NAMES.get(stem, path.name)


def _fold(text: str) -> str:
    return " ".join(text.strip().split()).casefold()


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        quote = value[0]
        inner = value[1:-1]
        inner = inner.replace("\\" + quote, quote).replace("\\\\", "\\")
        return inner
    return value


def _parse_value(text: str) -> str:
    return _unquote(text.strip())


def _parse_config(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        if not separator:
            continue
        key = key.strip().casefold()
        if key:
            values[key] = _parse_value(value)
    return values


def _parse_info(text: str) -> tuple[str, tuple[str, ...]] | None:
    corename: str | None = None
    databases: tuple[str, ...] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        if not separator:
            continue
        key = key.strip().casefold()
        if key == "corename":
            corename = _parse_value(value)
        elif key == "database":
            databases = tuple(
                item.strip() for item in _parse_value(value).split("|") if item.strip()
            )
    if not corename or not databases:
        return None
    return corename, databases


def _is_emudeck_retroarch_launcher(executable: Path) -> bool:
    name = Path(executable).name.casefold()
    if not name.endswith(".sh"):
        return False
    matched = _match_executable(name[:-3], linux=True)
    return matched is not None and matched.key == "retroarch"


def is_retroarch_executable(
    executable: Path,
    flatpak_id: str | None = None,
    *,
    platform: str | None = None,
) -> bool:
    """Return whether the configured executable is RetroArch, native or Flatpak."""
    if flatpak_id is not None:
        return flatpak_id == _FLATPAK_APP
    platform_name = sys.platform if platform is None else platform
    if (
        not platform_name.startswith("win")
        and _is_emudeck_retroarch_launcher(executable)
    ):
        return True
    matched = _match_executable(
        Path(executable).name, linux=not platform_name.startswith("win")
    )
    return matched is not None and matched.key == "retroarch"


def _is_flatpak(flatpak_id: str | None) -> bool:
    return flatpak_id == _FLATPAK_APP


def _uses_flatpak_config(
    executable: Path,
    flatpak_id: str | None,
    platform: str,
) -> bool:
    if _is_flatpak(flatpak_id):
        return True
    return (
        not platform.startswith("win")
        and _is_emudeck_retroarch_launcher(executable)
    )


def _expand_home(value: str, home: Path) -> Path:
    if value == "~":
        return home
    if value.startswith("~/") or value.startswith("~\\"):
        return home / value[2:]
    if value.startswith("~"):
        try:
            return Path(value).expanduser()
        except RuntimeError:
            return Path(value)
    return Path(value)


def _is_directory(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _read_bounded(path: Path, *, reject_oversized: bool) -> str | None:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return None
        if reject_oversized and info.st_size > MAX_FILE_BYTES:
            return None
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES)
    except OSError:
        return None
    return data.decode("utf-8-sig", errors="replace")


def _config_location(executable: Path, home: Path, platform: str,
                     environment: Mapping[str, str], flatpak_id: str | None) -> list[Path]:
    if _uses_flatpak_config(executable, flatpak_id, platform):
        return [home / _FLATPAK_CONFIG / "retroarch.cfg"]
    if platform.startswith("win"):
        appdata = environment.get("APPDATA")
        roaming = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return [
            executable.parent / "retroarch.cfg",
            roaming / "RetroArch" / "retroarch.cfg",
        ]
    return [home / ".config" / "retroarch" / "retroarch.cfg"]


def _read_config(paths: list[Path]) -> dict[str, str]:
    for path in paths:
        text = _read_bounded(path, reject_oversized=False)
        if text is not None:
            return _parse_config(text)
    return {}


def _default_directory_pairs(
    executable: Path,
    home: Path,
    platform: str,
    environment: Mapping[str, str],
    flatpak_id: str | None,
) -> list[tuple[Path, Path]]:
    if _uses_flatpak_config(executable, flatpak_id, platform):
        base = home / _FLATPAK_CONFIG
        return [(base / "cores", base / "info")]
    if platform.startswith("win"):
        pairs = [(executable.parent / "cores", executable.parent / "info")]
        appdata = environment.get("APPDATA")
        roaming = Path(appdata) if appdata else home / "AppData" / "Roaming"
        app_base = roaming / "RetroArch"
        if app_base != executable.parent:
            pairs.append((app_base / "cores", app_base / "info"))
        return pairs
    native = home / ".config" / "retroarch"
    flatpak = home / _FLATPAK_CONFIG
    return [
        (native / "cores", native / "info"),
        (flatpak / "cores", flatpak / "info"),
    ]


def _choose_directory_pair(pairs: list[tuple[Path, Path]]) -> tuple[Path, Path]:
    for cores, info in pairs:
        if _is_directory(cores) or _is_directory(info):
            return cores, info
    return pairs[0]


def _core_files(directory: Path, token: Cancellation) -> list[Path]:
    try:
        with os.scandir(directory) as entries:
            names = [
                entry.name for entry in entries
                if not entry.name.startswith(".")
                and entry.name.casefold().endswith(_CORE_SUFFIXES)
            ]
    except OSError:
        return []
    names.sort(key=lambda name: (name.casefold(), name))
    result: list[Path] = []
    for name in names[:MAX_FILES]:
        token.check()
        path = directory / name
        try:
            if path.is_file():
                result.append(path)
        except OSError:
            continue
    return result


def _info_files(directory: Path) -> dict[str, Path]:
    try:
        names = os.listdir(directory)
    except OSError:
        return {}
    names = sorted(
        (name for name in names if name.casefold().endswith(".info")),
        key=lambda name: (name.casefold(), name),
    )[:MAX_FILES]
    mapping: dict[str, Path] = {}
    for name in names:
        mapping.setdefault(name.casefold(), directory / name)
    return mapping


def _default_core(console_id: int, cores: tuple[InstalledCore, ...]) -> Path | None:
    if len(cores) == 1:
        return cores[0].path
    wanted = DEFAULT_CORES.get(console_id)
    if wanted is None:
        return None
    folded = wanted.casefold()
    for core in cores:
        if core.name.casefold() == folded:
            return core.path
    return None


def discover_cores(
    console_id: int,
    executable: Path,
    token: Cancellation,
    *,
    flatpak_id: str | None = None,
    home: Path | None = None,
    platform: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> CoreDiscoveryResult:
    """Find installed RetroArch cores for ``console_id`` without running anything."""
    token.check()
    home_path = Path.home() if home is None else Path(home)
    platform_name = sys.platform if platform is None else platform
    env = os.environ if environment is None else environment
    executable_path = Path(executable).expanduser()
    if not is_retroarch_executable(executable_path, flatpak_id, platform=platform_name):
        return CoreDiscoveryResult(is_retroarch=False)

    config = _read_config(
        _config_location(executable_path, home_path, platform_name, env, flatpak_id)
    )
    default_cores, default_info = _choose_directory_pair(
        _default_directory_pairs(executable_path, home_path, platform_name, env, flatpak_id)
    )
    configured_cores = config.get("libretro_directory", "").strip()
    configured_info = config.get("libretro_info_path", "").strip()
    cores_dir = (
        _expand_home(configured_cores, home_path)
        if configured_cores else default_cores
    )
    info_dir = (
        _expand_home(configured_info, home_path)
        if configured_info else default_info
    )
    cores_ok = _is_directory(cores_dir)
    info_ok = _is_directory(info_dir)
    cores_directory = cores_dir if cores_ok else None
    info_directory = info_dir if info_ok else None
    targets = CONSOLE_DATABASES.get(console_id)
    if targets is None or not cores_ok or not info_ok:
        return CoreDiscoveryResult(
            is_retroarch=True,
            cores=(),
            default=None,
            cores_directory=cores_directory,
            info_directory=info_directory,
        )

    target_names = {_fold(name) for name in targets}
    info_files = _info_files(info_dir)
    matches: list[InstalledCore] = []
    for core_path in _core_files(cores_dir, token):
        token.check()
        info_path = info_files.get(f"{core_path.stem}.info".casefold())
        if info_path is None:
            continue
        text = _read_bounded(info_path, reject_oversized=True)
        if text is None:
            continue
        parsed = _parse_info(text)
        if parsed is None:
            continue
        corename, databases = parsed
        if not any(_fold(database) in target_names for database in databases):
            continue
        matches.append(InstalledCore(corename, core_path, info_path))
    matches.sort(key=lambda core: (core.name.casefold(), core.name, str(core.path)))
    discovered = tuple(matches)
    return CoreDiscoveryResult(
        is_retroarch=True,
        cores=discovered,
        default=_default_core(console_id, discovered),
        cores_directory=cores_directory,
        info_directory=info_directory,
    )
