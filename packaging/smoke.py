#!/usr/bin/env python3
"""Startup smoke check for a packaged TrophyTracker executable."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

STARTUP_SECONDS = 20.0
POLL_SECONDS = 0.25
SHUTDOWN_SECONDS = 10.0
OUTPUT_TAIL_LINES = 20


@dataclass(frozen=True, slots=True)
class AttemptResult:
    success: bool
    early_exit: bool
    status: int | None
    survival: float
    output: str
    reason: str = ""


def isolated_environment(base: Path, executable: Path, *, offscreen: bool
                         ) -> tuple[dict[str, str], Path]:
    """Build an isolated environment and return it with the expected data root."""
    home = base / "home"
    local = base / "localappdata"
    appdata = base / "appdata"
    xdg_data = base / "xdg-data"
    xdg_config = base / "xdg-config"
    xdg_cache = base / "xdg-cache"
    xdg_state = base / "xdg-state"
    temporary = base / "tmp"
    runtime = base / "runtime"
    for directory in (home, local, appdata, xdg_data, xdg_config, xdg_cache, xdg_state,
                      temporary):
        directory.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    try:
        runtime.chmod(0o700)
    except OSError:
        pass

    environment = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "QT_QPA_PLATFORM",
                "APPIMAGE_EXTRACT_AND_RUN"):
        environment.pop(key, None)
    environment.update({
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(local),
        "XDG_DATA_HOME": str(xdg_data),
        "XDG_CONFIG_HOME": str(xdg_config),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_STATE_HOME": str(xdg_state),
        "XDG_RUNTIME_DIR": str(runtime),
        "TMPDIR": str(temporary),
        "TEMP": str(temporary),
        "TMP": str(temporary),
    })
    if offscreen:
        environment["QT_QPA_PLATFORM"] = "offscreen"
    if executable.name.lower().endswith(".appimage"):
        environment["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    expected_root = (local if sys.platform == "win32" else xdg_data) / "TrophyTracker"
    return environment, expected_root


def _shutdown(process: subprocess.Popen[bytes], timeout: float) -> None:
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def run_attempt(executable: Path, environment: dict[str, str],
                expected_root: Path, *, working_directory: Path | None = None,
                startup_seconds: float | None = None,
                poll_seconds: float | None = None,
                shutdown_seconds: float | None = None) -> AttemptResult:
    """Launch one attempt, poll until the deadline and inspect its data root."""
    startup = STARTUP_SECONDS if startup_seconds is None else startup_seconds
    poll = POLL_SECONDS if poll_seconds is None else poll_seconds
    shutdown = SHUTDOWN_SECONDS if shutdown_seconds is None else shutdown_seconds
    with tempfile.TemporaryFile() as captured:
        try:
            process = subprocess.Popen(
                [str(executable)],
                stdin=subprocess.DEVNULL,
                stdout=captured,
                stderr=subprocess.STDOUT,
                cwd=str(working_directory) if working_directory is not None else None,
                env=environment,
            )
        except OSError as error:
            return AttemptResult(False, False, None, 0.0, "", f"could not launch process: {error}")

        started = time.monotonic()
        early_exit = False
        status: int | None = None
        reason = ""
        survived = False
        while True:
            current = time.monotonic()
            elapsed = current - started
            exit_status = process.poll()
            if exit_status is not None:
                status = exit_status
                early_exit = True
                break
            if elapsed >= startup:
                survived = True
                break
            time.sleep(min(poll, max(0.0, startup - elapsed)))

        if survived:
            crash_log = expected_root / "logs" / "crash.log"
            database = expected_root / "database" / "trophytracker.db"
            try:
                crash_nonempty = crash_log.is_file() and crash_log.stat().st_size > 0
            except OSError:
                crash_nonempty = True
            if crash_nonempty:
                reason = f"native crash log is not empty: {crash_log}"
            elif not database.is_file():
                reason = f"database was not created: {database}"
            success = not reason
            _shutdown(process, shutdown)
        else:
            success = False
        survival = time.monotonic() - started
        try:
            captured.seek(0)
            output = captured.read().decode("utf-8", errors="replace")
        except OSError:
            output = ""
        return AttemptResult(success, early_exit, status, survival, output, reason)


def _tail(output: str, limit: int = OUTPUT_TAIL_LINES) -> list[str]:
    lines = output.splitlines()
    return lines[-limit:] if lines else []


def _report_failure(result: AttemptResult, *, attempt: int | None = None) -> None:
    prefix = f"Attempt {attempt}: " if attempt is not None else ""
    if result.early_exit:
        print(f"{prefix}startup exited early with status {result.status} "
              f"after {result.survival:.2f} seconds.", file=sys.stderr)
    elif result.reason:
        print(f"{prefix}startup survived {result.survival:.2f} seconds: {result.reason}.",
              file=sys.stderr)
    else:
        print(f"{prefix}startup failed after {result.survival:.2f} seconds.",
              file=sys.stderr)
    tail = _tail(result.output)
    if tail:
        print(f"{prefix}last {len(tail)} lines of output:", file=sys.stderr)
        for line in tail:
            print(line, file=sys.stderr)
    else:
        print(f"{prefix}captured output was empty.", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("Usage: packaging/smoke.py EXECUTABLE", file=sys.stderr)
        return 2
    candidate = Path(arguments[0])
    if not candidate.is_file():
        print(f"Smoke check executable was not found: {candidate}", file=sys.stderr)
        return 2
    executable = candidate.resolve()

    # Windows retries without forced offscreen when the first attempt exits early.
    attempts = [True, False] if sys.platform == "win32" else [True]
    with tempfile.TemporaryDirectory(prefix="trophytracker-smoke-") as temporary:
        base = Path(temporary)
        for index, offscreen in enumerate(attempts, start=1):
            environment, expected_root = isolated_environment(
                base / f"attempt-{index}", executable, offscreen=offscreen)
            working = base / f"work-{index}"
            working.mkdir(parents=True, exist_ok=True)
            result = run_attempt(
                executable, environment, expected_root, working_directory=working)
            if result.success:
                print(f"Startup smoke check passed after {result.survival:.2f} seconds; "
                      f"database created at {expected_root}/database/trophytracker.db")
                return 0
            _report_failure(result, attempt=index if len(attempts) > 1 else None)
            if (sys.platform == "win32" and offscreen and result.early_exit
                    and index < len(attempts)):
                print("Retrying without QT_QPA_PLATFORM=offscreen.", file=sys.stderr)
                continue
            return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
