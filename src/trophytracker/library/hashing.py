"""Console-aware hashing with local helpers and bounded scratch lifetimes."""

from collections.abc import Callable, Mapping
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
from typing import Literal
from zipfile import BadZipFile, ZipFile
import zlib

from .. import child_process, paths
from ..jobs import Cancellation
from ..paths import AppPaths
from .disc import psp_disc
from .formats import suffix, zip_member

CACHE = "trophytracker-disc-hash"
CHUNK = 1024 * 1024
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
    deadline = time.monotonic() + timeout
    try:
        while True:
            token.check()
            remaining = deadline - time.monotonic()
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


class RomHasher:
    def __init__(self, paths: AppPaths,
                 child_environment: Callable[[], Mapping[str, str]]) -> None:
        self._paths = paths
        self._child_environment = child_environment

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

    @staticmethod
    def _rahash(helper: str | None, path: Path, console_id: int, token: Cancellation,
                env: Mapping[str, str]) -> str | None:
        if helper is None:
            return None
        output = _run([helper, str(console_id), str(path)], env, token, 600, capture=True)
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

    def _convert(self, helper: str | None, path: Path, console_id: int, token: Cancellation,
                 env: Mapping[str, str]) -> str | None:
        name = path.name
        if helper is None:
            self._conversion_failed(name, "required tool is missing: RAHasher is not available.")
            return None
        dolphin = _which("dolphin-tool", env)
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
        if digest := self._rahash(helper, path, console_id, token, env):
            return HashResult(digest, "rahasher")
        if dolphin_container:
            digest = self._convert(helper, path, console_id, token, env)
            return HashResult(digest, "converted-disc" if digest else "unavailable")
        if console_id == 41 and kind in {"iso", "cso"}:
            digest = psp_disc(path, token)
            if isinstance(digest, str):
                return HashResult(digest, "psp-disc")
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
                                    while True:
                                        token.check()
                                        data = source.read(CHUNK)
                                        if not data:
                                            break
                                        target.write(data)
                            except (BadZipFile, RuntimeError, EOFError, zlib.error, ValueError) as error:
                                raise OSError("The selected ZIP member could not be read.") from error
                            return self._hash_file(extracted, console_id, token, env)
        return self._hash_file(path, console_id, token, env)
