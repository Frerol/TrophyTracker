"""Read-only SQLite snapshots that include WAL contents without touching the source."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import shutil
import sqlite3
import tempfile

from ..database import verify_snapshot
from ..errors import StorageError

_HEADER = b"SQLite format 3\x00"


def _signature(paths: tuple[Path, ...]) -> tuple[tuple[int, int, int, int, int] | None, ...]:
    values: list[tuple[int, int, int, int, int] | None] = []
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            values.append(None)
        except OSError:
            raise StorageError("Could not inspect the source database.") from None
        else:
            values.append((info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino))
    return tuple(values)


@contextmanager
def snapshot_database(source: Path, *, label: str = "source database") -> Iterator[sqlite3.Connection]:
    """Yield a verified snapshot without letting SQLite open the source files."""
    if not source.is_file():
        raise StorageError(f"The {label} does not exist.")
    wal = source.with_name(source.name + "-wal")
    shm = source.with_name(source.name + "-shm")
    journal = source.with_name(source.name + "-journal")
    companions = (source, wal, shm, journal)
    with tempfile.TemporaryDirectory(prefix="trophytracker-snapshot-") as directory:
        snapshot = Path(directory) / "snapshot.db"
        before = _signature(companions)
        try:
            with source.open("rb") as handle:
                header = handle.read(100)
            is_wal = (len(header) >= 20 and header.startswith(_HEADER)
                      and (header[18] == 2 or header[19] == 2))
            if before[3] is not None and before[3][0]:
                raise StorageError(
                    "The source has a rollback journal. Close the old application and try again."
                )
            shutil.copyfile(source, snapshot)
            if is_wal and before[1] is not None:
                shutil.copyfile(wal, snapshot.with_name(snapshot.name + "-wal"))
        except OSError:
            raise StorageError("Could not read the source database.") from None
        if _signature(companions) != before:
            raise StorageError(
                "The source database changed while it was being read. "
                "Close the old application and try again."
            )
        try:
            with closing(sqlite3.connect(snapshot, isolation_level=None)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only=ON")
                verify_snapshot(connection)
                yield connection
        except StorageError:
            raise
        except sqlite3.Error:
            raise StorageError("The source database is corrupt or unreadable.") from None
