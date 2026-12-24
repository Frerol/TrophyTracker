"""Spawn external programs using the host's library search settings."""
from collections.abc import Mapping, Sequence
import ctypes
import os
import subprocess
import sys
from threading import Lock
from typing import Any

_spawn_lock = Lock()


def child_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy the supplied environment or restore the host environment for a child."""
    environment = dict(os.environ if environ is None else environ)
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
        if original:
            environment["LD_LIBRARY_PATH"] = original
        else:
            environment.pop("LD_LIBRARY_PATH", None)
        environment.pop("QT_PLUGIN_PATH", None)
        environment.pop("QT_QPA_PLATFORM_PLUGIN_PATH", None)
    return environment


def _set_dll_directory(path: str | None) -> None:
    set_directory = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    set_directory.argtypes = (ctypes.c_wchar_p,)
    set_directory.restype = ctypes.c_int
    if not set_directory(path):
        raise ctypes.WinError(ctypes.get_last_error())


def spawn_child(argv: Sequence[str | os.PathLike[str]], *,
                env: Mapping[str, str] | None = None, **options: Any) -> subprocess.Popen[Any]:
    """Start an external process and return its handle without waiting."""
    if options.pop("shell", False):
        raise ValueError("External programs must be spawned without a shell.")
    environment = child_environment() if env is None else dict(env)
    if not (sys.platform == "win32" and getattr(sys, "frozen", False)):
        return subprocess.Popen(argv, env=environment, shell=False, **options)

    bundle_path = os.fsdecode(sys._MEIPASS)
    with _spawn_lock:
        _set_dll_directory(None)
        try:
            return subprocess.Popen(argv, env=environment, shell=False, **options)
        finally:
            _set_dll_directory(bundle_path)
