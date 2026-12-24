from __future__ import annotations

from pathlib import Path
import sqlite3


class FakeLegacyVault:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail = False

    def get(self, service: str, username: str) -> str | None:
        self.calls.append((service, username))
        if self.fail:
            raise RuntimeError("unavailable legacy secret backend")
        return self.values.get((service, username))


def create_legacy_schema(connection: sqlite3.Connection, version: int) -> None:
    unique_username = " UNIQUE" if version >= 2 else ""
    statements = [
        f"""CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL{unique_username},
            api_key TEXT NOT NULL DEFAULT '',
            is_active BOOLEAN NOT NULL DEFAULT 0,
            last_synced_at DATETIME)""",
        """CREATE TABLE consoles (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            icon_path TEXT)""",
        """CREATE TABLE games (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            console_id INTEGER NOT NULL REFERENCES consoles(id),
            image_path TEXT,
            genre TEXT,
            game_type TEXT,
            has_achievements BOOLEAN NOT NULL DEFAULT 0,
            median_time_to_beat_hardcore_seconds INTEGER,
            times_used_in_hardcore_beat_median INTEGER,
            retroachievements_url TEXT,
            last_synced_at DATETIME)""",
        """CREATE TABLE game_hashes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id INTEGER NOT NULL REFERENCES games(id),
            hash TEXT NOT NULL)""",
        """CREATE TABLE achievements (
            id INTEGER PRIMARY KEY,
            game_id INTEGER NOT NULL REFERENCES games(id),
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            points INTEGER NOT NULL,
            badge_path TEXT)""",
        """CREATE TABLE user_achievements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            achievement_id INTEGER NOT NULL REFERENCES achievements(id),
            unlocked_at DATETIME,
            hardcore BOOLEAN NOT NULL DEFAULT 0)""",
        """CREATE TABLE notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            type TEXT NOT NULL,
            game_id INTEGER REFERENCES games(id),
            message TEXT NOT NULL,
            created_at DATETIME,
            read BOOLEAN NOT NULL DEFAULT 0)""",
        """CREATE TABLE profile_stats (
            account_id INTEGER PRIMARY KEY REFERENCES accounts(id),
            points INTEGER NOT NULL DEFAULT 0,
            hardcore_points INTEGER NOT NULL DEFAULT 0,
            games_beaten INTEGER NOT NULL DEFAULT 0,
            games_mastered INTEGER NOT NULL DEFAULT 0,
            completion_percentage REAL NOT NULL DEFAULT 0,
            last_synced_at DATETIME)""",
        """CREATE TABLE badges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            name TEXT NOT NULL,
            image_path TEXT,
            owned BOOLEAN NOT NULL DEFAULT 0,
            progress REAL)""",
        """CREATE TABLE user_lists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            game_id INTEGER NOT NULL REFERENCES games(id),
            list_type TEXT NOT NULL,
            added_at DATETIME)""",
    ]
    if version >= 21:
        statements.append("""CREATE TABLE rom_folders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            console_id INTEGER REFERENCES consoles(id),
            watch_enabled BOOLEAN NOT NULL DEFAULT 0,
            account_id INTEGER REFERENCES accounts(id))""")
    else:
        statements.append("""CREATE TABLE rom_folders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            console_id INTEGER REFERENCES consoles(id),
            watch_enabled BOOLEAN NOT NULL DEFAULT 0)""")
    rom_columns = [
        "id INTEGER PRIMARY KEY AUTOINCREMENT",
        "game_id INTEGER REFERENCES games(id)",
        "file_path TEXT NOT NULL",
        "hash TEXT NOT NULL",
        "console_id INTEGER NOT NULL REFERENCES consoles(id)",
        "detected_at DATETIME",
    ]
    if version >= 21:
        rom_columns.append("account_id INTEGER REFERENCES accounts(id)")
    if version >= 12:
        rom_columns.append("last_played_at DATETIME")
    if version >= 26:
        rom_columns.extend([
            "file_size INTEGER",
            "file_mtime_ns INTEGER",
            "manual_match BOOLEAN NOT NULL DEFAULT 0",
        ])
    statements.append(
        "CREATE TABLE installed_roms (" + ", ".join(rom_columns) + ")")
    if version >= 8:
        statements.append("ALTER TABLE profile_stats ADD COLUMN true_points INTEGER NOT NULL DEFAULT 0")
        statements.append("ALTER TABLE profile_stats ADD COLUMN user_pic_path TEXT")
    if version >= 14:
        statements.append("ALTER TABLE profile_stats ADD COLUMN stats_revision INTEGER NOT NULL DEFAULT 0")
    if version >= 7:
        statements.append("ALTER TABLE badges ADD COLUMN is_event BOOLEAN NOT NULL DEFAULT 0")
    if version >= 3:
        completion_columns = [
            "account_id INTEGER NOT NULL REFERENCES accounts(id)",
            "game_id INTEGER NOT NULL REFERENCES games(id)",
            "percent_complete REAL NOT NULL",
            "last_synced_at DATETIME",
        ]
        if version >= 11:
            completion_columns.append("highest_award_kind TEXT")
        if version >= 13:
            completion_columns.append("achievements_unlocked INTEGER")
            completion_columns.append("achievements_total INTEGER")
        completion_columns.append("PRIMARY KEY(account_id, game_id)")
        statements.append("CREATE TABLE game_completion (" + ", ".join(completion_columns) + ")")
    if version >= 4:
        emulator_columns = [
            "console_id INTEGER PRIMARY KEY REFERENCES consoles(id)",
            "executable_path TEXT NOT NULL",
            "arguments_template TEXT",
        ]
        if version >= 19:
            emulator_columns.append("core_path TEXT")
        if version >= 25:
            emulator_columns.append("flatpak_app_id TEXT")
            emulator_columns.append("flatpak_installation TEXT")
        statements.append("CREATE TABLE emulator_configs (" + ", ".join(emulator_columns) + ")")
    if version >= 15:
        statements.append("""CREATE TABLE user_list_definitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            name TEXT NOT NULL,
            slug TEXT,
            is_predefined BOOLEAN NOT NULL DEFAULT 0,
            created_at DATETIME)""")
        statements.append("ALTER TABLE user_lists ADD COLUMN list_id INTEGER REFERENCES user_list_definitions(id)")
    if version >= 18:
        statements.append("""CREATE TABLE user_preferences (
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            key TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY(account_id, key))""")
    if version >= 27:
        statements.append("""CREATE TABLE pending_credential_deletions (
            username TEXT PRIMARY KEY,
            created_at TEXT NOT NULL)""")
    if version >= 28:
        statements.append("""CREATE TABLE game_metadata_fetches (
            game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            metadata_kind TEXT NOT NULL CHECK(metadata_kind IN ('hashes','median_time')),
            outcome TEXT NOT NULL CHECK(outcome IN ('value','empty','failed')),
            checked_at TEXT NOT NULL,
            PRIMARY KEY(game_id, metadata_kind))""")
    connection.executescript(";\n".join(statements) + ";")
    connection.execute(f"PRAGMA user_version={version}")


def create_legacy_database(path: Path, version: int) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA foreign_keys=ON")
    create_legacy_schema(connection, version)
    return connection


def seed_version28(path: Path) -> sqlite3.Connection:
    connection = create_legacy_database(path, 28)
    connection.executescript(
        """
        INSERT INTO accounts(id, username, api_key, is_active, last_synced_at)
        VALUES (1, 'Nora', '', 1, '2026-02-01T10:00:00'),
               (2, 'Bob', 'BOB-FALLBACK-KEY', 0, NULL);
        INSERT INTO consoles VALUES (5, 'Game Boy Advance', '/old/icon.png');
        INSERT INTO games VALUES
          (700, 'Example Quest', 5, '/old/cover.png', 'Adventure', 'Retail', 1, 0, 12,
           'https://retroachievements.org/game/700', '2026-02-02T09:00:00'),
          (701, 'Hidden Test', 5, NULL, NULL, 'Homebrew', 0, NULL, NULL, NULL, NULL),
          (702, 'Blocked Game', 5, NULL, NULL, 'Retail', 1, 600, 3, NULL, NULL);
        INSERT INTO game_hashes(game_id, hash) VALUES (700, 'ABC123'), (700, 'abc123'), (700, 'DEF456'),
                                                       (701, 'SHOULD-SKIP');
        INSERT INTO achievements VALUES
          (900, 700, 'First', 'First achievement', 10, '/old/badge.png'),
          (901, 701, 'Ignored', 'Ignored achievement', 5, NULL);
        INSERT INTO user_achievements(account_id, achievement_id, unlocked_at, hardcore)
        VALUES (1, 900, '2026-02-03T11:30:00', 1);
        INSERT INTO rom_folders(path, console_id, watch_enabled, account_id)
        VALUES ('/games/gba', 5, 1, 1), ('/games/shared', NULL, 0, NULL);
        INSERT INTO installed_roms(id, game_id, file_path, hash, console_id, detected_at,
            account_id, last_played_at, file_size, file_mtime_ns, manual_match)
        VALUES
          (42, 700, '/games/gba/example.gba', 'ABC123', 5, '2026-02-04T12:00:00',
           1, '2026-02-05 13:00:00', 128, 999, 1),
          (43, 701, '/games/shared/no_set.gba', 'NO-SET', 5, NULL, 1, NULL, NULL, NULL, 0),
          (44, 700, '/games/shared/unowned.gba', 'ABC123', 5, NULL, NULL, NULL, NULL, NULL, 0);
        INSERT INTO emulator_configs(console_id, executable_path, arguments_template,
            core_path, flatpak_app_id, flatpak_installation)
        VALUES (5, '/opt/emulator', '{rom_path} --fast', '/opt/core.so', NULL, NULL);
        INSERT INTO user_list_definitions(id, account_id, name, slug, is_predefined, created_at)
        VALUES (10, 1, 'Blocked', 'blocked', 1, '2026-01-01T00:00:00'),
               (11, 1, 'Road Trip', NULL, 0, '2026-01-02T00:00:00');
        INSERT INTO user_lists(account_id, game_id, list_type, added_at, list_id)
        VALUES (1, 702, 'blocked', '2026-01-03T00:00:00', 10),
               (1, 700, 'custom', '2026-01-04T00:00:00', 11),
               (1, 700, 'ignored_type', '2026-01-04T00:00:00', NULL);
        INSERT INTO user_preferences(account_id, key, value)
        VALUES (1, 'window.width', '1111'), (1, 'custom.key', NULL);
        INSERT INTO notifications(account_id, type, game_id, message, created_at, read)
        VALUES (1, 'badge', 700, 'A badge arrived', '2026-02-06T08:00:00', 0);
        INSERT INTO profile_stats(account_id, points, hardcore_points, games_beaten, games_mastered,
            completion_percentage, last_synced_at, true_points, user_pic_path, stats_revision)
        VALUES (1, 500, 300, 2, 1, 42.5, '2026-02-07T07:00:00', 800, '/UserPic/Nora.png', 1);
        INSERT INTO badges(account_id, name, image_path, owned, progress, is_event)
        VALUES (1, 'Event Badge', '/old/event.png', 1, NULL, 1);
        INSERT INTO game_completion(account_id, game_id, percent_complete, last_synced_at,
            highest_award_kind, achievements_unlocked, achievements_total)
        VALUES (1, 700, 100, '2026-02-08T06:00:00', 'mastered', 1, 1);
        INSERT INTO pending_credential_deletions(username, created_at)
        VALUES ('Nora', '2026-01-01T00:00:00');
        INSERT INTO game_metadata_fetches(game_id, metadata_kind, outcome, checked_at)
        VALUES (700, 'hashes', 'empty', '2026-02-09T05:00:00'),
               (700, 'median_time', 'value', '2026-02-10T05:00:00');
        """
    )
    return connection
