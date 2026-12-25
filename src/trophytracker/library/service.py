"""Account-scoped scanning, verification, and matching."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
import os
from pathlib import Path
import stat
from typing import Literal

from ..domain import Fingerprint, RomCopy
from ..errors import NotFoundError, ValidationError
from ..foundation import Foundation
from ..jobs import Cancellation, JobContext, JobProgress
from ..roms import normalize_path
from .formats import SKIP_DIRS, detect, excluded_file
from .hashing import RomHasher

IssueCategory = Literal["ambiguous", "unrecognized", "unreadable", "root_failed",
                        "changed", "manual_preserved", "missing"]


@dataclass(frozen=True, slots=True)
class ScanIssue:
    category: IssueCategory
    path: Path
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ScanResult:
    checked: int
    added: int
    unmatched: int
    unchanged: int
    changed: int
    matched: int
    issues: tuple[ScanIssue, ...] = ()
    invalidated_rom_ids: tuple[int, ...] = ()


@dataclass(slots=True)
class _Counts:
    checked: int = 0
    added: int = 0
    unmatched: int = 0
    unchanged: int = 0
    changed: int = 0
    matched: int = 0
    issues: list[ScanIssue] = field(default_factory=list)
    invalidated: dict[int, None] = field(default_factory=dict)

    def result(self) -> ScanResult:
        return ScanResult(self.checked, self.added, self.unmatched, self.unchanged,
                          self.changed, self.matched, tuple(self.issues), tuple(self.invalidated))

    def start(self, ctx: JobContext, phase: str, path: Path, total: int | None = None) -> None:
        ctx.token.check()
        ctx.report(JobProgress(phase, self.checked, total, str(path)))
        self.checked += 1

    def issue(self, category: IssueCategory, path: Path, detail: str = "") -> None:
        self.issues.append(ScanIssue(category, path, detail))

    def saved(self, old: RomCopy | None, current: RomCopy, *,
              changed: bool, proposed: int | None) -> None:
        if old is None:
            self.added += 1
            self.unmatched += current.game_id is None
        elif changed:
            self.changed += 1
            self.issue("changed", current.path)
        else:
            self.unchanged += 1
        self.matched += current.game_id is not None and (old is None or old.game_id != current.game_id)
        if old is not None:
            if (changed or old.game_id != current.game_id or old.console_id != current.console_id
                    or old.manual != current.manual or old.fingerprint != current.fingerprint):
                self.invalidated[current.id] = None
            if current.manual and (changed or current.game_id != proposed):
                self.issue("manual_preserved", current.path)


def _account(ctx: JobContext) -> int:
    if ctx.account_id is None:
        raise ValidationError("Select an account to use the library.")
    ctx.token.check()
    return ctx.account_id


def _fingerprint(path: Path) -> Fingerprint:
    if not path.is_absolute():
        raise FileNotFoundError("The ROM path is unavailable on this system.")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("The ROM path is not a regular file.")
    return Fingerprint(info.st_size, info.st_mtime_ns)


def _paths(root: Path, token: Cancellation, counts: _Counts) -> Iterator[Path]:
    pending = [root]
    while pending:
        token.check()
        directory = pending.pop()
        try:
            with os.scandir(directory) as children:
                for entry in children:
                    token.check()
                    path = Path(entry.path)
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.casefold() not in SKIP_DIRS and not path.is_junction():
                                pending.append(path)
                        elif not excluded_file(path):
                            if entry.is_file():
                                yield path
                            elif entry.is_symlink() and not entry.is_dir():
                                counts.issue("unreadable", path, "The file link could not be read.")
                    except OSError:
                        counts.issue("unreadable", path, "The directory entry could not be read.")
        except OSError:
            category = "root_failed" if directory == root else "unreadable"
            counts.issue(category, directory, "The directory could not be scanned.")


class Library:
    def __init__(self, foundation: Foundation, hasher: RomHasher) -> None:
        self._foundation = foundation
        self._roms = foundation.roms
        self._catalog = foundation.catalog
        self._hasher = hasher

    def _match(self, console_id: int, digest: str | None) -> int | None:
        if not digest:
            return None
        matches = self._catalog.hash_matches(digest)
        same_console = tuple(game for game in matches if game.console_id == console_id)
        preferred = same_console or matches
        return preferred[0].id if len(preferred) == 1 else None

    def _read(self, path: Path, console_id: int, fingerprint: Fingerprint,
              token: Cancellation) -> str | None:
        result = self._hasher.hash(path, console_id, token)
        token.check()
        if fingerprint != _fingerprint(path):
            raise OSError("The ROM changed while it was being read.")
        return result.digest.lower() if result.digest else None

    def _index(self, account: int, ctx: JobContext, counts: _Counts, path: Path,
               console_id: int, old: RomCopy | None, *,
               mode: Literal["scan", "explicit", "verify", "automatic"]) -> None:
        verification = mode == "verify"
        automatic = mode == "automatic"
        try:
            fingerprint = _fingerprint(path)
            if (mode == "scan" and old is not None and old.fingerprint == fingerprint):
                counts.unchanged += 1
                return
            digest = self._read(path, console_id, fingerprint, ctx.token)
        except OSError as error:
            if isinstance(error, FileNotFoundError):
                counts.issue("missing", path, "The ROM file could not be found.")
            else:
                counts.issue("unreadable", path, "The ROM file could not be hashed.")
            if not automatic or old is None:
                return
            fingerprint, digest = None, old.digest

        ctx.token.check()
        with self._foundation.database.transaction(write=True):
            latest = self._roms.by_path(account, path)
            if old is not None and (latest is None or old.id != latest.id):
                return
            if automatic and (latest is None or not latest.manual or old is None
                              or latest.game_id != old.game_id):
                return
            if automatic and fingerprint is None and latest is not None:
                digest = latest.digest.lower() if latest.digest else None
            old = latest
            old_digest = old.digest.lower() if old is not None and old.digest else None
            digest_changed = old is not None and old_digest != digest
            if verification and old is not None and old.game_id is not None and not old.manual and not digest_changed:
                proposed = old.game_id
            else:
                proposed = self._match(console_id, digest)
            if fingerprint is not None:
                current = self._roms.save_scan(
                    account, path, console_id, digest, fingerprint,
                    (old.detected_at if old is not None else None) or datetime.now(UTC),
                    proposed, verification=True,
                )
            if automatic and old is not None:
                current = self._roms.set_match(account, old.id, proposed, manual=False)

        changed = digest_changed or (
            not verification and not automatic and old is not None
            and (fingerprint != old.fingerprint or console_id != old.console_id)
        )
        counts.saved(old, current, changed=changed, proposed=proposed)

    def scan(self, ctx: JobContext, *, folder_id: int | None = None,
             folder_ids: tuple[int, ...] = ()) -> ScanResult:
        account = _account(ctx)
        folders = self._roms.folders(account)
        requested = {folder_id} if folder_id is not None else set(folder_ids)
        selected = tuple(folder for folder in folders if not requested or folder.id in requested)
        if requested and len(selected) != len(requested):
            raise NotFoundError("The scan folder is no longer configured for this account.")
        counts = _Counts()
        for folder in selected:
            ctx.token.check()
            ctx.report(JobProgress("Scanning", counts.checked, detail=str(folder.path)))
            for path in _paths(folder.path, ctx.token, counts):
                counts.start(ctx, "Scanning", path)
                old = self._roms.by_path(account, path)
                if old is None:
                    console_id, ambiguous = detect(path, folder.console_id, ctx.token)
                    if console_id is None:
                        counts.issue("ambiguous" if ambiguous else "unrecognized", path)
                        continue
                else:
                    console_id = old.console_id
                self._index(account, ctx, counts, path, console_id, old, mode="scan")
        return counts.result()

    def scan_file(self, ctx: JobContext, path: Path, console_id: int) -> ScanResult:
        account = _account(ctx)
        if type(console_id) is not int or console_id <= 0:
            raise ValidationError("Select a console to scan a ROM file.")
        path = normalize_path(path)
        counts = _Counts()
        counts.start(ctx, "Scanning", path, 1)
        self._index(account, ctx, counts, path, console_id, self._roms.by_path(account, path),
                    mode="explicit")
        return counts.result()

    def verify(self, ctx: JobContext) -> ScanResult:
        account = _account(ctx)
        copies = self._roms.copies(account)
        counts = _Counts()
        for copy in copies:
            counts.start(ctx, "Verifying", copy.path, len(copies))
            self._index(account, ctx, counts, copy.path, copy.console_id, copy, mode="verify")
        return counts.result()

    def automatic_match(self, ctx: JobContext, rom_ids: tuple[int, ...]) -> ScanResult:
        account = _account(ctx)
        counts = _Counts()
        ids = tuple(dict.fromkeys(rom_ids))
        for rom_id in ids:
            ctx.token.check()
            try:
                copy = self._roms.copy(account, rom_id)
            except NotFoundError:
                continue
            if copy.manual:
                counts.start(ctx, "Matching", copy.path, len(ids))
                self._index(account, ctx, counts, copy.path, copy.console_id, copy, mode="automatic")
        return counts.result()

    def rematch_unmatched(self, account_id: int, token: Cancellation) -> int:
        token.check()
        matched = 0
        for copy in self._roms.copies(account_id):
            token.check()
            if copy.game_id is None and not copy.manual and copy.digest:
                game_id = self._match(copy.console_id, copy.digest)
                if game_id is not None:
                    token.check()
                    matched += self._roms.rematch_unmatched(account_id, copy.id, copy.digest, game_id)
        return matched

    def purge_stale(self, account_id: int, token: Cancellation) -> int:
        token.check()
        roots = sorted((folder.path for folder in self._roms.folders(account_id)),
                       key=lambda path: -len(path.parts))
        reachable: dict[Path, bool] = {}
        removed = 0
        for copy in self._roms.copies(account_id):
            token.check()
            if not copy.path.is_absolute():
                continue
            root = next((root for root in roots if copy.path.is_relative_to(root)), None)
            excluded = False
            if root is not None:
                if root not in reachable:
                    try:
                        with os.scandir(root) as entries:
                            next(entries, None)
                    except OSError:
                        reachable[root] = False
                    else:
                        reachable[root] = True
                if not reachable[root]:
                    continue
                parts = copy.path.relative_to(root).parts
                excluded = excluded_file(copy.path) or any(
                    part.casefold() in SKIP_DIRS for part in parts[:-1]
                )
            if not excluded:
                try:
                    copy.path.stat()
                except (FileNotFoundError, NotADirectoryError):
                    pass
                except OSError:
                    continue
                else:
                    continue
            token.check()
            removed += self._roms.forget_copy(account_id, copy.id)
        return removed
