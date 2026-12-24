"""Short console names for compact artwork and captions."""

_CARD_FALLBACKS: dict[int, str] = {
    1: "MD", 2: "N64", 3: "SNES", 4: "GB", 5: "GBA", 6: "GBC",
    7: "NES", 8: "PCE", 9: "SCD", 10: "32X", 11: "SMS", 12: "PS1",
    13: "LYNX", 14: "NGP", 15: "GG", 16: "GC", 17: "JAG", 18: "NDS",
    19: "WII", 20: "WIIU", 21: "PS2", 23: "O2", 24: "PMINI", 25: "2600",
    26: "DOS", 27: "ARC", 28: "VB", 29: "MSX", 30: "C64", 33: "SG",
    35: "AMI", 37: "CPC", 38: "A2", 39: "SAT", 40: "DC", 41: "PSP",
    43: "3DO", 44: "CV", 45: "INTV", 46: "VEC", 47: "PC88", 48: "PC98",
    49: "PCFX", 50: "5200", 51: "7800", 52: "X68K", 53: "WS", 54: "CAS",
    55: "SCV", 56: "NGCD", 57: "CHF", 58: "FMT", 59: "ZX", 61: "NGAGE",
    62: "3DS", 63: "SV", 64: "X1", 65: "TIC", 66: "TO8", 67: "PC60",
    68: "PICO", 69: "MDCK", 71: "ARD", 72: "WASM", 73: "ARC1", 74: "VC4",
    75: "TVC", 76: "PCECD", 77: "JAGCD", 78: "DSI", 79: "TI83", 80: "UZE",
    81: "FDS", 82: "PS3", 101: "EV", 102: "SUBSET",
}

_NAME_ABBREVIATIONS: dict[str, str] = {
    "mega drive": "MD", "genesis": "MD", "nintendo 64": "N64",
    "super nintendo": "SNES", "game boy": "GB", "game boy advance": "GBA",
    "game boy color": "GBC", "nes / famicom": "NES", "pc engine": "PCE",
    "sega cd": "SCD", "master system": "SMS", "playstation": "PS1",
    "atari lynx": "LYNX", "neo geo pocket": "NGP", "game gear": "GG",
    "gamecube": "GC", "atari jaguar": "JAG", "nintendo ds": "NDS",
    "wii": "WII", "wii u": "WIIU", "playstation 2": "PS2",
    "pokémon mini": "PMINI", "atari 2600": "2600", "ms-dos": "DOS",
    "arcade": "ARC", "virtual boy": "VB", "msx": "MSX",
    "commodore 64": "C64", "apple ii": "A2", "dreamcast": "DC",
    "psp": "PSP", "zx spectrum": "ZX", "nintendo 3ds": "3DS",
    "playstation 3": "PS3", "famicom disk system": "FDS",
}


def console_abbreviation(console_id: int, console_name: str | None) -> str:
    """Return a compact console label for a card caption."""
    known = _CARD_FALLBACKS.get(console_id)
    if known:
        return known
    if console_name:
        normalized = " ".join(console_name.split()).casefold()
        if normalized in _NAME_ABBREVIATIONS:
            return _NAME_ABBREVIATIONS[normalized]
        initials = "".join(word[0] for word in normalized.split() if word)
        if initials:
            return initials[:5].upper()
        return console_name.split()[0][:5].upper()
    return f"#{console_id}" if console_id > 0 else "?"
