"""Pure text, progress and summary formatting for the Library page."""
from __future__ import annotations

from ..domain import LibraryEntry
from ..library import ScanIssue, ScanResult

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


def progress_caption(entry: LibraryEntry) -> tuple[str, float | None]:
    """Return the progress caption and optional zero-to-one bar fraction."""
    if entry.game is None:
        digest = any(copy.digest for copy in entry.copies)
        return ("No catalog match" if digest else "No hash for this format", None)
    completion = entry.completion
    if completion is None:
        return "Progress unavailable", None
    if completion.unlocked is not None and completion.total is not None:
        total = max(0, completion.total)
        unlocked = min(max(0, completion.unlocked), total)
        fraction = unlocked / total if total else 0.0
        return f"{unlocked}/{total} achievements", fraction
    percentage = completion.percentage
    if percentage != percentage:  # NaN is not a usable value.
        return "Progress unavailable", None
    clamped = max(0.0, min(100.0, percentage))
    rounded = int(clamped + 0.5)
    fraction = max(0.0, min(1.0, percentage / 100.0))
    return f"{rounded}% complete", fraction


def card_caption(entry: LibraryEntry, console_name: str) -> str:
    abbreviation = console_abbreviation(entry.console_id, console_name)
    progress, _ = progress_caption(entry)
    return f"{abbreviation} · {progress}"


def card_tooltip(entry: LibraryEntry, console_name: str) -> str:
    progress, _ = progress_caption(entry)
    if entry.game is not None:
        lines = [entry.title, console_name, progress]
        if any(copy.manual for copy in entry.copies):
            lines.append("This match was chosen manually.")
        return "\n".join(lines)
    has_hash = any(copy.digest for copy in entry.copies)
    if has_hash:
        explanation = (
            "Its hash is not in the synced RetroAchievements catalog. Right-click the card "
            "and choose Match to game to associate it manually; manual matching does not "
            "guarantee achievement compatibility."
        )
    else:
        explanation = (
            "This file's format cannot be hashed with the current hasher. GameCube and Wii "
            "RVZ, WIA and GCZ discs can be hashed through Dolphin's dolphin-tool when "
            "installed, then reverified. Right-click the card and choose Match to game to "
            "associate it manually."
        )
    return "\n".join((entry.title, console_name, explanation))


def card_accessible_text(entry: LibraryEntry, console_name: str, emulator_configured: bool) -> str:
    progress, _ = progress_caption(entry)
    parts = [entry.title, console_name, progress]
    if any(copy.manual for copy in entry.copies):
        parts.append("Manually matched")
    if not emulator_configured:
        parts.append("No emulator configured")
    return ". ".join(parts) + "."


def _count(value: int) -> str:
    return f"{value:,}"


def _plural(value: int, singular: str, plural: str | None = None) -> str:
    word = singular if value == 1 else (plural or singular + "s")
    return f"{_count(value)} {word}"


def _issues(result: ScanResult, category: str) -> tuple[ScanIssue, ...]:
    return tuple(issue for issue in result.issues if issue.category == category)


def scan_summary(result: ScanResult) -> str:
    """Summarize a folder/file scan, omitting zero categories."""
    parts: list[str] = []
    if result.added:
        parts.append(f"{_plural(result.added, 'new ROM')} found")
    if result.unmatched:
        parts.append(f"{_count(result.unmatched)} available but unmatched")
    if result.unchanged:
        parts.append(f"{_count(result.unchanged)} already known")
    ambiguous = len(_issues(result, "ambiguous"))
    if ambiguous:
        parts.append(f"{_count(ambiguous)} ambiguous")
    unrecognized = len(_issues(result, "unrecognized"))
    if unrecognized:
        parts.append(f"{_count(unrecognized)} unsupported or unrecognized")
    unreadable = len(_issues(result, "unreadable"))
    if unreadable:
        parts.append(f"{_plural(unreadable, 'file')} could not be read")
    failed_roots = len(_issues(result, "root_failed"))
    if failed_roots:
        parts.append(f"{_plural(failed_roots, 'folder')} could not be scanned")
    if result.changed:
        parts.append(f"{_plural(result.changed, 'changed file')} re-hashed")
    preserved = len(_issues(result, "manual_preserved"))
    if preserved:
        parts.append(f"{_plural(preserved, 'manual match', 'manual matches')} preserved")
    if not parts:
        return "Scan complete. No new or changed ROMs found."
    return "Scan complete: " + "; ".join(parts) + "."


def verify_summary(result: ScanResult) -> str:
    """Summarize explicit verification, omitting zero categories."""
    parts = [f"{_plural(result.checked, 'ROM')} checked"]
    if result.changed:
        parts.append(f"{_plural(result.changed, 'hash')} updated")
    if result.matched:
        parts.append(f"{_count(result.matched)} newly matched")
    missing = len(_issues(result, "missing"))
    if missing:
        parts.append(f"{_plural(missing, 'missing file')}")
    failed = len(_issues(result, "unreadable"))
    if failed:
        parts.append(f"{_plural(failed, 'failed hash', 'failed hashes')}")
    preserved = len(_issues(result, "manual_preserved"))
    if preserved:
        parts.append(f"{_plural(preserved, 'manual match', 'manual matches')} preserved for review")
    return "Verification complete: " + "; ".join(parts) + "."


Section = tuple[str, str, list[str]]


def _paths(issues: tuple[ScanIssue, ...]) -> list[str]:
    return [f"{issue.path} — {issue.detail}" if issue.detail else str(issue.path)
            for issue in issues]


def details_sections(result: ScanResult, *, verify: bool) -> list[Section]:
    """Return non-empty path groups for the Details dialog."""
    if verify:
        candidates: list[Section] = [
            ("Missing files", "", _paths(_issues(result, "missing"))),
            ("Failed hashes", "", _paths(_issues(result, "unreadable"))),
            ("Manual matches preserved", "", _paths(_issues(result, "manual_preserved"))),
        ]
    else:
        candidates = [
            ("Ambiguous",
             "For these files, add the console folder for this format or scan the file individually.",
             _paths(_issues(result, "ambiguous"))),
            ("Unsupported or unrecognized", "", _paths(_issues(result, "unrecognized"))),
            ("Could not be read", "", _paths(_issues(result, "unreadable"))),
            ("Folders that could not be scanned", "", _paths(_issues(result, "root_failed"))),
            ("Changed and re-hashed", "", _paths(_issues(result, "changed"))),
            ("Manual matches preserved", "", _paths(_issues(result, "manual_preserved"))),
            ("Missing files", "", _paths(_issues(result, "missing"))),
        ]
    return [section for section in candidates if section[2]]


def details_text(sections: list[Section]) -> str:
    blocks: list[str] = []
    for heading, guidance, paths in sections:
        lines = [heading]
        if guidance:
            lines.append(guidance)
        lines.extend(f"• {path}" for path in paths)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def indexed_count_text(total_files: int, *, has_account: bool, loaded: bool = True) -> str:
    if not has_account:
        return "No account selected"
    if not loaded:
        return "Loading library…"
    if total_files == 0:
        return "No ROMs indexed yet"
    return f"{_plural(total_files, 'local ROM')} indexed"
