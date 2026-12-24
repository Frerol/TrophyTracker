"""Read-only import of historical TrophyTracker databases into the native store."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from ..database import read_time
from ..domain import (Achievement, Award, Completion, Console, EmulatorConfig, Fingerprint,
                      Game, GameType, MetadataFetch, MetadataKind, Notification, Outcome,
                      ProfileStats, RomCopy, Unlock)
from ..errors import ConflictError, NotFoundError, SchemaError, StorageError, ValidationError
from ..foundation import Foundation
from ..jobs import Cancellation
from .discovery import LEGACY_VAULT_SERVICE
from .models import ImportSummary, LegacyKeyReader, LegacySource
from .snapshot import snapshot_database

_log = logging.getLogger(__name__)

LEGACY_VERSION = 28
_BASE_TABLES = frozenset({
    "accounts", "consoles", "games", "game_hashes", "achievements", "user_achievements",
    "rom_folders", "installed_roms", "user_lists", "notifications", "profile_stats", "badges",
})
_LEGACY_LIST_NAMES = {
    "want_to_play": "Want to Play",
    "playing": "Playing",
    "completed": "Completed",
    "abandoned": "Abandoned",
    "blocked": "Blocked",
}
_FOLLOWING_LIST = "following"


def _required_tables(version: int) -> frozenset[str]:
    tables = set(_BASE_TABLES)
    if version >= 3:
        tables.add("game_completion")
    if version >= 4:
        tables.add("emulator_configs")
    if version >= 15:
        tables.add("user_list_definitions")
    if version >= 18:
        tables.add("user_preferences")
    if version >= 27:
        tables.add("pending_credential_deletions")
    if version >= 28:
        tables.add("game_metadata_fetches")
    return frozenset(tables)


def _bool(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no")
    return bool(value)


def _int(value: object, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError("The legacy database contains invalid numeric data.") from None


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    return _int(value)


def _float(value: object, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValidationError("The legacy database contains invalid numeric data.") from None


def _optional_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    return _float(value)


def _text(value: object, default: str = "") -> str:
    return default if value is None else str(value)


def _time(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        value = str(value)
    return read_time(value)


def _game_type(value: object, existing: Game | None, present: bool) -> GameType:
    if present and value is not None and str(value).strip():
        try:
            return GameType(str(value).strip())
        except ValueError:
            pass
    return existing.game_type if existing is not None else GameType.RETAIL


class _LegacyReader:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
        self._columns: dict[str, set[str]] = {}

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            if table not in self.tables:
                self._columns[table] = set()
            else:
                self._columns[table] = {
                    row[1] for row in self.connection.execute(
                        f'PRAGMA table_info("{table}")')
                }
        return self._columns[table]

    def rows(self, table: str) -> list[dict[str, object]]:
        if table not in self.tables:
            return []
        try:
            cursor = self.connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
        except sqlite3.OperationalError:
            cursor = self.connection.execute(f'SELECT * FROM "{table}"')
        return [dict(row) for row in cursor]


def _version(reader: _LegacyReader) -> int | None:
    version = reader.connection.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        if reader.tables:
            raise SchemaError("Unrecognized legacy database.")
        return None
    if version > LEGACY_VERSION:
        raise SchemaError("This legacy database version is not supported.")
    if version < 1 or not _required_tables(version) <= reader.tables:
        raise SchemaError("Unrecognized legacy database.")
    return version


@dataclass
class _Prepared:
    version: int
    accounts: list[dict[str, object]]
    needs_key: int
    consoles: list[Console]
    game_columns: set[str]
    game_rows: list[dict[str, object]]
    saved_game_ids: set[int]
    achievements_by_game: dict[int, list[Achievement]]
    saved_achievement_ids: set[int]
    hashes_by_game: dict[int, set[str]]
    metadata_rows: list[dict[str, object]]
    folder_rows: list[dict[str, object]]
    folder_columns: set[str]
    rom_rows: list[dict[str, object]]
    rom_columns: set[str]
    completion_rows: list[dict[str, object]]
    completion_columns: set[str]
    profile_rows: list[dict[str, object]]
    profile_columns: set[str]
    badge_rows: list[dict[str, object]]
    badge_columns: set[str]
    unlock_rows: list[dict[str, object]]
    unlock_columns: set[str]
    preference_rows: list[dict[str, object]]
    emulator_rows: list[dict[str, object]]
    emulator_columns: set[str]
    notification_rows: list[dict[str, object]]
    notification_columns: set[str]
    list_definitions: list[dict[str, object]]
    membership_rows: list[dict[str, object]]
    legacy_owner_source: int | None


def _read_source(
    reader: _LegacyReader, version: int, source_vault: LegacyKeyReader
) -> _Prepared:
    account_rows = sorted(reader.rows("accounts"), key=lambda row: _int(row.get("id")))
    account_columns = reader.columns("accounts")
    usernames = [_text(row.get("username")) for row in account_rows]
    if any(not username.strip() for username in usernames):
        raise ValidationError("The legacy database contains an invalid account.")
    if len(set(usernames)) != len(usernames):
        raise ValidationError("The legacy database contains ambiguous duplicate usernames.")
    source_account_ids = {_int(row.get("id")) for row in account_rows}

    accounts: list[dict[str, object]] = []
    needs_key = 0
    for row in account_rows:
        username = _text(row.get("username"))
        fallback = _text(row.get("api_key")) if "api_key" in account_columns else ""
        key = fallback
        if not key:
            try:
                vault_key = source_vault.get(LEGACY_VAULT_SERVICE, username)
            except Exception:
                _log.warning("Could not read a legacy credential from the credential vault")
                vault_key = None
            if vault_key:
                key = str(vault_key)
        if not key:
            needs_key += 1
        accounts.append({
            "id": _int(row.get("id")),
            "username": username,
            "key": key,
            "active": _bool(row.get("is_active")),
            "last_sync": _time(row.get("last_synced_at")),
        })
    active_source = next((item["id"] for item in accounts if item["active"]), None)
    if active_source is None and accounts:
        active_source = min(item["id"] for item in accounts)

    console_columns = reader.columns("consoles")
    consoles = [
        Console(
            _int(row.get("id")),
            _text(row.get("name"), f"Console {_int(row.get('id'))}"),
            _text(row.get("icon_path")) if "icon_path" in console_columns
            and row.get("icon_path") is not None else None,
        )
        for row in reader.rows("consoles")
    ]

    game_columns = reader.columns("games")
    game_rows = sorted(reader.rows("games"), key=lambda row: _int(row.get("id")))
    saved_game_ids = {
        _int(row.get("id")) for row in game_rows if _bool(row.get("has_achievements"))
    }

    achievement_columns = reader.columns("achievements")
    achievements_by_game: dict[int, list[Achievement]] = {}
    saved_achievement_ids: set[int] = set()
    for row in reader.rows("achievements"):
        game_id = _int(row.get("game_id"))
        if game_id not in saved_game_ids:
            continue
        achievement_id = _int(row.get("id"))
        saved_achievement_ids.add(achievement_id)
        achievements_by_game.setdefault(game_id, []).append(Achievement(
            achievement_id,
            game_id,
            _text(row.get("title")),
            _text(row.get("description")),
            _int(row.get("points")),
            _text(row.get("badge_path")) if "badge_path" in achievement_columns
            and row.get("badge_path") is not None else None,
        ))

    hashes_by_game: dict[int, set[str]] = {}
    for row in reader.rows("game_hashes"):
        game_id = _int(row.get("game_id"))
        if game_id not in saved_game_ids:
            continue
        digest = _text(row.get("hash")).strip().lower()
        if digest:
            hashes_by_game.setdefault(game_id, set()).add(digest)

    metadata_columns = reader.columns("game_metadata_fetches")
    metadata_rows = (
        reader.rows("game_metadata_fetches")
        if version >= 28 and {"game_id", "metadata_kind", "outcome", "checked_at"}
        <= metadata_columns
        else []
    )
    folder_columns = reader.columns("rom_folders")
    folder_rows = reader.rows("rom_folders")
    rom_columns = reader.columns("installed_roms")
    rom_rows = sorted(reader.rows("installed_roms"), key=lambda row: _int(row.get("id")))
    completion_columns = reader.columns("game_completion")
    completion_rows = reader.rows("game_completion") if version >= 3 else []
    profile_columns = reader.columns("profile_stats")
    profile_rows = reader.rows("profile_stats")
    badge_columns = reader.columns("badges")
    badge_rows = reader.rows("badges")
    unlock_columns = reader.columns("user_achievements")
    unlock_rows = reader.rows("user_achievements")
    preference_rows = reader.rows("user_preferences") if version >= 18 else []
    emulator_columns = reader.columns("emulator_configs")
    emulator_rows = reader.rows("emulator_configs") if version >= 4 else []
    notification_columns = reader.columns("notifications")
    notification_rows = reader.rows("notifications")

    list_definitions: list[dict[str, object]] = []
    membership_rows: list[dict[str, object]] = []
    if version >= 15:
        for row in reader.rows("user_list_definitions"):
            source_account = _int(row.get("account_id"))
            if source_account not in source_account_ids:
                raise ValidationError("The legacy database references an unknown account.")
            slug = row.get("slug")
            list_definitions.append({
                "key": _int(row.get("id")),
                "account_id": source_account,
                "name": _text(row.get("name")),
                "blocked": slug is not None and str(slug).strip().casefold() == "blocked",
                "created_at": _time(row.get("created_at")),
            })
        for row in reader.rows("user_lists"):
            list_id = row.get("list_id")
            if list_id is None:
                continue
            source_account = _int(row.get("account_id"))
            if source_account not in source_account_ids:
                raise ValidationError("The legacy database references an unknown account.")
            membership_rows.append({
                "account_id": source_account,
                "game_id": _int(row.get("game_id")),
                "def_key": _int(list_id),
                "added_at": _time(row.get("added_at")),
            })
    else:
        derived: set[tuple[int, str]] = set()
        for row in reader.rows("user_lists"):
            list_type = row.get("list_type")
            if list_type is None:
                continue
            list_type = str(list_type)
            if list_type.strip().casefold() == _FOLLOWING_LIST:
                continue
            source_account = _int(row.get("account_id"))
            if source_account not in source_account_ids:
                raise ValidationError("The legacy database references an unknown account.")
            derived.add((source_account, list_type))
        for source_account, list_type in sorted(derived):
            list_definitions.append({
                "key": (source_account, list_type),
                "account_id": source_account,
                "name": _LEGACY_LIST_NAMES.get(list_type, list_type),
                "blocked": list_type.strip().casefold() == "blocked",
                "created_at": None,
            })
        for row in reader.rows("user_lists"):
            list_type = row.get("list_type")
            if list_type is None:
                continue
            list_type = str(list_type)
            if list_type.strip().casefold() == _FOLLOWING_LIST:
                continue
            source_account = _int(row.get("account_id"))
            if source_account not in source_account_ids:
                raise ValidationError("The legacy database references an unknown account.")
            membership_rows.append({
                "account_id": source_account,
                "game_id": _int(row.get("game_id")),
                "def_key": (source_account, list_type),
                "added_at": _time(row.get("added_at")),
            })

    return _Prepared(
        version, accounts, needs_key, consoles, game_columns, game_rows, saved_game_ids,
        achievements_by_game, saved_achievement_ids, hashes_by_game, metadata_rows,
        folder_rows, folder_columns, rom_rows, rom_columns, completion_rows,
        completion_columns, profile_rows, profile_columns, badge_rows, badge_columns,
        unlock_rows, unlock_columns, preference_rows, emulator_rows, emulator_columns,
        notification_rows, notification_columns, list_definitions, membership_rows,
        active_source,
    )


def _owner_for(
    row: dict[str, object],
    version: int,
    columns: set[str],
    account_map: dict[int, int],
    legacy_owner_source: int | None,
) -> int | None:
    if version < 21:
        return account_map.get(legacy_owner_source) if legacy_owner_source is not None else None
    if "account_id" not in columns or row.get("account_id") is None:
        return None
    source_id = _int(row.get("account_id"))
    if source_id not in account_map:
        raise ValidationError("The legacy database references an unknown account.")
    return account_map[source_id]


def _account_id(row: dict[str, object], account_map: dict[int, int]) -> int:
    source_id = _int(row.get("account_id"))
    if source_id not in account_map:
        raise ValidationError("The legacy database references an unknown account.")
    return account_map[source_id]


def _merge(
    foundation: Foundation,
    prepared: _Prepared,
    token: Cancellation,
) -> tuple[dict[str, int], dict[int, tuple[int | None, int]]]:
    store = foundation.import_store
    catalog = foundation.catalog
    progress = foundation.progress
    lists = foundation.lists
    roms = foundation.roms
    account_map: dict[int, int] = {}
    rom_targets: dict[int, tuple[int | None, int]] = {}
    counts = {
        "accounts": len(prepared.accounts),
        "needs_key": prepared.needs_key,
        "games": 0,
        "installed_roms": 0,
        "folders": 0,
        "lists": 0,
        "memberships": 0,
        "completions": 0,
        "preferences": 0,
        "emulators": 0,
    }

    with store.merge():
        for item in prepared.accounts:
            source_id = int(item["id"])
            account_map[source_id] = store.account(
                str(item["username"]), str(item["key"]), bool(item["active"]),
                item["last_sync"],
            )
        token.check()

        catalog.save_consoles(prepared.consoles)

        saved_games: list[Game] = []
        for row in prepared.game_rows:
            game_id = _int(row.get("id"))
            if game_id not in prepared.saved_game_ids:
                continue
            existing = catalog.game(game_id)
            median_present = "median_time_to_beat_hardcore_seconds" in prepared.game_columns
            median = _optional_int(row.get("median_time_to_beat_hardcore_seconds")) \
                if median_present else None
            samples_present = "times_used_in_hardcore_beat_median" in prepared.game_columns
            if median_present and median is not None:
                samples = _optional_int(row.get("times_used_in_hardcore_beat_median")) \
                    if samples_present else (existing.median_samples if existing else None)
            else:
                samples = existing.median_samples if existing else None
            saved_games.append(Game(
                game_id,
                _int(row.get("console_id")),
                _text(row.get("title")),
                _text(row.get("image_path")) if "image_path" in prepared.game_columns
                and row.get("image_path") is not None else None,
                True,
                _text(row.get("genre")) if "genre" in prepared.game_columns
                and row.get("genre") is not None else None,
                median,
                samples,
                _time(row.get("last_synced_at"))
                if "last_synced_at" in prepared.game_columns else None,
                existing.detail_sync if existing else None,
                _game_type(row.get("game_type"), existing, "game_type" in prepared.game_columns),
            ))
        catalog.save_games(saved_games)
        counts["games"] = len(saved_games)
        token.check()

        available_game_ids = set(prepared.saved_game_ids)
        for row in prepared.game_rows:
            game_id = _int(row.get("id"))
            if game_id not in available_game_ids and catalog.game(game_id) is not None:
                available_game_ids.add(game_id)

        for game_id, definitions in prepared.achievements_by_game.items():
            if game_id in prepared.saved_game_ids:
                catalog.save_achievements(game_id, definitions)
        for game_id, digests in prepared.hashes_by_game.items():
            if game_id in prepared.saved_game_ids:
                store.hashes(game_id, sorted(digests))
        token.check()

        for row in prepared.metadata_rows:
            game_id = _int(row.get("game_id"))
            if game_id not in available_game_ids:
                continue
            try:
                kind = MetadataKind(str(row.get("metadata_kind")))
                outcome = Outcome(str(row.get("outcome")))
            except ValueError:
                raise ValidationError(
                    "The legacy database has an invalid metadata fetch marker.") from None
            checked_at = _time(row.get("checked_at"))
            if checked_at is None:
                continue
            store.metadata(MetadataFetch(game_id, kind, outcome, checked_at))

        for row in prepared.folder_rows:
            owner = _owner_for(
                row, prepared.version, prepared.folder_columns, account_map,
                prepared.legacy_owner_source)
            store.folder(owner, Path(_text(row.get("path"))),
                         _optional_int(row.get("console_id")))
            counts["folders"] += 1
        token.check()

        for row in prepared.emulator_rows:
            console_id = _int(row.get("console_id"))
            existing = foundation.emulators.get(console_id)
            arguments_present = "arguments_template" in prepared.emulator_columns
            arguments = (_text(row.get("arguments_template"))
                         if arguments_present and row.get("arguments_template") is not None
                         else (None if arguments_present else
                               (existing.arguments if existing else None)))
            if "core_path" in prepared.emulator_columns:
                raw_core = row.get("core_path")
                core = Path(str(raw_core)) if raw_core not in (None, "") else None
            else:
                core = existing.core if existing else None
            if "flatpak_app_id" in prepared.emulator_columns:
                raw_flatpak = row.get("flatpak_app_id")
                flatpak_id = str(raw_flatpak) if raw_flatpak not in (None, "") else None
                raw_installation = row.get("flatpak_installation") \
                    if "flatpak_installation" in prepared.emulator_columns else None
                installation = (str(raw_installation)
                                if flatpak_id and raw_installation not in (None, "") else None)
            else:
                flatpak_id = existing.flatpak_id if existing else None
                installation = existing.installation if existing else None
            foundation.emulators.save(EmulatorConfig(
                console_id,
                Path(_text(row.get("executable_path"))),
                arguments,
                core,
                flatpak_id,
                installation,
            ))
            counts["emulators"] += 1
        token.check()

        completion_groups: dict[int, list[Completion]] = {}
        for row in prepared.completion_rows:
            target_account = _account_id(row, account_map)
            game_id = _int(row.get("game_id"))
            if game_id not in available_game_ids:
                continue
            existing = progress.completion(target_account, game_id)
            percentage = _float(
                row.get("percent_complete"),
                existing.percentage if existing else 0.0,
            ) if "percent_complete" in prepared.completion_columns else (
                existing.percentage if existing else 0.0)
            award = (_text(row.get("highest_award_kind"))
                     if "highest_award_kind" in prepared.completion_columns
                     and row.get("highest_award_kind") is not None else None)
            unlocked = (_optional_int(row.get("achievements_unlocked"))
                        if "achievements_unlocked" in prepared.completion_columns else None)
            total = (_optional_int(row.get("achievements_total"))
                     if "achievements_total" in prepared.completion_columns else None)
            synced = _time(row.get("last_synced_at")) \
                if "last_synced_at" in prepared.completion_columns else None
            if synced is None and existing is not None:
                synced = existing.synced_at
            completion_groups.setdefault(target_account, []).append(
                Completion(game_id, percentage, award, unlocked, total, synced))
            counts["completions"] += 1
        for target_account, items in completion_groups.items():
            progress.save_completions(target_account, items)

        profile_fields = {
            "points": "points",
            "hardcore_points": "hardcore_points",
            "games_beaten": "games_beaten",
            "games_mastered": "games_mastered",
            "completion_percentage": "average",
            "last_synced_at": "synced_at",
            "true_points": "true_points",
            "user_pic_path": "avatar",
            "stats_revision": "revision",
        }
        for row in prepared.profile_rows:
            target_account = _account_id(row, account_map)
            existing = progress.profile(target_account)
            columns = prepared.profile_columns

            def value(column: str, field_name: str, default: object,
                      convert=lambda raw: raw) -> object:
                if column not in columns:
                    return getattr(existing, field_name) if existing is not None else default
                raw = row.get(column)
                if raw is None:
                    current = getattr(existing, field_name) if existing is not None else None
                    return current if current is not None else default
                return convert(raw)

            stats = ProfileStats(
                points=int(value("points", "points", 0, _int)),
                hardcore_points=int(value("hardcore_points", "hardcore_points", 0, _int)),
                true_points=int(value("true_points", "true_points", 0, _int)),
                games_beaten=int(value("games_beaten", "games_beaten", 0, _int)),
                games_mastered=int(value("games_mastered", "games_mastered", 0, _int)),
                average=float(value("completion_percentage", "average", 0.0, _float)),
                synced_at=value("last_synced_at", "synced_at", None, _time),
                avatar=value("user_pic_path", "avatar", None, _text),
                revision=int(value("stats_revision", "revision", 0, _int)),
            )
            present = frozenset(
                field_name for column, field_name in profile_fields.items() if column in columns)
            store.profile(target_account, stats, present=present)

        award_cache: dict[int, dict[str, Award]] = {}
        for row in prepared.badge_rows:
            target_account = _account_id(row, account_map)
            if target_account not in award_cache:
                award_cache[target_account] = {
                    award.name: award for award in progress.awards(target_account)
                }
            name = _text(row.get("name"))
            existing_award = award_cache[target_account].get(name)
            icon = (_text(row.get("image_path"))
                    if "image_path" in prepared.badge_columns
                    and row.get("image_path") is not None else None)
            if "is_event" in prepared.badge_columns:
                event = _bool(row.get("is_event"))
            else:
                event = existing_award.event if existing_award else False
            if "owned" in prepared.badge_columns:
                owned = _bool(row.get("owned"))
            else:
                owned = existing_award.owned if existing_award else False
            progress_value = _optional_float(row.get("progress")) \
                if "progress" in prepared.badge_columns else None
            store.award(target_account, Award(
                name, icon, None, None, None, event, owned, progress_value))

        unlock_groups: dict[int, list[Unlock]] = {}
        for row in prepared.unlock_rows:
            target_account = _account_id(row, account_map)
            achievement_id = _int(row.get("achievement_id"))
            if achievement_id not in prepared.saved_achievement_ids:
                continue
            earned = _time(row.get("unlocked_at"))
            hardcore = _bool(row.get("hardcore"))
            unlock_groups.setdefault(target_account, []).append(
                Unlock(achievement_id, earned, hardcore))
        for target_account, items in unlock_groups.items():
            progress.save_unlocks(target_account, items)
        token.check()

        for row in prepared.preference_rows:
            target_account = _account_id(row, account_map)
            raw_value = row.get("value")
            store.preference(
                target_account,
                _text(row.get("key")),
                None if raw_value is None else str(raw_value),
            )
            counts["preferences"] += 1

        for row in prepared.notification_rows:
            target_account = _account_id(row, account_map)
            game_id = _optional_int(row.get("game_id"))
            if game_id is not None and game_id not in available_game_ids:
                game_id = None
            store.notification(target_account, Notification(
                _text(row.get("type")),
                game_id,
                _text(row.get("message")),
                _time(row.get("created_at")),
                _bool(row.get("read")) if "read" in prepared.notification_columns else False,
            ))

        # List definitions and memberships.
        defs_by_account: dict[int, list[dict[str, object]]] = {}
        for definition in prepared.list_definitions:
            defs_by_account.setdefault(int(definition["account_id"]), []).append(definition)
        mapped_defs: dict[object, int] = {}
        for source_account, target_account in account_map.items():
            definitions = defs_by_account.get(source_account, [])
            if not definitions:
                continue
            target_defs = lists.definitions(target_account)
            blocked_target = next(item for item in target_defs if item.blocked)
            ordinary = {
                item.name.strip().casefold(): item for item in target_defs if not item.blocked
            }
            ordered = sorted(
                definitions,
                key=lambda item: (not bool(item["blocked"]), str(item["key"])),
            )
            for definition in ordered:
                key = definition["key"]
                if bool(definition["blocked"]):
                    desired = _text(definition["name"]).strip() or "Blocked"
                    if desired.casefold() != blocked_target.name.strip().casefold():
                        if desired.casefold() not in ordinary:
                            blocked_target = lists.rename(
                                target_account, blocked_target.id, desired)
                        else:
                            _log.warning(
                                "Could not restore a legacy Blocked list name "
                                "because another list uses it")
                    mapped_defs[key] = blocked_target.id
                    counts["lists"] += 1
                else:
                    name = _text(definition["name"]).strip()
                    if not name:
                        raise ValidationError(
                            "The legacy database contains an invalid list name.")
                    name_key = name.casefold()
                    existing = ordinary.get(name_key)
                    if existing is None:
                        if name_key == blocked_target.name.strip().casefold():
                            suffix = 2
                            while f"blocked ({suffix})" in ordinary:
                                suffix += 1
                            blocked_target = lists.rename(
                                target_account, blocked_target.id, f"Blocked ({suffix})")
                        try:
                            existing = lists.create(
                                target_account, name,
                                created_at=definition["created_at"])
                        except ConflictError:
                            raise ValidationError(
                                "The legacy database contains conflicting list names.") from None
                        ordinary[name_key] = existing
                    mapped_defs[key] = existing.id
                    counts["lists"] += 1
        for membership in prepared.membership_rows:
            source_account = int(membership["account_id"])
            target_account = account_map.get(source_account)
            target_list = mapped_defs.get(membership["def_key"])
            game_id = int(membership["game_id"])
            if target_account is None or target_list is None:
                continue
            if game_id not in prepared.saved_game_ids:
                continue
            lists.add(target_account, target_list, game_id,
                      added_at=membership["added_at"])
            counts["memberships"] += 1
        token.check()

        for row in prepared.rom_rows:
            source_rom_id = _int(row.get("id"))
            owner = _owner_for(
                row, prepared.version, prepared.rom_columns, account_map,
                prepared.legacy_owner_source)
            source_game = _optional_int(row.get("game_id"))
            game_id = source_game if source_game in available_game_ids else None
            size = _optional_int(row.get("file_size")) \
                if "file_size" in prepared.rom_columns else None
            mtime_ns = _optional_int(row.get("file_mtime_ns")) \
                if "file_mtime_ns" in prepared.rom_columns else None
            fingerprint = Fingerprint(size, mtime_ns) \
                if size is not None and mtime_ns is not None else None
            manual = _bool(row.get("manual_match")) \
                if "manual_match" in prepared.rom_columns else False
            present = {"console_id", "digest", "game_id", "detected_at"}
            if "last_played_at" in prepared.rom_columns:
                present.add("last_launch")
            if "file_size" in prepared.rom_columns:
                present.add("size")
            if "file_mtime_ns" in prepared.rom_columns:
                present.add("mtime_ns")
            if "manual_match" in prepared.rom_columns:
                present.add("manual")
            saved = store.rom(RomCopy(
                source_rom_id,
                owner,
                Path(_text(row.get("file_path"))),
                _int(row.get("console_id")),
                _text(row.get("hash")) if row.get("hash") is not None else None,
                game_id,
                _time(row.get("detected_at")),
                _time(row.get("last_played_at"))
                if "last_played_at" in prepared.rom_columns else None,
                fingerprint,
                manual,
            ), present=frozenset(present))
            rom_targets[source_rom_id] = (owner, saved.id)
            counts["installed_roms"] += 1
        token.check()

    return counts, rom_targets


def _publish_covers(
    foundation: Foundation,
    staged_covers: dict[int, Path],
    rom_targets: dict[int, tuple[int | None, int]],
) -> int:
    published = 0
    for source_rom_id, staged in staged_covers.items():
        target = rom_targets.get(source_rom_id)
        if target is None:
            continue
        target_account, target_rom_id = target
        if target_account is not None:
            try:
                copy = foundation.roms.copy(target_account, target_rom_id)
            except (NotFoundError, StorageError):
                _log.warning(
                    "Could not publish a legacy cover because the target ROM changed")
                continue
            if copy.id != target_rom_id:
                continue
        destination = foundation.paths.local_cover(target_rom_id)
        if destination.exists() or destination.is_symlink():
            continue
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(
                destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        except OSError:
            _log.warning("Could not publish a legacy cover for ROM %d", target_rom_id)
            continue
        created = True
        try:
            with os.fdopen(descriptor, "wb") as output, staged.open("rb") as source:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            created = False
            published += 1
        except OSError:
            _log.warning("Could not publish a legacy cover for ROM %d", target_rom_id)
        finally:
            if created:
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    pass
    return published


def import_legacy(
    foundation: Foundation,
    source_vault: LegacyKeyReader,
    source: LegacySource,
    token: Cancellation,
) -> ImportSummary:
    token.check()
    database_path = Path(source.database)
    local_covers = Path(source.local_covers)
    with snapshot_database(database_path, label="legacy database") as connection:
        reader = _LegacyReader(connection)
        version = _version(reader)
        if version is None:
            return ImportSummary()
        prepared = _read_source(reader, version, source_vault)
        token.check()

        staged_covers: dict[int, Path] = {}
        with tempfile.TemporaryDirectory(prefix="trophytracker-covers-") as cover_directory:
            for row in prepared.rom_rows:
                source_rom_id = _int(row.get("id"))
                cover = local_covers / f"{source_rom_id}.png"
                try:
                    if cover.is_file():
                        target = Path(cover_directory) / f"{source_rom_id}.png"
                        shutil.copyfile(cover, target)
                        staged_covers[source_rom_id] = target
                except OSError:
                    _log.warning(
                        "Could not prepare a legacy cover image for ROM %d", source_rom_id)
            token.check()
            counts, rom_targets = _merge(foundation, prepared, token)
            covers = _publish_covers(foundation, staged_covers, rom_targets)

        summary = ImportSummary(
            accounts=counts["accounts"],
            needs_key=counts["needs_key"],
            games=counts["games"],
            installed_roms=counts["installed_roms"],
            folders=counts["folders"],
            lists=counts["lists"],
            memberships=counts["memberships"],
            completions=counts["completions"],
            preferences=counts["preferences"],
            emulators=counts["emulators"],
            covers=covers,
        )
        _log.info(
            "Imported legacy data: %d accounts, %d requiring a key, %d games, %d ROMs",
            summary.accounts, summary.needs_key, summary.games, summary.installed_roms)
        return summary
