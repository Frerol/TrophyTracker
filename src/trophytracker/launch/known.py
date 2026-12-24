"""Known emulators, their executable aliases and supported consoles."""
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class KnownEmulator:
    key: str
    name: str
    aliases: tuple[str, ...]
    consoles: frozenset[int]
    needs_core: bool = False


def _ids(*parts: int | Iterable[int]) -> frozenset[int]:
    result: set[int] = set()
    for part in parts:
        if isinstance(part, int):
            result.add(part)
        else:
            result.update(part)
    return frozenset(result)


KNOWN_EMULATORS: tuple[KnownEmulator, ...] = (
    KnownEmulator(
        "retroarch", "RetroArch", ("retroarch",),
        _ids(range(1, 20), 21, range(23, 31), 33, 35, range(37, 42),
             range(43, 60), range(61, 70), range(71, 75), 76, 77, 81),
        needs_core=True,
    ),
    KnownEmulator("duckstation", "DuckStation", ("duckstation", "duckstation-qt"), _ids(12)),
    KnownEmulator("pcsx2", "PCSX2", ("pcsx2", "pcsx2-qt"), _ids(21)),
    KnownEmulator(
        "ppsspp", "PPSSPP",
        ("ppsspp", "ppssppqt", "ppssppsdl", "ppssppwindows", "ppssppwindows64"),
        _ids(41),
    ),
    KnownEmulator("dolphin", "Dolphin", ("dolphin-emu", "dolphin_emulator", "dolphin"), _ids(16, 19)),
    KnownEmulator("mgba", "mGBA", ("mgba", "mgba-qt"), _ids(4, 5, 6)),
    KnownEmulator("melonds", "melonDS", ("melonds",), _ids(18, 78)),
    KnownEmulator("desmume", "DeSmuME", ("desmume", "desmume-gtk", "desmume-cli"), _ids(18)),
    KnownEmulator("snes9x", "Snes9x", ("snes9x", "snes9x-gtk", "snes9x-x64"), _ids(3)),
    KnownEmulator("bsnes", "bsnes", ("bsnes",), _ids(3)),
    KnownEmulator("mesen", "Mesen", ("mesen",), _ids(3, 4, 6, 7, 8, 76, 81)),
    KnownEmulator("fceux", "FCEUX", ("fceux",), _ids(7, 81)),
    KnownEmulator("project64", "Project64", ("project64",), _ids(2)),
    KnownEmulator("rmg", "RMG", ("rmg",), _ids(2)),
    KnownEmulator("simple64", "simple64", ("simple64-gui", "simple64"), _ids(2)),
    KnownEmulator("mupen64plus", "Mupen64Plus", ("mupen64plus",), _ids(2)),
    KnownEmulator("flycast", "Flycast", ("flycast",), _ids(27, 40)),
    KnownEmulator("mame", "MAME", ("mame", "mame64"), _ids(27)),
    KnownEmulator(
        "mednafen", "Mednafen", ("mednafen",),
        _ids(1, range(3, 9), range(11, 16), 28, 39, 49, 53, 76, 81),
    ),
    KnownEmulator("rpcs3", "RPCS3", ("rpcs3",), _ids(82)),
    KnownEmulator("cemu", "Cemu", ("cemu",), _ids(20)),
    KnownEmulator("azahar", "Azahar", ("azahar",), _ids(62)),
    KnownEmulator("dosbox", "DOSBox", ("dosbox", "dosbox-x", "dosbox-staging"), _ids(26)),
)

_ALIAS_ORDER: tuple[tuple[str, KnownEmulator], ...] = tuple(sorted(
    ((alias, emulator) for emulator in KNOWN_EMULATORS for alias in emulator.aliases),
    key=lambda item: len(item[0]),
    reverse=True,
))
_ALIAS_MAP = {alias: emulator for alias, emulator in _ALIAS_ORDER}

FLATPAK_IDS = {
    "org.libretro.RetroArch": "retroarch",
    "org.DolphinEmu.dolphin-emu": "dolphin",
    "org.ppsspp.PPSSPP": "ppsspp",
    "net.pcsx2.PCSX2": "pcsx2",
    "org.duckstation.DuckStation": "duckstation",
    "io.mgba.mGBA": "mgba",
}

EMULATORS_BY_KEY = {emulator.key: emulator for emulator in KNOWN_EMULATORS}

OFFLINE_CONSOLE_NAMES: dict[int, str] = {
    1: "Mega Drive",
    2: "Nintendo 64",
    3: "Super Nintendo",
    4: "Game Boy",
    5: "Game Boy Advance",
    6: "Game Boy Color",
    7: "NES / Famicom",
    8: "PC Engine",
    9: "Sega CD",
    10: "Sega 32X",
    11: "Master System",
    12: "PlayStation",
    13: "Atari Lynx",
    14: "Neo Geo Pocket",
    15: "Game Gear",
    16: "GameCube",
    17: "Atari Jaguar",
    18: "Nintendo DS",
    19: "Wii",
    20: "Wii U",
    21: "PlayStation 2",
    23: "Magnavox Odyssey 2",
    24: "Pokémon Mini",
    25: "Atari 2600",
    26: "MS-DOS",
    27: "Arcade",
    28: "Virtual Boy",
    29: "MSX",
    30: "Commodore 64",
    33: "SG-1000",
    35: "Amiga",
    37: "Amstrad CPC",
    38: "Apple II",
    39: "Sega Saturn",
    40: "Dreamcast",
    41: "PSP",
    43: "3DO",
    44: "ColecoVision",
    45: "Intellivision",
    46: "Vectrex",
    47: "PC-88",
    48: "PC-98",
    49: "PC-FX",
    50: "Atari 5200",
    51: "Atari 7800",
    52: "Sharp X68000",
    53: "WonderSwan",
    54: "Cassette Vision",
    55: "Super Cassette Vision",
    56: "Neo Geo CD",
    57: "Fairchild Channel F",
    58: "FM Towns",
    59: "ZX Spectrum",
    61: "Nokia N-Gage",
    62: "Nintendo 3DS",
    63: "Watara Supervision",
    64: "Sharp X1",
    65: "TIC-80",
    66: "Thomson TO8",
    67: "PC-6000",
    68: "Sega Pico",
    69: "Mega Duck",
    71: "Arduboy",
    72: "WASM-4",
    73: "Arcadia 2001",
    74: "Interton VC 4000",
    75: "Elektor TV Games Computer",
    76: "PC Engine CD",
    77: "Atari Jaguar CD",
    78: "Nintendo DSi",
    79: "TI-83",
    80: "Uzebox",
    81: "Famicom Disk System",
    82: "PlayStation 3",
}


def alias_order() -> tuple[tuple[str, KnownEmulator], ...]:
    return _ALIAS_ORDER


def emulator_for_alias(alias: str) -> KnownEmulator | None:
    return _ALIAS_MAP.get(alias)


def offline_console_name(console_id: int) -> str | None:
    return OFFLINE_CONSOLE_NAMES.get(console_id)
