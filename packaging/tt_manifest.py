"""Packaging manifest for TrophyTracker.

All repository inputs are resolved relative to the repository root, never the
caller's current working directory.  The manifest validates runtime assets,
RAHasher licensing files and the credential-vault backend modules before a
bundler is launched.
"""
from __future__ import annotations

from dataclasses import dataclass
import sys
from pathlib import Path
from typing import Literal

PlatformName = Literal["linux", "windows"]

# Runtime brand artwork approved for the desktop bundle.  Design artwork such
# as illustration-c-512.png and wordmark-800.png is intentionally excluded.
RUNTIME_BRANDING = (
    "icon.png",
    "logo.png",
    "combo-arrow.png",
    "trophytracker-16.png",
    "trophytracker-24.png",
    "trophytracker-32.png",
    "trophytracker-48.png",
    "trophytracker-64.png",
    "trophytracker-128.png",
    "trophytracker-256.png",
)

# Runtime typography and its license notices.
RUNTIME_FONTS = (
    "Inter-Regular.ttf",
    "Inter-Medium.ttf",
    "Inter-SemiBold.ttf",
    "Inter-Bold.ttf",
    "SpaceGrotesk-Medium.ttf",
    "SpaceGrotesk-Bold.ttf",
    "Inter-OFL.txt",
    "SpaceGrotesk-OFL.txt",
)

RUNTIME_CONSOLES = (
    "commodore-64.svg",
    "dreamcast.svg",
    "game-boy-advance.svg",
    "game-boy.svg",
    "gamecube.svg",
    "mega-drive.svg",
    "msx.svg",
    "nes.svg",
    "nintendo-3ds.svg",
    "nintendo-64.svg",
    "nintendo-ds.svg",
    "pc-engine.svg",
    "playstation-2.svg",
    "playstation-3.svg",
    "playstation.svg",
    "sega-saturn.svg",
    "super-nintendo.svg",
    "wii-u.svg",
    "wii.svg",
    "zx-spectrum.svg",
    "NOTICE.txt",
)

RAHASHER_FILES: dict[PlatformName, str] = {
    "linux": "RAHasher",
    "windows": "RAHasher.exe",
}
RAHASHER_NOTICES = ("RAHasher-COPYING.txt", "RAHasher-SOURCE.txt")

VAULT_HIDDEN_IMPORTS: dict[PlatformName, tuple[str, ...]] = {
    "linux": (
        "keyring",
        "keyring.backends.SecretService",
        "secretstorage",
        "secretstorage.collection",
        "secretstorage.defines",
        "secretstorage.dhcrypto",
        "secretstorage.exceptions",
        "secretstorage.item",
        "secretstorage.util",
        "jeepney",
        "jeepney.auth",
        "jeepney.bus",
        "jeepney.bus_messages",
        "jeepney.fds",
        "jeepney.io",
        "jeepney.io.blocking",
        "jeepney.low_level",
        "jeepney.wrappers",
    ),
    "windows": (
        "keyring",
        "keyring.backends.Windows",
        "win32ctypes",
        "win32ctypes.core",
        "win32ctypes.pywin32",
        "win32ctypes.pywin32.pywintypes",
        "win32ctypes.pywin32.win32cred",
    ),
}


class PackagingError(Exception):
    """A packaging input or build step failed safely."""


@dataclass(frozen=True, slots=True)
class BuildManifest:
    root: Path
    platform: PlatformName
    assets: tuple[tuple[Path, str], ...]
    helper: tuple[tuple[Path, str], ...]
    hidden_imports: tuple[str, ...]
    metadata_packages: tuple[str, ...]


def repository_root() -> Path:
    """Return the repository root independent of the caller's directory."""
    return Path(__file__).resolve().parents[1]


def host_platform() -> PlatformName:
    """Return the supported packaging platform name for this host."""
    return "windows" if sys.platform.startswith("win") else "linux"


def application_version(root: Path | None = None) -> str:
    """Read the artifact version from ``trophytracker.__version__``."""
    base = repository_root() if root is None else Path(root)
    source = str(base / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    from trophytracker import __version__

    if not isinstance(__version__, str) or not __version__.strip():
        raise PackagingError("trophytracker.__version__ must be a non-empty string.")
    return __version__.strip()


def linux_folder_path(dist: Path) -> Path:
    return Path(dist) / "TrophyTracker"


def linux_executable_path(dist: Path) -> Path:
    return linux_folder_path(dist) / "TrophyTracker"


def appimage_path(dist: Path, version: str) -> Path:
    return Path(dist) / f"TrophyTracker-{version}-x86_64.AppImage"


def windows_folder_path(dist: Path) -> Path:
    return Path(dist) / "windows" / "TrophyTracker"


def windows_executable_path(dist: Path) -> Path:
    return windows_folder_path(dist) / "TrophyTracker.exe"


def windows_zip_path(dist: Path, version: str) -> Path:
    return Path(dist) / f"TrophyTracker-{version}-windows-x86_64-portable.zip"


def runtime_assets(root: Path | None = None) -> tuple[tuple[Path, str], ...]:
    """Return approved runtime artwork and fonts as (source, bundle path)."""
    base = repository_root() if root is None else Path(root)
    entries: list[tuple[Path, str]] = []
    for folder, names in (("branding", RUNTIME_BRANDING), ("fonts", RUNTIME_FONTS),
                          ("consoles", RUNTIME_CONSOLES)):
        for name in names:
            source = base / "assets" / folder / name
            if not source.is_file():
                raise PackagingError(f"Required runtime asset is missing: {source}")
            entries.append((source, f"assets/{folder}/{name}"))
    return tuple(entries)


def rahasher_inputs(root: Path | None = None,
                    platform: PlatformName | None = None) -> tuple[tuple[Path, str], ...]:
    """Return the optional RAHasher file set, enforcing all-or-none notices."""
    base = repository_root() if root is None else Path(root)
    target = host_platform() if platform is None else platform
    if target not in RAHASHER_FILES:
        raise PackagingError(f"Unsupported packaging platform: {target}")
    folder = base / "tools" / "rahasher"
    executable_name = RAHASHER_FILES[target]
    executable = folder / executable_name
    if not executable.is_file():
        return ()
    missing = [name for name in RAHASHER_NOTICES if not (folder / name).is_file()]
    if missing:
        raise PackagingError(
            "RAHasher licensing files are missing: "
            + ", ".join(missing)
            + ". Bundle the executable together with RAHasher-COPYING.txt "
              "and RAHasher-SOURCE.txt, or omit the executable.")
    entries = [(executable, f"tools/rahasher/{executable_name}")]
    entries.extend((folder / name, f"tools/rahasher/{name}") for name in RAHASHER_NOTICES)
    return tuple(entries)


def vault_hidden_imports(platform: PlatformName | None = None) -> tuple[str, ...]:
    """Return explicit credential-vault backend imports for a frozen build."""
    target = host_platform() if platform is None else platform
    if target not in VAULT_HIDDEN_IMPORTS:
        raise PackagingError(f"Unsupported packaging platform: {target}")
    return VAULT_HIDDEN_IMPORTS[target]


def build_manifest(root: Path | None = None,
                   platform: PlatformName | None = None) -> BuildManifest:
    """Validate and return everything a frozen build must include."""
    base = repository_root() if root is None else Path(root)
    target = host_platform() if platform is None else platform
    return BuildManifest(
        root=base,
        platform=target,
        assets=runtime_assets(base),
        helper=rahasher_inputs(base, target),
        hidden_imports=vault_hidden_imports(target),
        metadata_packages=("keyring",),
    )
