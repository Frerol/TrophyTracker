"""Read the ISO9660 entries used by PSP identification and hashing."""

import hashlib
from pathlib import Path
import struct
from typing import BinaryIO
import zlib

from ..jobs import Cancellation

SECTOR = 2048
ENTRY_LIMIT = 64 * 1024 * 1024


class DamagedDisc(OSError):
    """A recognized disc structure was incomplete or invalid."""


class Image:
    def __init__(self, stream: BinaryIO, token: Cancellation) -> None:
        self.stream = stream
        self.token = token
        self.file_size = self.length = stream.seek(0, 2)
        self.block_size = 0
        self.cached_number = -1
        self.cached_block = b""
        self.supported = True
        if self.raw(0, min(4, self.length)) == b"CISO":
            header = self.raw(0, 24)
            start, length, block_size, version, self.shift = struct.unpack_from("<IQIBB", header, 4)
            if version != 1:
                self.supported = False
                return
            if start < 24 or not block_size:
                raise DamagedDisc()
            blocks = (length + block_size - 1) // block_size
            if blocks > 8_388_608 or not blocks:
                raise DamagedDisc()
            self.index = self.raw(start, 4 * (blocks + 1))
            self.data_start = start + len(self.index)
            self.block_size = block_size
            self.length = length

    def raw(self, offset: int, size: int) -> bytes:
        self.token.check()
        if offset + size > self.file_size:
            raise DamagedDisc()
        self.stream.seek(offset)
        data = self.stream.read(size)
        if len(data) != size:
            raise DamagedDisc()
        return data

    def read_block(self, number: int, inside: int, count: int) -> bytes:
        if self.cached_number == number:
            return self.cached_block[inside:inside + count]
        entry, end = struct.unpack_from("<II", self.index, number * 4)
        start = (entry & 0x7fffffff) << self.shift
        end = min((end & 0x7fffffff) << self.shift, self.file_size)
        size = min(self.block_size, self.length - number * self.block_size)
        if start < self.data_start or end <= start:
            raise DamagedDisc()
        if entry & 0x80000000:
            if end - start < size:
                raise DamagedDisc()
            return self.raw(start + inside, count)
        if size <= 1024 * 1024:
            self.cached_block = self.inflate(start, end, size, 0, size)
            self.cached_number = number
            return self.cached_block[inside:inside + count]
        return self.inflate(start, end, size, inside, count)

    def inflate(self, start: int, end: int, size: int, inside: int, count: int) -> bytes:
        decoder = zlib.decompressobj(-15)
        data = bytearray()
        position = 0
        pending = b""
        try:
            while not decoder.eof and (pending or start < end):
                self.token.check()
                if not pending:
                    chunk_size = min(end - start, 65536)
                    pending = self.raw(start, chunk_size)
                    start += chunk_size
                chunk = decoder.decompress(pending, min(65536, size + 1 - position))
                pending = decoder.unconsumed_tail
                next_position = position + len(chunk)
                if next_position > size:
                    raise DamagedDisc()
                if next_position > inside and position < inside + count:
                    data.extend(chunk[max(0, inside - position):inside + count - position])
                position = next_position
        except zlib.error:
            raise DamagedDisc() from None
        if not decoder.eof or position != size:
            raise DamagedDisc()
        return bytes(data)

    def read(self, offset: int, size: int) -> bytes:
        if offset + size > self.length:
            raise DamagedDisc()
        if not self.block_size:
            return self.raw(offset, size)
        output = bytearray()
        while size:
            self.token.check()
            number, inside = divmod(offset, self.block_size)
            count = min(size, self.block_size - inside)
            output.extend(self.read_block(number, inside, count))
            size -= count
            offset += count
        return bytes(output)


def _extent(record: bytes) -> tuple[int, int]:
    if len(record) < 34:
        raise DamagedDisc()
    return struct.unpack_from("<I", record, 2)[0] * SECTOR, struct.unpack_from("<I", record, 10)[0]


def _find(image: Image, extent: tuple[int, int], name: bytes, *,
          directory: bool = False, root: bool = False) -> tuple[int, int] | None:
    offset, size = extent
    if not root:
        size = min(size, SECTOR)
    for position in range(0, size, SECTOR):
        sector = image.read(offset + position, min(SECTOR, size - position))
        index = 0
        while index < len(sector) and sector[index]:
            end = index + sector[index]
            record = sector[index:end]
            if end > len(sector) or len(record) < 34 or 33 + record[32] > len(record):
                raise DamagedDisc()
            identifier = record[33:33 + record[32]].split(b";", 1)[0].upper()
            if identifier == name and bool(record[25] & 2) == directory:
                return _extent(record)
            index = end
    return None


def psp_disc(path: Path, token: Cancellation, *, probe: bool = False) -> str | bool | None:
    with path.open("rb") as stream:
        image = Image(stream, token)
        offset = 16 * SECTOR
        if not image.supported or image.length < offset + 6:
            return None
        if image.read(offset + 1, 5) != b"CD001":
            return None
        root = _extent(image.read(offset + 156, 34))
        game = _find(image, root, b"PSP_GAME", directory=True, root=True)
        if game is None:
            return None
        param = _find(image, game, b"PARAM.SFO")
        if param is None:
            return None
        if probe:
            return True
        system = _find(image, game, b"SYSDIR", directory=True)
        boot = _find(image, system, b"EBOOT.BIN") if system else None
        if boot is None:
            return None
        digest = hashlib.md5(usedforsecurity=False)
        for start, size in (param, boot):
            limit = min(size, ENTRY_LIMIT)
            for position in range(0, limit, 1024 * 1024):
                digest.update(image.read(start + position, min(1024 * 1024, limit - position)))
        return digest.hexdigest()
