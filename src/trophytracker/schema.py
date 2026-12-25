"""Native schema and ordered migrations. Historical sources use legacy import."""

SCHEMA_VERSION = 30

MIGRATIONS = {
    26: (
        "CREATE TABLE tracker_format (id INTEGER PRIMARY KEY CHECK(id=1))",
        "INSERT INTO tracker_format VALUES (1)",
        """CREATE TABLE account (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
            fallback TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 0
                CHECK(active IN (0,1)), last_sync TEXT, isolated_vault INTEGER NOT NULL DEFAULT 0)""",
        "CREATE TABLE isolated_username (username TEXT PRIMARY KEY NOT NULL)",
        "CREATE UNIQUE INDEX one_active ON account(active) WHERE active=1",
        "CREATE TABLE console (id INTEGER PRIMARY KEY, name TEXT NOT NULL, icon TEXT)",
        """CREATE TABLE game (
            id INTEGER PRIMARY KEY, console_id INTEGER NOT NULL REFERENCES console,
            title TEXT NOT NULL, icon TEXT, has_achievements INTEGER NOT NULL,
            genre TEXT, median_seconds INTEGER, median_samples INTEGER, catalog_sync TEXT,
            detail_sync TEXT, game_type TEXT NOT NULL)""",
        "CREATE INDEX game_console ON game(console_id)",
        """CREATE TABLE supported_hash (
            game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            digest TEXT COLLATE NOCASE NOT NULL, PRIMARY KEY(game_id,digest))""",
        "CREATE INDEX hash_lookup ON supported_hash(digest)",
        """CREATE TABLE achievement (
            id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            title TEXT NOT NULL, description TEXT NOT NULL, points INTEGER NOT NULL, badge TEXT)""",
        "CREATE INDEX achievement_game ON achievement(game_id)",
        """CREATE TABLE unlock (
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            achievement_id INTEGER NOT NULL REFERENCES achievement ON DELETE CASCADE,
            earned_at TEXT, hardcore INTEGER NOT NULL, softcore_at TEXT, hardcore_at TEXT,
            PRIMARY KEY(account_id,achievement_id))""",
        """CREATE TABLE completion (
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            percentage REAL NOT NULL, award TEXT, unlocked INTEGER, total INTEGER,
            synced_at TEXT, PRIMARY KEY(account_id,game_id))""",
        """CREATE TABLE profile (
            account_id INTEGER PRIMARY KEY REFERENCES account ON DELETE CASCADE,
            points INTEGER NOT NULL, hardcore_points INTEGER NOT NULL, true_points INTEGER NOT NULL,
            games_beaten INTEGER NOT NULL, games_mastered INTEGER NOT NULL, average REAL NOT NULL,
            synced_at TEXT, avatar TEXT, revision INTEGER NOT NULL)""",
        """CREATE TABLE award (
            id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            name TEXT NOT NULL, icon TEXT, kind TEXT, console_id INTEGER, awarded_at TEXT,
            event INTEGER NOT NULL, owned INTEGER NOT NULL, progress REAL)""",
        "CREATE INDEX award_owner ON award(account_id)",
        """CREATE TABLE event_discovery (
            game_id INTEGER PRIMARY KEY REFERENCES game ON DELETE CASCADE, announced INTEGER NOT NULL)""",
        "CREATE TABLE event_baseline (id INTEGER PRIMARY KEY CHECK(id=1))",
        """CREATE TABLE notification (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            kind TEXT NOT NULL, game_id INTEGER REFERENCES game ON DELETE SET NULL,
            message TEXT NOT NULL, created_at TEXT, read INTEGER NOT NULL)""",
        "CREATE INDEX notification_owner ON notification(account_id)",
        """CREATE UNIQUE INDEX event_notice ON notification(account_id,game_id)
            WHERE kind='event' AND game_id IS NOT NULL""",
        """CREATE TABLE folder (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER REFERENCES account ON DELETE CASCADE, path TEXT NOT NULL,
            path_key TEXT NOT NULL, console_id INTEGER REFERENCES console,
            UNIQUE(account_id,path_key))""",
        "CREATE UNIQUE INDEX unowned_folder ON folder(path_key) WHERE account_id IS NULL",
        """CREATE TABLE rom (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER REFERENCES account ON DELETE CASCADE,
            path TEXT NOT NULL, path_key TEXT NOT NULL, console_id INTEGER NOT NULL REFERENCES console,
            digest TEXT, game_id INTEGER REFERENCES game ON DELETE SET NULL, detected_at TEXT,
            last_launch TEXT, size INTEGER, mtime_ns INTEGER, manual INTEGER NOT NULL DEFAULT 0,
            UNIQUE(account_id,path_key))""",
        "CREATE UNIQUE INDEX unowned_rom ON rom(path_key) WHERE account_id IS NULL",
        "CREATE INDEX rom_owner_game ON rom(account_id,game_id)",
        """CREATE TRIGGER unlink_manual AFTER UPDATE OF game_id ON rom
            WHEN NEW.game_id IS NULL AND NEW.manual != 0
            BEGIN UPDATE rom SET manual=0 WHERE id=NEW.id; END""",
        """CREATE TABLE emulator (
            console_id INTEGER PRIMARY KEY REFERENCES console, executable TEXT NOT NULL,
            arguments TEXT, core TEXT, flatpak_id TEXT, installation TEXT)""",
        """CREATE TABLE game_list (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            name TEXT NOT NULL, name_key TEXT NOT NULL, blocked INTEGER NOT NULL,
            created_at TEXT, UNIQUE(account_id,name_key))""",
        "CREATE UNIQUE INDEX one_blocked ON game_list(account_id) WHERE blocked=1",
        """CREATE TABLE membership (
            list_id INTEGER NOT NULL REFERENCES game_list ON DELETE CASCADE,
            game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            added_at TEXT, PRIMARY KEY(list_id,game_id))""",
        """CREATE TABLE account_pref (
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            key TEXT NOT NULL, value TEXT, PRIMARY KEY(account_id,key))""",
        "CREATE TABLE global_pref (key TEXT PRIMARY KEY NOT NULL, value TEXT)",
    ),
    27: ("CREATE TABLE credential_deletion (username TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL, isolated_vault INTEGER NOT NULL DEFAULT 0)",),
    28: (
        """CREATE TABLE metadata_fetch (
            game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('hashes','median_time')),
            outcome TEXT NOT NULL CHECK(outcome IN ('value','empty','failed')),
            checked_at TEXT NOT NULL, PRIMARY KEY(game_id,kind))""",
    ),
    29: (
        """CREATE TABLE game_detail (
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            game_id INTEGER NOT NULL REFERENCES game ON DELETE CASCADE,
            checked_at TEXT NOT NULL, cover TEXT, forum_topic INTEGER,
            PRIMARY KEY(account_id, game_id))""",
        """CREATE TABLE game_detail_achievement (
            account_id INTEGER NOT NULL, game_id INTEGER NOT NULL,
            achievement_id INTEGER NOT NULL, title TEXT, description TEXT, points INTEGER, badge TEXT,
            hardcore INTEGER, softcore INTEGER, hardcore_at TEXT, softcore_at TEXT, display_order INTEGER,
            PRIMARY KEY(account_id, game_id, achievement_id),
            FOREIGN KEY(account_id, game_id) REFERENCES game_detail ON DELETE CASCADE)""",
    ),
    30: (
        """CREATE TABLE play_session (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES account ON DELETE CASCADE,
            game_id INTEGER REFERENCES game ON DELETE SET NULL,
            rom_id INTEGER REFERENCES rom ON DELETE SET NULL,
            title TEXT NOT NULL,
            console_id INTEGER NOT NULL REFERENCES console,
            emulator TEXT NOT NULL,
            started_at TEXT NOT NULL,
            duration_seconds INTEGER CHECK(duration_seconds IS NULL OR duration_seconds >= 0))""",
        """CREATE INDEX play_session_owner ON play_session(account_id, started_at DESC, id DESC)""",
    ),
}
