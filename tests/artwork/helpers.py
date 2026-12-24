from __future__ import annotations

from io import BytesIO
import json
import struct
import zlib

from PIL import Image

from trophytracker.artwork import Artwork
from trophytracker.artwork.models import ArtRequest, ArtworkImage
from trophytracker.domain import Console, Fingerprint, Game

from tests.support import FoundationTest, NOW


def image_bytes(color=(255, 0, 0, 255), size=(8, 8), fmt="PNG", mode="RGBA") -> bytes:
    image = Image.new(mode, size, color)
    output = BytesIO()
    image.save(output, format=fmt)
    image.close()
    return output.getvalue()


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data +
            struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def oversized_png(width: int = 4001, height: int = 4000) -> bytes:
    return (b"\x89PNG\r\n\x1a\n" +
            png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
            png_chunk(b"IEND", b""))


def json_bytes(value: object) -> bytes:
    return json.dumps(value).encode("utf-8")


class FakeResponse:
    def __init__(self, body: bytes = b"", status: int = 200,
                 chunks: list[bytes] | None = None) -> None:
        self.status_code = status
        self._body = body
        self._chunks = chunks
        self.closed = False

    def iter_content(self, chunk_size: int = 8192):
        if self._chunks is not None:
            yield from self._chunks
            return
        for offset in range(0, len(self._body), chunk_size):
            yield self._body[offset:offset + chunk_size]

    @property
    def content(self) -> bytes:
        if self._chunks is not None:
            return b"".join(self._chunks)
        return self._body

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, handler=None) -> None:
        self.calls: list[tuple[str, object, bool]] = []
        self.handler = handler or (lambda url, timeout: FakeResponse(b"", 404))

    def get(self, url: str, timeout=None, stream: bool = False):
        self.calls.append((url, timeout, stream))
        result = self.handler(url, timeout)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, tuple):
            status, body = result
            return FakeResponse(body, status)
        return result

    def urls(self) -> list[str]:
        return [call[0] for call in self.calls]


class FakeSuggest:
    def __init__(self, result=None) -> None:
        self.calls: list[tuple[str, tuple[Game, ...], float]] = []
        self.result = result

    def __call__(self, title, candidates, *, cutoff=0.60):
        self.calls.append((title, tuple(candidates), cutoff))
        return self.result


class ArtworkCase(FoundationTest):
    def setUp(self) -> None:
        super().setUp()
        self.session = FakeSession()
        self.suggest = FakeSuggest()
        self.art = Artwork(self.app, self.suggest, lambda: self.session)

    def new_artwork(self) -> Artwork:
        return Artwork(self.app, self.suggest, lambda: self.session)

    def add_console(self, console_id: int = 5, name: str = "Game Boy Advance") -> None:
        self.app.catalog.save_consoles([Console(console_id, name)])

    def add_game(self, game_id: int = 1, console_id: int = 5,
                 title: str = "Beacon", icon: str | None = "/Images/Game.png") -> Game:
        if not any(console.id == console_id for console in self.app.catalog.consoles()):
            self.add_console(console_id, f"Console {console_id}")
        game = Game(game_id, console_id, title, icon)
        self.app.catalog.save_games([game])
        return self.app.catalog.game(game.id)

    def index(
        self,
        name: str,
        *,
        console_id: int = 5,
        game_id: int | None = None,
        account_id: int | None = None,
        create: bool = True,
        content: bytes = b"rom",
    ):
        path = self.paths.root / "games" / name
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        if game_id is not None and not any(
                console.id == console_id for console in self.app.catalog.consoles()):
            self.add_console(console_id, f"Console {console_id}")
        return self.app.roms.save_scan(
            account_id if account_id is not None else self.owner,
            path, console_id, None, Fingerprint(len(content), 1), NOW, game_id)

    @property
    def owner(self) -> int:
        if not hasattr(self, "_owner"):
            self._owner = self.add_account("Alice")
        return self._owner

    def load(self, request: ArtRequest, artwork: Artwork | None = None) -> ArtworkImage | None:
        from trophytracker.jobs import Cancellation

        return (artwork or self.art).load(request, Cancellation())
