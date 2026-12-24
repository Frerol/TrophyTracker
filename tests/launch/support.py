from pathlib import Path


class FakeProcess:
    def __init__(self, *, pid: int = 4321, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self.waits = 0

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        return 0 if self.returncode is None else self.returncode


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


def plain(path: Path, content: bytes = b"not executable\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path
