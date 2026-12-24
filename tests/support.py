from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trophytracker.foundation import open_foundation
from trophytracker.paths import AppPaths

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


class FakeVault:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.fail = False
        self.calls: list[tuple[str, str, str]] = []

    def _call(self, operation: str, service: str, username: str) -> None:
        self.calls.append((operation, service, username))
        if self.fail:
            raise RuntimeError("unregistered backend secret")

    def get(self, service: str, username: str) -> str | None:
        self._call("get", service, username)
        return self.values.get((service, username))

    def set(self, service: str, username: str, key: str) -> None:
        self._call("set", service, username)
        self.values[service, username] = key

    def delete(self, service: str, username: str) -> None:
        self._call("delete", service, username)
        self.values.pop((service, username), None)


class FoundationTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = AppPaths(Path(temp.name))
        self.vault = FakeVault()
        self.app = open_foundation(self.paths, vault=self.vault)

    def add_account(self, username: str = "Alice") -> int:
        return self.app.accounts.save(username, "test-key-12345").id
