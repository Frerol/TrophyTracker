from pathlib import Path
from threading import Condition, Event
import unittest


class FakeProcess:
    def __init__(self, *, pid: int = 4321, returncode: int | None = None) -> None:
        self.pid = pid
        self._condition = Condition()
        self._returncode = returncode
        self._abandoned = False
        self.terminated = False
        self.killed = False
        self.waits = 0
        self.polls = 0
        self.waiting = Event()

    @property
    def returncode(self) -> int | None:
        with self._condition:
            return self._returncode

    @returncode.setter
    def returncode(self, value: int | None) -> None:
        with self._condition:
            self._returncode = value
            self._condition.notify_all()

    def poll(self) -> int | None:
        with self._condition:
            self.polls += 1
            return self._returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def abandon(self) -> None:
        """Release a blocked wait as if the observer process disappeared."""
        with self._condition:
            self._abandoned = True
            self._condition.notify_all()

    def wait(self, timeout: float | None = None) -> int:
        with self._condition:
            self.waits += 1
            self.waiting.set()
            if self._returncode is None and not self._abandoned:
                predicate = lambda: self._returncode is not None or self._abandoned
                if timeout is None:
                    self._condition.wait_for(predicate)
                else:
                    self._condition.wait_for(predicate, timeout)
            if self._abandoned:
                raise OSError("The observing process closed.")
            return 0 if self._returncode is None else self._returncode


class FakeInventoryProcess(FakeProcess):
    def __init__(
        self,
        *,
        output: str = "",
        returncode: int = 0,
        on_communicate=None,
    ) -> None:
        super().__init__(returncode=returncode)
        self.output = output
        self._on_communicate = on_communicate

    def communicate(self, timeout: float | None = None):
        if self._on_communicate is not None:
            return self._on_communicate(self, timeout)
        return self.output, ""


def executable(path: Path, content: bytes = b"#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(0o755)
    return path


def symlink_or_skip(test: unittest.TestCase, link: Path, target: Path, *, directory: bool = False) -> None:
    """Create a link, or skip where Windows does not let this user create one."""
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        test.skipTest("symbolic links need Developer Mode or administrator rights")


def plain(path: Path, content: bytes = b"not executable\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path
