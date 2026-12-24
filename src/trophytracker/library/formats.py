"""Folder scan exclusions and console evidence."""

from pathlib import Path
import struct
from zipfile import BadZipFile, ZipFile, ZipInfo

from ..jobs import Cancellation
from .disc import psp_disc

SKIP_DIRS = frozenset("""
saves savestates states screenshots media images covers artwork cheats patches system bios
already-extracted __macosx
""".split())
SKIP_SUFFIXES = frozenset("""
sav srm st0 st1 st2 st3 st4 st5 st6 st7 st8 st9 state ss0 ss1 mcr mcd vmp vms gci dsv
sa1 rtc brk cht sram eep fla ips bps ups xdelta dat xml nfo sfv md5 sha1 txt log ini cfg
json db url png jpg jpeg gif bmp webp pdf html htm rar 7z tar gz exe dll lnk bat
""".split())

SINGLE = {
    suffix: console
    for console, suffixes in {
        1: "md", 2: "n64 ndd v64 z64", 3: "bs fig sfc smc swc", 4: "gb", 5: "gba",
        6: "gbc", 7: "fds nes", 8: "pce sgx", 11: "sms", 13: "lnx", 14: "ngc",
        15: "gg", 16: "gcm", 17: "jag", 18: "nds", 19: "wad", 24: "min", 25: "a26",
        26: "dosz", 27: "7z neo zip", 28: "vb", 29: "cas mx1 mx2 ri rom",
        30: "d64 tap", 33: "sg", 38: "woz", 40: "gdi", 41: "cso pbp", 44: "col",
        51: "a78", 53: "wsc", 55: "cart", 57: "chf", 59: "csw pzx scl trd tzx",
        62: "3ds 3dsx app axf cci cia cxi elf", 63: "sv", 64: "2d", 65: "tic",
        66: "fd k7 m5 m7 sap", 71: "arduboy hex", 72: "wasm", 75: "pgm tvc",
        79: "83g 83p", 80: "uze",
    }.items()
    for suffix in suffixes.split()
}

SHARED = {
    "bin": (43, 12, 21, 9, 1),
    "chd": (12, 21, 40, 9, 41, 76, 43, 56, 49),
    "cue": (12, 21, 40, 9, 76, 43, 49, 56, 77),
    "d88": (47, 64),
    "iso": (21, 41, 43, 9, 16, 19),
    "nib": (38, 30),
    "rvz": (16, 19), "wia": (16, 19), "gcz": (16, 19),
}


def suffix(path: Path) -> str:
    return path.suffix[1:].lower()


def excluded_file(path: Path) -> bool:
    return path.name.startswith(".") or suffix(path) in SKIP_SUFFIXES


def zip_member(archive: ZipFile, token: Cancellation) -> ZipInfo | None:
    member = None
    for item in archive.infolist():
        token.check()
        if not item.is_dir():
            if member is not None:
                return None
            member = item
    if member is not None and member.file_size <= 4 * 1024**3:
        kind = suffix(Path(member.filename.replace("\\", "/")))
        if kind in SINGLE or kind in SHARED:
            return member
    return None


def detect(path: Path, label: int | None, token: Cancellation) -> tuple[int | None, bool]:
    kind = suffix(path)
    if kind == "zip":
        try:
            with ZipFile(path) as archive:
                member = zip_member(archive, token)
                if member is not None:
                    kind = suffix(Path(member.filename.replace("\\", "/")))
        except (OSError, BadZipFile, ValueError):
            pass
    elif kind in SHARED:
        try:
            if kind == "iso" and psp_disc(path, token, probe=True):
                return 41, False
            if kind in {"rvz", "wia"}:
                with path.open("rb") as stream:
                    header = stream.read(0x4c)
                if len(header) == 0x4c and header[:4] in {b"RVZ\x01", b"WIA\x01"}:
                    disc_type, = struct.unpack_from(">I", header, 0x48)
                    if disc_type in (1, 2):
                        return {1: 16, 2: 19}[disc_type], False
        except OSError:
            pass
    if kind in SHARED:
        return (label, False) if label in SHARED[kind] else (None, True)
    return SINGLE.get(kind), False
