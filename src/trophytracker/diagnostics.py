"""Application logging and crash capture."""
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import re
import sys
import threading
from typing import TextIO
from urllib.parse import quote, quote_plus

from .paths import AppPaths


class Redactor:
    def __init__(self) -> None:
        self._secrets: set[str] = set()
        self._lock = threading.Lock()

    def register(self, secret: str) -> None:
        if secret:
            with self._lock:
                self._secrets.update((secret, quote(secret, safe=""), quote_plus(secret)))

    def redact(self, message: str) -> str:
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        if secrets:
            pattern = "|".join(re.escape(secret) for secret in secrets)
            message = re.sub(pattern, "***", message)
        return re.sub(r"""(?i)([?&]y=)[^&\s'"]+""", r"\g<1>***", message)


redactor = Redactor()


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redactor.redact(super().format(record))


def configure_logging(paths: AppPaths, *, stream: TextIO | None = None) -> None:
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("trophytracker")
    log.setLevel(logging.INFO)
    log.propagate = False
    formatter = _Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    handlers = (
        logging.StreamHandler(stream),
        RotatingFileHandler(paths.log, maxBytes=5 * 1024**2, backupCount=3, encoding="utf-8"),
    )
    for handler in log.handlers[:]:
        log.removeHandler(handler)
        handler.close()
    for handler in handlers:
        handler.setFormatter(formatter)
        log.addHandler(handler)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_thread_uncaught
    log.info("TrophyTracker starting")


def _log_uncaught(exc_type, value, traceback) -> None:
    logging.getLogger("trophytracker").critical(
        "Uncaught Python exception", exc_info=(exc_type, value, traceback))


def _log_thread_uncaught(args: threading.ExceptHookArgs) -> None:
    _log_uncaught(args.exc_type, args.exc_value, args.exc_traceback)


_crash_file = None


def enable_native_crash_log(paths: AppPaths) -> None:
    global _crash_file
    if _crash_file is None:
        paths.crash_log.parent.mkdir(parents=True, exist_ok=True)
        _crash_file = paths.crash_log.open("ab")
        faulthandler.enable(file=_crash_file)
