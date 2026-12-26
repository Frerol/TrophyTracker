"""Console-aware hashing with local helpers and bounded scratch lifetimes."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import errno
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from typing import BinaryIO, Literal
from zipfile import BadZipFile, ZipFile
import zlib

from .. import child_process, paths
from ..jobs import Cancellation
from ..paths import AppPaths
from .disc import psp_disc
from .formats import suffix, zip_member

CACHE = "trophytracker-disc-hash"
CHUNK = 1024 * 1024
# These name other files beside them, so a copy elsewhere cannot be hashed.
_DISC_SHEETS = frozenset({"cue", "gdi", "m3u"})
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class HashResult:
    digest: str | None
    method: Literal["rahasher", "psp-disc", "whole-file", "converted-disc", "unavailable"]


def _run(command: list[str], env: Mapping[str, str], token: Cancellation,
         timeout: float, *, capture: bool = False) -> bytes | None:
    token.check()
    try:
        process = child_process.spawn_child(
            command, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError:
        return None
    # Sleep suspends the helper but not the Windows monotonic clock, so one long
    # gap between polls must not use up the time limit.
    remaining = timeout
    previous = time.monotonic()
    try:
        while True:
            token.check()
            now = time.monotonic()
            remaining -= min(now - previous, 1.0)
            previous = now
            if remaining <= 0:
                return None
            try:
                output, _ = process.communicate(timeout=min(0.1, remaining))
            except subprocess.TimeoutExpired:
                continue
            token.check()
            return (output or b"") if process.returncode == 0 else None
    finally:
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL)
            elif process.poll() is None:
                process.kill()
        except ProcessLookupError:
            pass
        if process.stdout is not None:
            process.stdout.close()
        process.wait()


def _which(name: str, env: Mapping[str, str]) -> str | None:
    return shutil.which(name, path=env.get("PATH", ""))


def _copy_stream(source: BinaryIO, target: BinaryIO, token: Cancellation) -> None:
    while True:
        token.check()
        data = source.read(CHUNK)
        if not data:
            return
        target.write(data)


def _in_code_page(text: str) -> bool:
    """Whether a Windows program using the ANSI code page can receive this text."""
    try:
        text.encode("mbcs")
    except UnicodeEncodeError:
        return False
    return True


def _short_path(path: Path) -> Path | None:
    """Replace only the names outside the code page with their 8.3 names, if they have one."""
    result = Path(path.anchor)
    for part in path.parts[1:]:
        candidate = result / part
        if not _in_code_page(part):
            buffer = ctypes.create_unicode_buffer(32768)
            if not ctypes.windll.kernel32.GetShortPathNameW(str(candidate), buffer, len(buffer)):
                return None
            candidate = result / Path(buffer.value).name
        result = candidate
    return result if _in_code_page(str(result)) else None


class RomHasher:
    def __init__(self, paths: AppPaths,
                 child_environment: Callable[[], Mapping[str, str]],
                 dolphin_folders: Callable[[], Iterable[Path]] = tuple) -> None:
        self._paths = paths
        self._child_environment = child_environment
        self._dolphin_folders = dolphin_folders

    def _helper(self, env: Mapping[str, str]) -> str | None:
        override = env.get("RETROCHEEVOS_RAHASHER")
        if override and (found := _which(override, env)):
            return found
        name = "RAHasher.exe" if os.name == "nt" else "RAHasher"
        locations = []
        if getattr(sys, "frozen", False):
            executable_root = Path(sys.executable).parent
            bundle = Path(getattr(sys, "_MEIPASS", executable_root))
            locations.extend((bundle / "tools", executable_root / "tools"))
        else:
            locations.append(paths.checkout_root() / "tools")
        for tools in locations:
            for folder in (tools / "rahasher", tools):
                if found := _which(str(folder / name), env):
                    return found
        if getattr(sys, "frozen", False):
            if found := _which(str(executable_root / name), env):
                return found
        return _which(name, env)

    @contextmanager
    def _helper_path(self, path: Path, token: Cancellation) -> Iterator[Path]:
        """Give RAHasher a path it can open: on Windows it only reads the ANSI code page."""
        if os.name != "nt" or _in_code_page(str(path)):
            yield path
            return
        short = _short_path(path)
        if short is not None or suffix(path) in _DISC_SHEETS:
            yield short or path
            return
        with TemporaryDirectory(dir=self._scratch()) as directory:
            copy = Path(directory) / f"rom{path.suffix}"
            with path.open("rb") as source, copy.open("xb") as target:
                _copy_stream(source, target, token)
            yield copy

    def _rahash(self, helper: str | None, path: Path, console_id: int, token: Cancellation,
                env: Mapping[str, str]) -> str | None:
        if helper is None:
            return None
        with self._helper_path(path, token) as readable:
            output = _run([helper, str(console_id), str(readable)], env, token, 600, capture=True)
        if output is not None and re.fullmatch(rb"[0-9a-f]{32}", output.strip()):
            return output.strip().decode("ascii")
        return None

    def _scratch(self) -> Path:
        cache = self._paths.cache(CACHE)
        cache.mkdir(parents=True, exist_ok=True)
        return cache

    @staticmethod
    def _conversion_failed(name: str, reason: str) -> None:
        _LOG.warning("Dolphin conversion failed for %s: %s", name, reason)

    @staticmethod
    def _disk_full(error: OSError) -> bool:
        return error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", None)}

    @staticmethod
    def _scratch_exhausted(folder: Path) -> bool:
        try:
            return shutil.disk_usage(folder).free < 768 * 1024**2
        except OSError:
            return False

    def _dolphin_tool(self, env: Mapping[str, str]) -> str | None:
        if found := _which("dolphin-tool", env):
            return found
        if os.name != "nt":
            return None
        # Dolphin for Windows is a folder outside PATH and names the tool differently.
        if found := _which("DolphinTool.exe", env):
            return found
        for folder in self._dolphin_folders():
            if found := _which(str(folder / "DolphinTool.exe"), env):
                return found
        return None

    def _convert(self, helper: str | None, path: Path, console_id: int, token: Cancellation,
                 env: Mapping[str, str]) -> str | None:
        name = path.name
        if helper is None:
            self._conversion_failed(name, "required tool is missing: RAHasher is not available.")
            return None
        dolphin = self._dolphin_tool(env)
        flatpak = _which("flatpak", env) if dolphin is None else None
        app = "org.DolphinEmu.dolphin-emu"
        if dolphin is None and (
            flatpak is None or _run([flatpak, "info", app], env, token, 5) is None
        ):
            self._conversion_failed(
                name,
                "required tool is missing: dolphin-tool is not available and the "
                "Dolphin Flatpak is not installed.",
            )
            return None

        try:
            scratch = self._scratch()
        except OSError as error:
            self._conversion_failed(
                name,
                "not enough space in the application cache."
                if self._disk_full(error)
                else "not enough space or the application cache is unavailable.",
            )
            return None
        try:
            with TemporaryDirectory(prefix="trophytracker-", dir=scratch) as directory:
                output = Path(directory) / "disc.iso"
                if dolphin is not None:
                    command = [dolphin]
                else:
                    command = [
                        flatpak, "run", "--die-with-parent", f"--filesystem={path.parent}:ro",
                        f"--filesystem={output.parent}:rw", "--command=dolphin-tool", app,
                    ]
                arguments = ["convert", "-i", str(path), "-o", str(output), "-f", "iso"]
                try:
                    converted = _run(command + arguments, env, token, 180)
                except OSError:
                    converted = None
                if converted is None:
                    self._conversion_failed(
                        name,
                        "not enough space on the application cache disk."
                        if self._scratch_exhausted(output.parent)
                        else "conversion failed or timed out.",
                    )
                    return None
                try:
                    complete = output.is_file() and output.stat().st_size > 0
                except OSError:
                    complete = False
                if not complete:
                    self._conversion_failed(name, "conversion failed or timed out.")
                    return None
                digest = self._rahash(helper, output, console_id, token, env)
                if digest is None:
                    self._conversion_failed(name, "hashing the converted disc failed.")
                return digest
        except OSError as error:
            self._conversion_failed(
                name,
                "not enough space in the application cache."
                if self._disk_full(error)
                else "not enough space or the application cache is unavailable.",
            )
        return None

    def _hash_file(self, path: Path, console_id: int, token: Cancellation,
                   env: Mapping[str, str]) -> HashResult:
        # Validate readability even if no digest implementation handles this format.
        with path.open("rb") as source:
            source.read(1)
        kind = suffix(path)
        dolphin_container = kind in {"rvz", "wia", "gcz"}
        if dolphin_container and console_id not in {16, 19}:
            return HashResult(None, "unavailable")
        helper = self._helper(env)
        psp_image = console_id == 41 and kind in {"iso", "cso"}
        copy_error = None
        try:
            digest = self._rahash(helper, path, console_id, token, env)
        except OSError as error:
            # Without its temporary copy RAHasher cannot run, but these have another way.
            if not (dolphin_container or psp_image):
                raise
            digest, copy_error = None, error
        if digest:
            return HashResult(digest, "rahasher")
        if dolphin_container:
            digest = self._convert(helper, path, console_id, token, env)
            return HashResult(digest, "converted-disc" if digest else "unavailable")
        if psp_image:
            digest = psp_disc(path, token)
            if isinstance(digest, str):
                return HashResult(digest, "psp-disc")
        if copy_error is not None:
            raise copy_error
        digest = hashlib.md5(usedforsecurity=False)
        with path.open("rb") as source:
            while True:
                token.check()
                data = source.read(CHUNK)
                if not data:
                    break
                digest.update(data)
        return HashResult(digest.hexdigest(), "whole-file")

    def hash(self, path: Path, console_id: int, token: Cancellation) -> HashResult:
        token.check()
        env = self._child_environment()
        if suffix(path) == "zip":
            try:
                archive = ZipFile(path)
            except (OSError, BadZipFile, ValueError):
                pass
            else:
                with archive:
                    member = zip_member(archive, token)
                    basename = (member.filename.replace("\\", "/").rsplit("/", 1)[-1]
                                if member is not None else "")
                    if member is not None:
                        if ":" in basename or Path(basename).name != basename:
                            raise OSError("The ZIP member does not have a usable basename.")
                        with TemporaryDirectory(dir=self._scratch()) as directory:
                            extracted = Path(directory) / basename
                            try:
                                with archive.open(member) as source, extracted.open("xb") as target:
                                    _copy_stream(source, target, token)
                            except (BadZipFile, RuntimeError, EOFError, zlib.error, ValueError) as error:
                                raise OSError("The selected ZIP member could not be read.") from error
                            return self._hash_file(extracted, console_id, token, env)
        return self._hash_file(path, console_id, token, env)
