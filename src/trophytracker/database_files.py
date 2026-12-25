"""Filesystem operations for an exclusively owned SQLite database."""
import os
from pathlib import Path
import shutil


def database_files(path: Path) -> tuple[Path, ...]:
    return (path, *(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal")))


def restore_marker(path: Path) -> Path:
    return path.with_name(path.name + ".restore-pending")


def file_signature(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def copy_database_files(path: Path, directory: Path, *, durable: bool = False) -> None:
    """Copy the main file and every existing companion without opening SQLite."""
    files = database_files(path)
    signatures = tuple(map(file_signature, files))
    if signatures[0] is None:
        raise FileNotFoundError(path)
    for source, signature in zip(files, signatures, strict=True):
        if signature is None:
            continue
        with source.open("rb") as reader, (directory / source.name).open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            if durable:
                writer.flush()
                os.fsync(writer.fileno())
    if tuple(map(file_signature, files)) != signatures:
        raise OSError("The database files changed during copying.")


def sync_directory(path: Path) -> None:
    """Flush directory entries on platforms that support opening directories."""
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
