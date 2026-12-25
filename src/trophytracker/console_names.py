"""Resolve console names and seed references before a catalog sync."""
from sqlite3 import Connection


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


def is_placeholder(console_id: int, name: str | None) -> bool:
    return not name or name.strip().casefold() in ("", f"console {console_id}")


def console_name(console_id: int, stored: str | None = None) -> str:
    name = (stored or "").strip()
    if not is_placeholder(console_id, name):
        return name
    return OFFLINE_CONSOLE_NAMES.get(console_id, f"Console {console_id}")


def ensure_console(db: Connection, console_id: int) -> None:
    db.execute("INSERT OR IGNORE INTO console(id,name) VALUES (?,?)",
               (console_id, console_name(console_id)))
