"""Native backups and sanitized portable exports."""
from __future__ import annotations

from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from ..foundation import Foundation
from ..jobs import Cancellation
from ..errors import StorageError
from .models import ImportSummary, LegacyKeyReader, LegacySource

_log = logging.getLogger(__name__)


class Transfer:
    def __init__(self, foundation: Foundation, source_vault: LegacyKeyReader) -> None:
        self._foundation = foundation
        self._source_vault = source_vault

    def import_legacy(self, source: LegacySource, token: Cancellation) -> ImportSummary:
        from .legacy import import_legacy

        return import_legacy(self._foundation, self._source_vault, source, token)

    def backup(self, destination: Path | None = None) -> Path:
        return self._foundation.maintenance.backup(destination)

    def export(self, token: Cancellation, destination: Path | None = None) -> Path:
        token.check()
        source = self._foundation.paths.database
        if destination is None:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            destination = self._foundation.paths.exports / (
                f"trophytracker-export-{stamp}-{uuid4().hex}.db"
            )
        else:
            destination = Path(destination)
            _validate_destination(source, destination)
        if destination.exists() or destination.is_symlink():
            raise StorageError("Choose a new export destination that does not exist.")
        with tempfile.TemporaryDirectory(prefix="trophytracker-export-") as directory:
            staged = Path(directory) / "export.db"
            self._foundation.maintenance.backup(staged)
            token.check()
            self._foundation.maintenance.scrub_export_snapshot(staged)
            token.check()
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                _publish_copy(staged, destination)
            except FileExistsError:
                raise StorageError("Choose a new export destination that does not exist.") from None
            except OSError:
                raise StorageError("Could not write the portable export.") from None
        _log.info("Created portable export %s", destination)
        return destination


def _validate_destination(source: Path, destination: Path) -> None:
    try:
        if destination.resolve(strict=False) == source.resolve(strict=False):
            raise StorageError("The export destination must differ from the database.")
    except OSError:
        raise StorageError("Could not inspect the export destination.") from None


def _publish_copy(staged: Path, destination: Path) -> None:
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    created = True
    try:
        with os.fdopen(descriptor, "wb") as output, staged.open("rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        created = False
    finally:
        if created:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
