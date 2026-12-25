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

def alias_order() -> tuple[tuple[str, KnownEmulator], ...]:
    return _ALIAS_ORDER


def emulator_for_alias(alias: str) -> KnownEmulator | None:
    return _ALIAS_MAP.get(alias)
