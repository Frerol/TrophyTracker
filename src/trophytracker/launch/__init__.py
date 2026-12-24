"""Emulator discovery, configuration-aware command lines and guarded launches."""
from .arguments import launch_arguments
from .cores import CoreDiscoveryResult, InstalledCore, discover_cores
from .environment import child_environment
from .models import (
    DiscoveryResult,
    EmulatorCandidate,
    LaunchResult,
    LocalSession,
    MissingEmulatorError,
    MissingRomError,
)
from .service import Launch

__all__ = [
    "CoreDiscoveryResult",
    "DiscoveryResult",
    "EmulatorCandidate",
    "InstalledCore",
    "Launch",
    "LaunchResult",
    "LocalSession",
    "MissingEmulatorError",
    "MissingRomError",
    "child_environment",
    "discover_cores",
    "launch_arguments",
]
