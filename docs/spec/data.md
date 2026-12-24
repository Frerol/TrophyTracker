# Functional Specification — DATA and LEGACY IMPORT

This document defines the observable persistence, account, preference, backup, upgrade, packaging and legacy-import behavior. Requirements are numbered and marked **MUST**, **SHOULD** or **MAY**. Acceptance examples use synthetic values.

## 1. Persistent Data Model and Scoping

**DATA-1 — MUST** Store all application data in a local SQLite database. No server-side storage is required. The database is shared by every saved account, while user-owned data is separated by account identity.

**DATA-2 — MUST** Store a record for each saved RetroAchievements account containing at least: a unique username, an API key baseline used only when the OS credential vault cannot hold the key, whether it is the displayed account, and the last successful synchronization time. Usernames are unique; saving an existing username replaces that account rather than creating a duplicate.

**DATA-3 — MUST** Allow zero or one displayed (active) account at a time. It is valid to have saved accounts and no displayed account. The selected displayed account survives restart.

**DATA-4 — MUST** Treat the following as shared, not account-scoped: console reference data, game catalog metadata, supported game hash sets, achievement definitions, emulator configuration per console, and catalog metadata-fetch markers. Removing an account MUST NOT remove any of these shared records.

**DATA-5 — MUST** Treat the following as account-scoped: profile statistics, badges and event awards, per-game completion and award state, achievement unlock state, installed ROM index, configured ROM folders, list definitions and memberships, notifications, and per-account preferences. Reads and writes for these entities MUST use only the displayed account's data.

**DATA-6 — MUST** Store each installed ROM entry with: matched game (nullable for an unmatched ROM), file path, computed hash, console identifier, detection time, last launch time (nullable), the file size and modification-time fingerprint used for that hash (nullable), and whether the game match was chosen manually. Multiple accounts MAY index the same file path independently; within one account, each normalized path occurs once.

**DATA-7 — MUST** Re-scanning an already-indexed path for the same account updates that entry in place rather than creating a duplicate. The update preserves last-launch time and manual-match state, while refreshing the hash, console, detection time and file fingerprint.

**DATA-8 — MUST** Automatic hash-based rematching MUST NOT overwrite a manually chosen game match. Changing a match to automatic clears the manual flag and resolves the game again from the current hash.

**DATA-9 — MUST** A missing file fingerprint is distinct from a valid fingerprint and forces re-hashing; a file whose size or modification time differs from the stored fingerprint is treated as changed and re-hashed.

**DATA-10 — MUST** A long-running scan or re-hash MUST keep the account ownership captured from the folder/ROM being processed, even if the displayed account changes or the user signs out during the operation. Results MUST NOT be written into the newly selected account.

**DATA-11 — MUST** Store configured ROM folders per account with path, optional console, and account owner. A folder path is unique per account; the same path MAY belong to several accounts. The legacy watch-enabled flag has no functional effect and MAY be stored for compatibility.

**DATA-12 — MUST** Preserve legacy rows with no account owner as unowned. Unowned rows MUST NOT appear under any account, MUST NOT be assigned to a newly selected account, and MUST NOT be deleted when a different account is removed.

**DATA-13 — MUST** Store game completion per account and game with: completion percentage, highest award classification (nullable), unlocked achievement count (nullable), total achievement count (nullable), and last synchronization time. Percentage is `100 × awarded / maximum`, or `0` when the maximum is zero or unknown. Counts and award classification are unknown when absent, not zero. Updating a completion with an absent award/count MUST retain the previously stored award/count.

**DATA-14 — MUST** Store profile statistics per account: points, hardcore points, true points, games beaten, games mastered, average completion percentage, last synchronization time, profile-image path fragment, and a statistics formula revision. When the stored revision differs from the application's current formula revision, the cached statistics MUST be treated as stale and refreshed even if recently synchronized.

**DATA-15 — MUST** Normalize supported game hashes to lowercase when stored. Hash matching MUST be case-insensitive so legacy uppercase hashes still match lowercase hashes produced by local hashing.

**DATA-16 — MUST** Track metadata fetch state independently for each game and each metadata kind (`hashes` or `median_time`). Outcomes are `value`, `empty` or `failed`, with the time of the latest attempt. A successful value or outcome marker MUST commit in the same transaction. A failed attempt is immediately eligible for retry and preserves any previously stored value. A successful empty response is skipped for 30 days and then rechecked; an empty median remains unknown (`NULL`), whereas a genuine zero duration remains zero; an empty hash response replaces the old hash set and still records the empty outcome.

**DATA-17 — MUST** Store durable credential-deletion intents keyed by username with a creation timestamp. These record vault entries that still need deletion after account removal.

**DATA-18 — MUST** Enforce referential integrity. Deleting a game cascades its metadata-fetch markers. Deleting an account MUST remove all of its account-scoped rows, including list memberships before list definitions. Shared rows, unowned rows and other accounts' data MUST remain untouched.

**DATA-19 — MUST** Store date/time values as ISO-8601-compatible text and accept both space-separated and `T`-separated forms when reading legacy values. Values without an offset are preserved as stored; the application MUST NOT silently reinterpret their timezone.

### Acceptance examples
- **Given** accounts Alice and Bob both index `/roms/example.gba`, **when** Alice's account is active, **then** only Alice's ROM list contains that path, and removing Alice leaves Bob's index and folder intact.
- **Given** a ROM manually matched to game 90, **when** a hash refresh finds game 91, **then** the match remains game 90; **when** the user selects automatic match, **then** it resolves to game 91 if its hash matches.
- **Given** a game with no known median time, **when** the metadata fetch returns empty, **then** the value stays unknown and is not retried for 30 days; **given** a returned duration of 0, **then** 0 is retained as a real value.
- **Given** a scan starts for Bob's folder and Alice becomes displayed during hashing, **when** the scan finishes, **then** the indexed ROM belongs to Bob.

## 2. Data, Cache, Log and File Locations

**DATA-20 — MUST** Resolve the data root as follows:
- A source run uses the repository root (the directory containing `src/`).
- A packaged/frozen run uses the first non-empty environment variable of `LOCALAPPDATA` then `XDG_DATA_HOME`, followed by the directory name `Retrocheevos`.
- If neither variable is available in a packaged run, use `~/.retrocheevos`.

The directory name `Retrocheevos` is intentionally retained for compatibility even though the application is named TrophyTracker.

**DATA-21 — MUST** Place files under the data root exactly as follows:

| Item | Location |
|---|---|
| Database | `<data root>/database/retrocheevos.db` |
| Automatic/manual local backups | `<data root>/database/backups/` (sibling of the database, named `backups`) |
| Portable exports (default destination) | `<data root>/database/exports/` |
| Main log | `<data root>/logs/retrocheevos.log` |
| Native crash dump log | `<data root>/logs/crash.log` |
| Caches | `<data root>/cache/<cache name>/` |

For a source run, these resolve to `database/retrocheevos.db`, `database/backups/`, `database/exports/`, `logs/`, and `cache/` under the repository root.

**DATA-22 — MUST** Never write application data, logs or caches next to a packaged executable or inside the temporary bundle extraction directory. Packaged data is per OS user. Directories are created on demand when first written.

**DATA-23 — MUST** Use these cache subdirectories as applicable: `images`, `badge_images`, `activity_icons`, `user_pics`, `rom_covers`, `thumbnail_catalog`, `thumbnail_covers`, `local_covers`, and `trophytracker-disc-hash`. Except for `local_covers`, cache contents are re-downloadable or reconstructible and may be discarded. `local_covers` contains images explicitly chosen by the user for unmatched ROMs, keyed by the installed-ROM entry identifier as `<id>.png`; these MUST be retained as user data and deleted with the owning account/ROM. User profile pictures are keyed by username as `<username>.png`.

**DATA-24 — MUST** Write logs to both the console and a rotating UTF-8 file. The line format is: timestamp, severity, source category, message, separated by ` | `. Rotate when the log reaches 5 MiB and retain three rotated files. Default level is informational.

**DATA-25 — MUST** Log application startup, database migration activity, backup creation, account additions/removals and deferred credential work at an appropriate informational or warning level. Uncaught Python exceptions MUST be logged as critical with their traceback.

**DATA-26 — MUST** Keep `logs/crash.log` append-only and open for the process lifetime, recording native fatal faults. A healthy startup MUST NOT write a non-empty native crash log.

**DATA-27 — MUST** Never write API keys, passwords, vault secrets or exception text containing them to logs or error messages. When a transport/network exception includes an API key of at least eight characters, every literal occurrence MUST be replaced with `***` before logging or displaying. Vault deletion errors MUST be logged generically without backend exception text.

**DATA-28 — SHOULD** Log the loaded application icon source, dimensions, number of prepared icon sizes and packaged/source state, plus the Windows taskbar application identity, to aid icon troubleshooting.

### Acceptance examples
- **Given** a packaged Windows run with `LOCALAPPDATA=C:\Users\Sam\AppData\Local`, **when** it starts, **then** the database is at `C:\Users\Sam\AppData\Local\Retrocheevos\database\retrocheevos.db`, logs under `...\Retrocheevos\logs\`, and caches under `...\Retrocheevos\cache\`.
- **Given** a packaged Linux run with `XDG_DATA_HOME` unset and `LOCALAPPDATA` unset, **when** it starts, **then** the data root is `/home/sam/.retrocheevos`.
- **Given** the log reaches 5 MiB, **when** another record is written, **then** the current file rotates and at most three older rotated files are kept.
- **Given** a network error message contains the saved key `ABCD1234EFGH`, **when** it is logged, **then** the message shows `***` instead of the key.

## 3. Accounts, Activation and Removal

**DATA-29 — MUST** Saving account credentials trims leading/trailing whitespace from username and API key and rejects the save if either is empty, showing a warning that both are required. The API key field is masked during entry. Saving does not validate credentials against the network.

**DATA-30 — MUST** Saving a new account MUST NOT change the displayed account, including when no account was previously displayed. The first saved account remains unselected until the user explicitly chooses to display it.

**DATA-31 — MUST** Replacing credentials for the currently displayed username keeps that account displayed and replaces its stored key. Replacing credentials for a saved but non-displayed account keeps it non-displayed. The existing account record identity and all its account-scoped data are retained.

**DATA-32 — MUST** Activating an account deactivates every other account in one transaction. Activating a nonexistent account MUST fail with an error, keep the current displayed account, and leave other accounts unchanged.

**DATA-33 — MUST** Signing out clears the displayed-account selection without deleting any saved account or account-scoped data. Saved accounts remain available for later explicit display.

**DATA-34 — MUST** Account creation/replacement and activation MUST commit together before any OS-vault change. If the database transaction fails, the account table, active selection and vault MUST remain as before the attempted operation. No vault write or deletion may occur for an operation that did not commit.

**DATA-35 — MUST** Removing an account requires confirmation. Before confirmation, count the account's stored data across: game completions, installed ROMs, ROM folders, list entries, list definitions, badges, unlocked achievements and notifications. Show only non-empty categories with their counts. If all are empty, state that the account has no stored data. The confirmation MUST state that the operation cannot be undone and that ROM files on disk are not touched.

**DATA-36 — MUST** Confirmed removal deletes the account and every account-scoped row. It MUST NOT delete shared catalog data, emulator configuration, unowned rows or another account's data, even when paths are shared. It MUST NOT delete any ROM file on disk.

**DATA-37 — MUST** After an account removal commits, delete user-chosen cover images belonging to that account's installed ROMs. Failure to delete an individual image MUST be logged and MUST NOT restore or fail the account removal. Other cached artwork may remain.

**DATA-38 — MUST** Record the username in the durable credential-deletion intents in the same transaction that removes the account. Deleting the OS-vault entry is attempted after commit; if the vault is unavailable, locked or errors, the intent remains and is retried on later account operations and at application startup.

**DATA-39 — MUST** Vault cleanup skips any username that currently has a saved account and cancels the old intent when that username is re-added. Cleanup treats an already-absent vault entry as successful. A re-added username's replacement credential MUST never be deleted by the old intent.

**DATA-40 — MUST** Log account changes without exposing API keys. If the removed account was active, the application ends with no displayed account.

### Acceptance examples
- **Given** no displayed account, **when** Alice's credentials are saved, **then** Alice is saved and the application still shows no displayed account; **when** the user explicitly displays Alice, **then** Alice becomes the only active account.
- **Given** Alice is displayed with two saved lists and one installed ROM, **when** the user confirms removal, **then** the confirmation lists those counts, Alice's rows and local cover are removed, and shared catalog and Bob's data remain; **if** Alice's vault deletion fails, **then** a deletion intent remains.
- **Given** Alice was removed while the vault was unavailable, **when** Alice is saved again before cleanup, **then** her old deletion intent is cancelled and the new key survives cleanup.
- **Given** the database commit fails while saving a new account, **when** the failure occurs, **then** neither the account row nor any vault entry is created.

## 4. Credentials: OS Vault and Database Fallback

**DATA-41 — MUST** Store API keys in the operating-system credential vault when available. The credential service identifier is exactly `Retrocheevos`, and the account name for each entry is the RetroAchievements username. On Windows this is Windows Credential Manager; on Linux this is the Secret Service backend. Packaged builds MUST include the platform vault backend code and required supporting modules so the vault is usable when present.

**DATA-42 — MUST** Keep the account's database field as a fallback. An empty string means no fallback key is present. A non-empty fallback key takes precedence over the vault when loading an account; otherwise the vault entry for that username is used; if neither exists, the loaded key is empty.

**DATA-43 — MUST** At startup, move every non-empty fallback key into the vault. Clear a row's fallback only after the vault confirms the write. A partial failure leaves failed rows unchanged and retries later. The operation is idempotent and MUST return/report the number moved.

**DATA-44 — MUST** After at least one fallback key is moved, compact/rewrite the database so freed pages no longer contain the plaintext key bytes. A compaction failure is logged but does not undo the successful move; keys already in the vault remain safe.

**DATA-45 — MUST** If the vault is unavailable, has no usable backend, or refuses a write, the application still runs and retains the non-empty database fallback. Refusing startup over vault unavailability is forbidden. Log availability/write failures without the key value.

**DATA-46 — MUST** A new key submitted while the vault write fails becomes the stored fallback and therefore takes precedence over an older vault value. On a later successful reconciliation, the new key overwrites the old vault value and the fallback is cleared.

**DATA-47 — MUST** If storing the new key in the vault succeeds but clearing the database fallback fails or does not commit, the fallback remains and continues to win on load; a later reconciliation must retry the clear safely.

**DATA-48 — MUST** Credential read failure returns no key rather than crashing. Vault deletion reports success only when deletion is confirmed or the entry is already absent. Unavailability or deletion failure keeps the intent retryable.

**DATA-49 — MUST** API keys MUST be absent from portable exports, and local backups that may contain a fallback key MUST not be presented as safe to share. Secrets must not appear in logs, crash reports, UI errors, or exported files.

### Acceptance examples
- **Given** a working vault, **when** Sam saves key `KEY-ONE`, **then** the vault holds it under service `Retrocheevos` for username `Sam` and the database fallback is empty; loading Sam returns `KEY-ONE`.
- **Given** the vault refuses writes, **when** Sam saves `KEY-TWO`, **then** `KEY-TWO` is stored in the database fallback and loading Sam returns `KEY-TWO`; later successful startup reconciliation moves it into the vault and empties the fallback.
- **Given** a vault entry exists but the database field contains `KEY-THREE`, **when** Sam is loaded, **then** `KEY-THREE` wins; startup reconciliation updates the vault to `KEY-THREE`.
- **Given** the vault backend raises an exception containing secret text on delete, **when** removal cleanup fails, **then** only a generic warning is logged and the deletion intent remains.

## 5. Lists, Blocked Games and Catalog Exclusions

**DATA-50 — MUST** Every account has exactly one predefined blocked list, created on demand if missing (self-healing on read). `Blocked` is the only built-in list shipped. Its name may be changed, but it cannot be deleted; the underlying blocked identity remains fixed.

**DATA-51 — MUST** Users may create custom lists per account. List names are trimmed, must be non-empty, and must be unique within the account ignoring letter case. Duplicate or blank names are rejected with a user-facing validation error. List display order is predefined lists first, then custom lists alphabetically ignoring case.

**DATA-52 — MUST** Renaming a list uses the same trimming and case-insensitive uniqueness rules. Deleting a custom list is confirmed, removes its memberships, and MUST NOT delete any ROM file. Deleting a predefined list is rejected.

**DATA-53 — MUST** Adding a game to a list is idempotent: repeating the addition leaves one membership. Removing a membership deletes only that membership; it never deletes the game, ROM index entry, or file. A game may belong to multiple custom lists simultaneously.

**DATA-54 — MUST** A blocked game is hidden from the catalog search/suggestions, Continue Playing, the matched Library view, and every other list view. It remains visible only in the Blocked list so it can be unblocked. Unblocking removes that membership and restores normal visibility everywhere, subject to other rules.

**DATA-55 — MUST** A game without an achievement set is never shown in list views, catalog search, or the matched Library view. List membership rows for games without achievement sets are purged during upgrade.

**DATA-56 — MUST** The Library view is derived from installed ROM records, not from stored list memberships: a matched game appears when the current account has at least one installed ROM matched to it and it has achievements and is not blocked. Unmatched ROMs are handled separately from that matched-game list. Removing an installed ROM record does not add or remove list memberships.

**DATA-57 — MUST** Catalog synchronization requests and stores only games with achievement sets. The browsable catalog MUST exclude:
- games without an achievement set;
- games on RetroAchievements event console `101` and standalone console `102`;
- games whose title contains the substring `[Subset`.

Event games on console `101` are exposed only through the dedicated events listing, not through catalog search. The catalog total used in result counters uses the same browsable rules.

**DATA-58 — MUST** Catalog search uses only cached data and never triggers network calls. Results are ordered by title. Text search matches titles; console and game-type filters may be combined.

**DATA-59 — MUST** Explorer results additionally exclude, unconditionally:
- games in the account's Blocked list;
- games already finished for the account, where highest award classification is one of `beaten-hardcore`, `beaten-softcore`, `completed` or `mastered`, or completion percentage is at least 100.

When a maximum median-time filter is active, games with unknown median time are excluded rather than assumed to satisfy the limit. Installed-only and list-membership filters further narrow the result. Blocking is reversible only from the Blocked list.

**DATA-60 — MUST** Library status filters behave as follows: In progress means matched and not mastered, with either 0 < unlocked < total or, when counts are unavailable, 0 < percentage < 100; a game with no completion record is excluded from In progress, never treated as 0%. Mastered means classification `mastered`. Unmatched means an installed ROM without a matched catalog game.

### Acceptance examples
- **Given** account Ana has game 400 in Blocked, **when** she searches the catalog or opens any list except Blocked, **then** game 400 is absent; **when** she removes it from Blocked, **then** it can appear again.
- **Given** a custom list named `Backlog`, **when** Ana tries to create `backlog`, **then** the creation is rejected; **when** she creates `Cozy`, `Backlog` and `Cozy` can both contain game 400.
- **Given** catalog entries include console 101 event E, console 102 standalone S, and title `Racing [Subset - Bonus]`, **when** browsing the catalog, **then** none of those three appear; the event may appear in the events listing.
- **Given** game 500 has award `mastered` and game 501 has 100% completion with no award, **when** exploring, **then** both are excluded regardless of list membership; **given** game 502 has unknown median time and a 30-minute maximum filter, **then** it is excluded.
- **Given** installed ROM R is unmatched, **when** viewing Library, **then** R appears in the Unmatched filter but not as a matched catalog game.

## 6. Preferences

**DATA-61 — MUST** Store preferences as account-scoped key/value text pairs. Changing the displayed account changes which preference set is read. Deleting an account deletes its preferences; signing out preserves them. With no displayed account, reads return the caller's default and writes are ignored rather than attributed to a future account.

**DATA-62 — MUST** Recognize at least these preference keys: `window.maximized`, `window.fullscreen`, `window.width`, `window.height`, `library.cover_size`, `continue_playing.cover_size`, `update.dismissed_version`. Unknown keys MUST be preserved.

**DATA-63 — MUST** Boolean preferences store `1` for true and `0` for false; reading treats only the exact stored text `1` as true and any other stored value as false. Integer preferences parse decimal integers; a malformed value logs a warning and returns the supplied default. String preferences return the stored text or the supplied default.

**DATA-64 — MUST** On startup, restore window state for the displayed account: fullscreen takes precedence over maximized; otherwise use saved normal width/height with defaults 1200 × 800. Save window state whenever it changes and on close so signing out afterward does not discard changes already made while signed in. Save the normal (non-maximized/fullscreen) geometry, not the current maximized screen size.

**DATA-65 — MUST** Dismissing an update notice stores the dismissed version string rather than a generic flag, so a later version can notify again. With no displayed account, the in-session dismissal is not persisted.

**DATA-66 — MUST** Changing window or cover-size preferences for one account MUST NOT alter another account's preferences.

### Acceptance examples
- **Given** Ana has `window.width=900` and Bob has none, **when** Bob is displayed, **then** the default 1200 width applies; **when** Ana is displayed again, **then** 900 is restored.
- **Given** stored preference value `abc` for `window.width`, **when** read as an integer, **then** a warning is logged and the caller's default is used.
- **Given** stored boolean text `yes`, **when** read, **then** it is false; stored `1` is true.
- **Given** no displayed account, **when** the user resizes the window and signs in later, **then** the resize was not stored under the new account.

## 7. Backups, Restore and Portable Export

**DATA-67 — MUST** Create backups as consistent SQLite snapshots using SQLite's online backup capability, not by copying a live database file. A backup from an open connection is allowed only when that connection has no pending write transaction; otherwise the operation MUST fail immediately with an error rather than hang or capture uncommitted state. The source database file must exist when a path is supplied.

**DATA-68 — MUST** Automatic backups are placed in the `backups/` directory beside the database. Each automatic filename is `retrocheevos-<UTC timestamp YYYYMMDDTHHMMSSZ>-<unique 32-hex identifier>.db`. Even two backups made in the same second MUST receive distinct names.

**DATA-69 — MUST** An explicit destination MUST NOT already exist and MUST NOT be the same file as the source. The destination is created exclusively; if any step fails, any partially created destination is removed. Existing destination attempts fail rather than overwrite.

**DATA-70 — MUST** Verify every backup by running SQLite integrity and foreign-key checks; a backup is valid only when integrity reports `ok` and there are no foreign-key violations. A failed verification removes the partial destination and reports failure.

**DATA-71 — MUST** Local backups are full-fidelity and may include non-empty database fallback API keys. They MUST remain local and SHOULD be kept private. They are not the portable export format.

**DATA-72 — MUST** Before upgrading an existing non-empty/versioned on-disk database, automatically create a verified backup. Only after the backup succeeds may migrations run. If backup creation or verification fails, no migration runs and the schema remains unchanged; the user is told to resolve storage/access problems and restart.

**DATA-73 — MUST** After a successful pre-upgrade backup, prune the backup directory to retain the five newest `*.db` backup files, ordered by modification time descending. Failure to delete an old file is logged and does not stop the upgrade.

**DATA-74 — MUST** Restore requires the application to be closed, or equivalent exclusive offline operation. Keep the current database available as a separate local backup if desired before replacing it.

**DATA-75 — MUST** Restore accepts a source backup and a target database path. It MUST verify the source backup first, reject identical source/target paths, reject a missing source file, and copy using SQLite's backup capability so a WAL-mode target is replaced consistently. It MUST NOT unlink the target or its WAL file before copying succeeds. It MUST verify the restored target after copying and fail if verification fails.

**DATA-76 — MUST** Restore replaces database contents including accounts, lists, manual matches, preferences, catalog and cached progress. It does not carry OS-vault credentials; if the vault on the target machine has no key, the user must enter the API key again. On next startup, a restored older schema is upgraded through the normal crash-safe upgrade path.

**DATA-77 — MUST** Portable export creates a sanitized database snapshot. It MUST blank every account API-key fallback value, delete all pending credential-deletion intents, securely erase freed credential bytes (secure-delete plus database compaction/rewrite), and truncate/checkpoint WAL state. The sanitized snapshot is staged in a private temporary directory; if scrubbing or verification fails, no unsanitized file may appear at the requested destination.

**DATA-78 — MUST** Portable export writes the sanitized snapshot to an explicit destination that must not already exist, or, with no destination, to `exports/` beside the database using a unique filename. Portable exports are not part of automatic backup retention and are never pruned with automatic backups.

**DATA-79 — MUST** A portable export contains no API keys, no freed credential bytes and no pending vault deletion records. It does not contain OS-vault credentials, which are machine-local. On another machine the user must sign in again. Portable export is database-only; downloaded caches and user-picked local cover images are not included.

**DATA-80 — MUST** Export does not modify the source database: source fallback keys and pending deletion intents remain unchanged.

### Acceptance examples
- **Given** an open connection has an uncommitted account change, **when** backup is requested, **then** it fails immediately and no destination file remains.
- **Given** a target path already exists, **when** a backup or export is written there, **then** it fails without overwriting the existing file.
- **Given** a database with account `Mia` and fallback key `SECRET-1234`, **when** a portable export is made, **then** the exported file contains an empty fallback string, no `SECRET-1234` bytes and zero pending deletion rows while the source retains both.
- **Given** a valid backup from schema version 26, **when** restored over a running-schema database, **then** integrity and foreign-key checks pass, the old contents replace the target without deleting WAL first, and the next startup upgrades the restored file.
- **Given** six successful pre-upgrade backups, **when** a seventh upgrade backup completes, **then** only the five newest remain.

## 8. Crash-Safe Schema Upgrades

**DATA-81 — MUST** Track the database schema version in SQLite's `user_version` header field. The highest schema version supported by this release is 28. A fresh database is created at the current version with all required tables and constraints.

**DATA-82 — MUST** If the database's stored schema version is newer than the application supports, reject it and refuse to start rather than downgrade or modify it. The failed initialization must close its database connection and leave the file unchanged. An unrecognized non-empty database with no recognized version is likewise rejected.

**DATA-83 — MUST** Apply pending migrations from the stored version to the supported version in ascending order. Each migration, together with its version-number update, runs in one explicit transaction. If any statement in a migration fails, roll back that migration's schema, data and version changes completely; the previous version remains usable and the migration may be retried on the next start.

**DATA-84 — MUST** Migrations MUST preserve all existing account, list, manual-match, preference, library and history data not explicitly superseded by a documented rule. Migration rules that change data MUST be deterministic and idempotent.

**DATA-85 — MUST** Upgrading a pre-account-scoped library assigns existing ROM folders and installed ROMs to the active account, falling back to the lowest account identifier; with no accounts, rows remain unowned. Later migrations must not reassign unowned rows.

**DATA-86 — MUST** Upgrading from pre-list-definition schemas creates account list definitions from existing legacy list types as described in the legacy section, then retains only `Blocked` as a predefined list; memberships of the removed stock lists are deleted, and existing custom list memberships remain attached to their lists. The obsolete uniqueness restriction that prevented one game from belonging to multiple custom lists MUST be removed.

**DATA-87 — MUST** Upgrade MUST normalize all existing supported game hashes to lowercase. Upgrade MUST remove games without achievement sets and their list/completion rows while unlinking—not deleting—installed ROMs that referenced them. Upgrade MUST remove obsolete following-list rows. Upgrade MUST tolerate NULL file fingerprints so affected ROMs are re-hashed once.

**DATA-88 — MUST** Upgrade MUST NOT invent success timestamps for historical metadata fetch markers. A missing marker means never checked; an existing stored value remains complete without requiring a new fetch. NULL median time and real zero remain distinct.

**DATA-89 — MUST** Enforce SQLite foreign keys and use WAL journal mode for application connections. A failed database initialization rolls back and closes its connection before the error is propagated; no partial schema may be used by the running application.

**DATA-90 — MUST** Restarting after a failed migration retries the pending work. Removing the cause (for example, disk space or file permissions) must allow the same database to upgrade without manual repair.

**DATA-91 — SHOULD** Log the version being applied and a successful pre-migration backup path. Log failure at error/warning level without exposing credentials.

### Acceptance examples
- **Given** a version-26 database with accounts and manual matches, **when** the new release starts, **then** a verified backup is created first, migrations run atomically to version 28, and accounts, lists, manual matches, preferences and installed ROMs survive.
- **Given** migration 27 fails after creating a table, **when** the error is raised, **then** the table and version 27 change are rolled back, version 26 remains, and a later retry succeeds.
- **Given** the backup step fails because the backup directory is read-only, **when** startup attempts an upgrade, **then** no migration runs and the database stays at its old version.
- **Given** a database marked version 99, **when** opened, **then** startup is rejected, the connection is closed, and the file is not altered.

## 9. Packaging Outputs and Startup Smoke Check

**DATA-92 — MUST** A packaged Linux build produce a one-directory bundle at `dist/TrophyTracker/TrophyTracker` and an AppImage at `dist/TrophyTracker-<version>-x86_64.AppImage`. The AppImage build uses a supplied AppImage tool and runtime, embeds an `AppRun` launcher, desktop entry and application icon, and replaces an existing final AppImage atomically so a running/mounted older image is not corrupted. Build on the oldest Linux/glibc version intended for support; Python and Qt are bundled; glibc is not bundled.

**DATA-93 — MUST** A packaged Windows build produce a portable folder at `dist/windows/TrophyTracker/` containing `TrophyTracker.exe` and its `_internal` directory, and a ZIP at `dist/TrophyTracker-<version>-windows-x86_64-portable.zip` containing the `TrophyTracker` folder. No installer is produced; extracting the whole folder keeps `_internal` beside the executable. Windows packaged builds use a windowed executable with no console. Windows packaging remains experimental unless published.

**DATA-94 — MUST** Version in artifact names comes from the application version constant; on the development line artifacts use that development version.

**DATA-95 — MUST** Bundle only runtime artwork and fonts: application icon, logo, per-size icons, and the Inter and Space Grotesk font families with their license notices. Do NOT bundle `database/`, `logs/`, `cache/`, design proposals, historical reference art, or local account data. Packaging input paths resolve relative to the repository, independent of the caller's working directory.

**DATA-96 — MUST** The optional native RAHasher helper may be bundled only as a set: executable, `RAHasher-COPYING.txt` and `RAHasher-SOURCE.txt`. If the executable is present without either notice file, the build MUST fail rather than ship an unlicensed binary. If no executable is present, the build succeeds without it. The Linux helper should be built on the release Linux platform; the Windows helper uses the Windows executable.

**DATA-97 — MUST** Frozen builds include the credential-vault backend imports for their platform (Windows Credential Manager backend and required Windows crypto/ctypes modules on Windows; Secret Service backend on Linux) so the vault is not silently unavailable in packaged runs.

**DATA-98 — MUST** Include a packaging smoke check executable as a separate check that takes the built executable path. It runs the executable with isolated per-user directories, isolated home/data environment, and offscreen Qt platform. On Windows, if the first offscreen attempt exits early, retry without forcing offscreen; Linux makes one attempt.

**DATA-99 — MUST** The smoke check allows 20 seconds of startup lifetime, polling every 0.25 seconds. Success requires the process to remain alive until the deadline, with no non-empty `logs/crash.log` under the isolated data root, and with `<isolated data root>/database/retrocheevos.db` created. It then terminates the process gracefully, waiting up to 10 seconds before forced kill.

**DATA-100 — MUST** If the process exits early, the smoke check reports the exit status, survival time and the last 20 lines of captured output and continues to the next applicable attempt. It exits with status 0 on success, 1 on failed startup/crash/missing database, and 2 for wrong arguments or a missing executable. It must work for both the frozen folder executable and the AppImage (with AppImage extraction-and-run mode when FUSE is unavailable).

**DATA-101 — SHOULD** Packaging be tested without building by verifying that inputs resolve from the repository, that only approved artwork/fonts are included, and that RAHasher notices enforce all-or-none inclusion.

### Acceptance examples
- **Given** version `1.2.3` and a successful Linux build, **when** packaging completes, **then** `dist/TrophyTracker-1.2.3-x86_64.AppImage` exists and `dist/TrophyTracker/TrophyTracker` is the folder payload.
- **Given** `RAHasher.exe` is placed in the helper directory but `RAHasher-SOURCE.txt` is missing, **when** packaging runs, **then** it aborts before analysis/output with a licensing error.
- **Given** a healthy frozen build, **when** the smoke check runs with an empty isolated data root, **then** the process survives the 20-second window, the database file exists and the crash log is empty; **if** the process exits after 2 seconds, **then** the check fails and prints the exit status and output tail.
- **Given** the smoke check is called with no executable argument, **then** it exits with status 2.

## 10. LEGACY IMPORT — Existing Application Interoperability

This section describes the existing application's on-disk interoperability contract so a clean-room implementation can import its data without seeing its source.

### 10.1 Existing database locations and marker

**LEGACY-1 — MUST** For import, look for the existing database using the same data-root rules: source runs use the repository root; packaged runs use the first non-empty of `LOCALAPPDATA` then `XDG_DATA_HOME` followed by `Retrocheevos`; otherwise `~/.retrocheevos`. The database is at `<data root>/database/retrocheevos.db`. SQLite may have companion `<database>-wal` and `<database>-shm` files; a consistent read MUST include uncheckpointed WAL contents and MUST NOT ignore or delete companion files.

**LEGACY-2 — MUST** The existing schema version is stored in SQLite's `user_version` header field. The current existing schema version is 28; versions 1 through 28 are importable historical layouts. Version 0 with no user tables means no data and is a successful no-op. Version greater than 28 is unsupported and MUST be rejected without modifying the source. Version 0 with non-empty tables, or a version whose required tables are missing, is unrecognized and MUST be rejected.

**LEGACY-3 — MUST** Before import, check the source consistently and in read-only mode for SQLite integrity and foreign-key validity. If the source cannot be opened consistently, is corrupt, is locked beyond the chosen snapshot mechanism, or fails validation, abort without modifying source or target.

### 10.2 Current (version 28) table layout and meaning

The following are interop names and declared types. SQLite type names are affinities; timestamps are stored as ISO-8601-compatible text. Boolean values are stored as 0/1. Primary keys and equality are case-sensitive unless stated.

**`accounts`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local account identity |
| username | TEXT NOT NULL, unique | RetroAchievements username; natural key |
| api_key | TEXT NOT NULL | Database fallback key; empty string means none |
| is_active | BOOLEAN NOT NULL DEFAULT 0 | 1 for the single displayed account |
| last_synced_at | DATETIME nullable | Last successful account sync |

**`consoles`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK | RetroAchievements console ID |
| name | TEXT NOT NULL | Console display name |
| icon_path | TEXT nullable | Local cached icon path |

**`games`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK | RetroAchievements game ID |
| title | TEXT NOT NULL | Game title |
| console_id | INTEGER NOT NULL → consoles.id | Console |
| image_path | TEXT nullable | Local cached cover path |
| genre | TEXT nullable | Genre text |
| game_type | TEXT nullable | One of `Retail`, `Homebrew`, `Hack`, `Demo`, `Prototype` |
| has_achievements | BOOLEAN NOT NULL DEFAULT 0 | Whether the game has an achievement set |
| median_time_to_beat_hardcore_seconds | INTEGER nullable | Median hardcore completion time in seconds; unknown is NULL, zero is real |
| times_used_in_hardcore_beat_median | INTEGER nullable | Sample size behind that median |
| retroachievements_url | TEXT nullable | Game page URL |
| last_synced_at | DATETIME nullable | Catalog sync time |

**`game_hashes`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local row ID |
| game_id | INTEGER NOT NULL → games.id | Owning game |
| hash | TEXT NOT NULL | Supported ROM hash; normalize to lowercase on import |

Duplicates are possible historically; a game's hash set is replaced as a whole during refresh.

**`achievements`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK | RetroAchievements achievement ID |
| game_id | INTEGER NOT NULL → games.id | Owning game |
| title | TEXT NOT NULL | Achievement title |
| description | TEXT NOT NULL | Achievement description |
| points | INTEGER NOT NULL | Point value |
| badge_path | TEXT nullable | Local cached badge path |

**`user_achievements`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local row ID |
| account_id | INTEGER NOT NULL → accounts.id | Owner |
| achievement_id | INTEGER NOT NULL → achievements.id | Achievement |
| unlocked_at | DATETIME nullable | Unlock time |
| hardcore | BOOLEAN NOT NULL DEFAULT 0 | Hardcore state |

Unique on `(account_id, achievement_id)`. These tables are legacy cached unlock state and may be sparsely populated.

**`rom_folders`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local row ID |
| path | TEXT NOT NULL | Configured folder path |
| console_id | INTEGER nullable → consoles.id | Optional fixed console |
| watch_enabled | BOOLEAN NOT NULL DEFAULT 0 | Legacy flag with no functional effect |
| account_id | INTEGER nullable → accounts.id | Owner; NULL means unowned |

Unique on `(account_id, path)`, plus unique path where `account_id IS NULL`.

**`installed_roms`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local ROM identity; also names local cover files `<id>.png` |
| game_id | INTEGER nullable → games.id | Matched catalog game; NULL means unmatched |
| file_path | TEXT NOT NULL | Local file path |
| hash | TEXT NOT NULL | Computed supported ROM hash |
| console_id | INTEGER NOT NULL → consoles.id | Console |
| detected_at | DATETIME nullable | Index time |
| account_id | INTEGER nullable → accounts.id | Owner; NULL means unowned |
| last_played_at | DATETIME nullable | Last successful launch |
| file_size | INTEGER nullable | Size at hash time; NULL forces rehash |
| file_mtime_ns | INTEGER nullable | Modification time in nanoseconds at hash time; NULL forces rehash |
| manual_match | BOOLEAN NOT NULL DEFAULT 0 | 1 when the user chose `game_id` manually |

Unique on `(account_id, file_path)`, plus unique path where `account_id IS NULL`.

**`emulator_configs`**

| Column | Type / constraint | Meaning |
|---|---|---|
| console_id | INTEGER PK → consoles.id | One configuration per console |
| executable_path | TEXT NOT NULL | Emulator executable or Flatpak launcher path |
| arguments_template | TEXT nullable | Optional arguments containing placeholder `{rom_path}` |
| core_path | TEXT nullable | Optional libretro core path |
| flatpak_app_id | TEXT nullable | Flatpak application ID when configured |
| flatpak_installation | TEXT nullable | Flatpak installation scope (`user` or `system`) |

A null/empty Flatpak ID means a native executable configuration.

**`user_list_definitions`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | List identity |
| account_id | INTEGER NOT NULL → accounts.id | Owner |
| name | TEXT NOT NULL | Display name, unique per account |
| slug | TEXT nullable | Predefined identity; NULL for user-made lists |
| is_predefined | BOOLEAN NOT NULL DEFAULT 0 | Built-in flag |
| created_at | DATETIME nullable | Creation time |

Unique on `(account_id, name)`. Known predefined slug values are `blocked`, `library`, `want_to_play`, `playing`, `completed`, `abandoned`; only `Blocked` (`blocked`) remains active in version 28. A slug outside the known values is treated as an ordinary user list rather than an error.

**`user_lists`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Membership row |
| account_id | INTEGER NOT NULL → accounts.id | Owner |
| game_id | INTEGER NOT NULL → games.id | Game |
| list_type | TEXT NOT NULL | Legacy identifier; still written |
| added_at | DATETIME nullable | Time added |
| list_id | INTEGER nullable → user_list_definitions.id | Authoritative list identity when non-NULL |

Unique on `(account_id, game_id, list_id)` for non-NULL `list_id`. For user-created lists, the legacy `list_type` value is the sentinel `custom`; for predefined lists it is the slug. Readers MUST use `list_id`, not `list_type`, to determine membership.

**`user_preferences`**

| Column | Type / constraint | Meaning |
|---|---|---|
| account_id | INTEGER NOT NULL → accounts.id | Owner; composite PK |
| key | TEXT NOT NULL | Preference key; composite PK |
| value | TEXT nullable | Text-encoded value |

**`notifications`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Notification identity |
| account_id | INTEGER NOT NULL → accounts.id | Owner |
| type | TEXT NOT NULL | One of `achievement_released`, `new_supported_game`, `badge`, `event`, `followed_game_update` |
| game_id | INTEGER nullable → games.id | Related game |
| message | TEXT NOT NULL | Message text |
| created_at | DATETIME nullable | Creation time |
| read | BOOLEAN NOT NULL DEFAULT 0 | Read state |

**`profile_stats`**

| Column | Type / constraint | Meaning |
|---|---|---|
| account_id | INTEGER PK → accounts.id | Owner |
| points | INTEGER NOT NULL DEFAULT 0 | Softcore/combined points |
| hardcore_points | INTEGER NOT NULL DEFAULT 0 | Hardcore points |
| games_beaten | INTEGER NOT NULL DEFAULT 0 | Beaten count |
| games_mastered | INTEGER NOT NULL DEFAULT 0 | Mastered count |
| completion_percentage | REAL NOT NULL DEFAULT 0 | Average completion percentage |
| last_synced_at | DATETIME nullable | Profile sync time |
| true_points | INTEGER NOT NULL DEFAULT 0 | RetroAchievements RetroPoints |
| user_pic_path | TEXT nullable | Profile image path fragment from the API |
| stats_revision | INTEGER NOT NULL DEFAULT 0 | Formula version that produced cached figures |

**`badges`**

| Column | Type / constraint | Meaning |
|---|---|---|
| id | INTEGER PK AUTOINCREMENT | Local row ID |
| account_id | INTEGER NOT NULL → accounts.id | Owner |
| name | TEXT NOT NULL | Badge name |
| image_path | TEXT nullable | Cached image path |
| owned | BOOLEAN NOT NULL DEFAULT 0 | Ownership |
| progress | REAL nullable | Progress if applicable |
| is_event | BOOLEAN NOT NULL DEFAULT 0 | Event award rather than ordinary badge |

Unique on `(account_id, name)`.

**`game_completion`**

| Column | Type / constraint | Meaning |
|---|---|---|
| account_id | INTEGER NOT NULL → accounts.id | Composite PK, owner |
| game_id | INTEGER NOT NULL → games.id | Composite PK, game |
| percent_complete | REAL NOT NULL | Completion percentage 0–100; 0 if maximum unknown |
| last_synced_at | DATETIME nullable | Sync time |
| highest_award_kind | TEXT nullable | RetroAchievements highest award, e.g. `beaten-hardcore`, `beaten-softcore`, `completed`, `mastered`; NULL if none |
| achievements_unlocked | INTEGER nullable | Unlocked count when known |
| achievements_total | INTEGER nullable | Total count when known |

**`pending_credential_deletions`**

| Column | Type / constraint | Meaning |
|---|---|---|
| username | TEXT PK | Account whose old vault entry awaits deletion |
| created_at | TEXT NOT NULL | Deletion-intent timestamp |

These are cleanup intents for the existing machine's vault, not user library data.

**`game_metadata_fetches`**

| Column | Type / constraint | Meaning |
|---|---|---|
| game_id | INTEGER NOT NULL → games.id ON DELETE CASCADE | Game; composite PK |
| metadata_kind | TEXT NOT NULL CHECK (`hashes` or `median_time`) | Kind; composite PK |
| outcome | TEXT NOT NULL CHECK (`value`, `empty`, `failed`) | Last result kind |
| checked_at | TEXT NOT NULL | Time of latest attempt |

Interpretation follows DATA-16: successful empty outcomes expire after 30 days; failed outcomes retry immediately; values remain when a later attempt fails; no invented historical markers.

**Obsolete tables that may exist in older sources:** `notification_settings`, `leaderboard_cache`, `rom_destinations`, `console_quick_links`. Their contents are not needed; ignore them. They were removed in existing schema versions 22 and 20 respectively.

### 10.3 Historical layout differences for versions 1–28

**LEGACY-4 — MUST** Normalize older source versions to version-28 meaning using these milestones. Missing later tables or columns are treated as absent/defaulted, not as errors.

| Version | Change in existing schema |
|---|---|
| 1 | Base tables: accounts, consoles, games, game_hashes, achievements, user_achievements, rom_folders (no account owner), installed_roms (no owner/last-played/fingerprint/manual flag), user_lists (no list definition), notifications, profile_stats (no true points/avatar/revision), badges (no event flag), plus obsolete notification_settings and leaderboard_cache, plus indexes |
| 2 | Unique constraints on account username, account/achievement, global folder path, global ROM path, account/badge name, account/game/legacy list type |
| 3 | Adds `game_completion` (account, game, percent, last sync) |
| 4 | Adds `emulator_configs` (no core or Flatpak fields) |
| 5 | Adds obsolete `rom_destinations` |
| 6 | Adds obsolete `console_quick_links` |
| 7 | Adds `badges.is_event` |
| 8 | Adds `profile_stats.true_points` and `profile_stats.user_pic_path` |
| 9 | Purges games without achievement sets and dependent list/completion rows; unlinks installed ROMs from them |
| 10 | Removes following-list memberships |
| 11 | Adds `game_completion.highest_award_kind` |
| 12 | Adds `installed_roms.last_played_at` |
| 13 | Adds `game_completion.achievements_unlocked` and `achievements_total` |
| 14 | Adds `profile_stats.stats_revision` |
| 15 | Adds `user_list_definitions` and `user_lists.list_id`; converts distinct legacy list types into definitions. Display-name mapping: `want_to_play`→`Want to Play`, `playing`→`Playing`, `completed`→`Completed`, `abandoned`→`Abandoned`, `blocked`→`Blocked`; other values keep the value as name. Slug equals the original list type, predefined flag 1. |
| 16 | Deletes stock predefined lists `library`, `want_to_play`, `playing`, `completed`, `abandoned` and their memberships; `blocked` remains |
| 17 | Drops legacy unique constraint on `(account_id, game_id, list_type)`, allowing a game in multiple custom lists |
| 18 | Adds `user_preferences` |
| 19 | Adds `emulator_configs.core_path` |
| 20 | Drops `rom_destinations` and `console_quick_links` |
| 21 | Adds `account_id` to `rom_folders` and `installed_roms`; assigns existing rows to active account or lowest account ID, or leaves NULL if no accounts; indexes owner |
| 22 | Drops `notification_settings` and `leaderboard_cache` |
| 23 | Lowercases all existing `game_hashes.hash` values |
| 24 | Replaces global folder/ROM path uniqueness with per-account uniqueness plus separate unique index for unowned paths |
| 25 | Adds `emulator_configs.flatpak_app_id` and `flatpak_installation` |
| 26 | Adds `installed_roms.file_size`, `file_mtime_ns`, `manual_match`; existing vectors are NULL/0 |
| 27 | Adds `pending_credential_deletions` |
| 28 | Adds `game_metadata_fetches` |

**LEGACY-5 — MUST** For sources before version 21, interpret all folder and ROM rows as belonging to the active account, otherwise the lowest account identifier; if there are no accounts, treat them as unowned. For sources at version 21 or later, NULL account owner means unowned and must stay unowned.

**LEGACY-6 — MUST** For sources before version 18, treat preferences as absent. For sources before version 26, treat fingerprint columns as absent (NULL), which forces re-hashing, and manual-match as 0. For sources before version 28, treat metadata fetch markers as absent (never checked), without fabricating timestamps. For sources before version 25, treat Flatpak fields as absent.

**LEGACY-7 — MUST** For sources before version 15, derive list definitions from distinct `(account_id, list_type)` pairs using the mapping in LEGACY-4, attach each membership to its derived definition, and then apply the version-16 removal so only `Blocked` and user-created/custom lists remain. For version 15 and later, use `list_id` as authoritative. Ignore legacy `list_type` values when reading membership.

**LEGACY-8 — MUST** A source version 1 may lack the later unique username constraint; if it contains duplicate usernames, reject the import as ambiguous rather than guessing.

### 10.4 Existing credential vault naming

**LEGACY-9 — MUST** The existing application stores API keys in the OS credential vault under service name `Retrocheevos`, one entry per RetroAchievements username, using the username as the entry account name. On Windows this is Credential Manager generic credentials; on Linux it is Secret Service. The database `accounts.api_key` remains the fallback.

**LEGACY-10 — MUST** When determining an imported account's key, use the existing application's precedence: a non-empty source `accounts.api_key` wins; otherwise read the source vault entry for that username under service `Retrocheevos`; otherwise import the account with no key and mark it as requiring the user to enter a key. Fallback keys may be copied as account credentials; vault reads are read-only.

**LEGACY-11 — MUST NOT** Delete, overwrite, or otherwise modify any entry in the existing application's credential vault, including entries for accounts not imported and entries named by source `pending_credential_deletions`. Do not execute pending deletion intents from the source database during import. Store imported keys in the new application's own credential storage/fallback, never by mutating the old service's entries.

**LEGACY-12 — SHOULD** If the old vault is unavailable during import, import the database data anyway, leave affected accounts without a key, report how many need key re-entry, and never fail the whole import solely because the vault is unavailable.

### 10.5 Import rules

**LEGACY-13 — MUST** Import opens the old database strictly read-only and works from a consistent snapshot. It MUST NOT write to the old database, change its journal mode, run migrations or VACUUM on it, alter or delete WAL/SHM files, rename/move/delete the old database, or clean old backup files. Merely opening the old database must produce no byte changes to the old files.

**LEGACY-14 — MUST** Import is atomic with respect to the new application's database: all validation and conversion happen before or within one target transaction. A failure, cancellation, conflict or read error leaves the target database unchanged. Target-only data not present in the source MUST be preserved (merge/additive import), not wiped.

**LEGACY-15 — MUST** Import is idempotent. Importing the same source database repeatedly, or importing it again after a partial previous failure that rolled back, produces the same target state as a single successful import, with no duplicated accounts, games, consoles, achievements, hashes, ROM folders, installed ROMs, list definitions, memberships, completions, badges, profile stats, preferences, notifications, emulator configurations or metadata-fetch markers.

**LEGACY-16 — MUST** Use natural keys for identity when importing into an existing target:
- accounts by exact username; preserve account identity/data across repeated imports and map source account IDs to target account IDs for all dependent rows;
- catalog consoles/games/achievements by RetroAchievements IDs;
- list definitions by account and name/slug, preserving source definition IDs mapped to target IDs for memberships;
- memberships by account, game and list definition;
- ROM folders and installed ROMs by account and path;
- preferences by account and key;
- profile statistics/game completion/metadata markers by their composite natural keys;
- emulator configuration by console;
- badges by account and name.

On repeated import, source values for imported fields update/merge deterministically; a target credential already present is preserved rather than replaced by an absent or older source credential; target-only rows are untouched. Missing optional fields from older schemas MUST NOT erase populated target fields with invented defaults.

**LEGACY-17 — MUST** Preserve account activation state: import the source `is_active` choice when the target has no conflicting displayed account; otherwise do not end with more than one displayed account. Preserve account last-sync times, completion timestamps, unlock times, added-at times, detection times, last-played times, manual-match flags, archive/event flags, award classifications, and preference values.

**LEGACY-18 — MUST** Normalize imported `game_hashes.hash` values to lowercase and retain all supported hashes for each game. Normalize legacy uppercase hashes from pre-v23 sources and deduplicate exact duplicate `(game_id, hash)` pairs without inventing new hashes.

**LEGACY-19 — MUST** Import source rows whose game has no achievement set only as historical installed-ROM matches/unlinked records when needed; do not resurrect them into the browsable catalog, list views or Explorer. Preserve shared catalog metadata and metadata-fetch freshness markers so successful empty results retain their 30-day freshness window.

**LEGACY-20 — MUST** Import user-picked cover images from `<old data root>/cache/local_covers/<source installed-rom id>.png` when present and the target ROM is imported without an existing cover, naming the target file using the newly assigned installed-ROM ID. Never delete or alter old covers. Do not import downloaded/refreshable caches (`images`, `badge_images`, `activity_icons`, `user_pics`, `rom_covers`, `thumbnail_*`, or disc-hash temporary directories).

**LEGACY-21 — MUST** Preserve emulator configurations including legacy native executables, argument templates, libretro core paths and Flatpak app/installation fields. Preserve the meaning that a null Flatpak ID is native; do not convert native configurations into Flatpak ones.

**LEGACY-22 — MUST** Preserve custom and Blocked list memberships and manual game matches. A game may remain in several custom lists after import. Blocked-game exclusion rules MUST apply immediately to imported data.

**LEGACY-23 — SHOULD** Report an import summary with counts of imported accounts, accounts requiring key re-entry, catalog games, installed ROMs, ROM folders, lists, memberships, completions, preferences, emulator configurations and user-picked covers. The summary MUST NOT include any API key.

**LEGACY-24 — MUST** Support importing a source while the old application is not running. If the old database is actively written and a consistent snapshot cannot be obtained, fail cleanly and tell the user to close the old application; never import a torn or partially written state.

### Acceptance examples
- **Given** an old version-28 database with account `Nora` (`is_active=1`), a Blocked list containing game 700, a manual match for `/games/700.gba`, and preference `window.width=1111`, **when** imported twice into an empty target, **then** both imports succeed with one account, one Blocked membership, one manual match and the same preference value, and the source files' bytes are unchanged.
- **Given** `Nora` has an empty fallback column and the old vault holds `OLD-NORA-KEY` under service `Retrocheevos`, **when** imported, **then** the new application receives that key without deleting or changing the old vault entry; **when** the old vault is unavailable, **then** the import succeeds and `Nora` is reported as requiring a key.
- **Given** a version-26 database with `manual_match=1`, `last_played_at=2026-02-03T10:00:00`, and NULL fingerprint columns, **when** imported, **then** the manual match and last-played time are preserved and the NULL fingerprint causes one re-hash on next verification.
- **Given** a version-15 database with custom list `Road Trip` and membership rows, **when** imported, **then** the custom list and memberships are preserved while `library`, `want_to_play`, `playing`, `completed` and `abandoned` stock lists/memberships are dropped and `Blocked` remains.
- **Given** a version-20 database with two accounts and unowned library rows, **when** imported, **then** pre-account-scope ROM/folder rows are assigned by the documented active-or-lowest-account rule; **given** a version-21 database with NULL-owner rows, **then** they stay unowned.
- **Given** a source database has `pending_credential_deletions` for `nora` and vault entry `nora`, **when** imported, **then** the old vault is not queried for deletion and the entry remains in the old vault; the new application has no imported pending-deletion row.
- **Given** the source database is locked or corrupt, **when** import attempts to read it, **then** the target remains unchanged and the import fails; **given** the import fails halfway, **then** the target transaction rolls back and a later retry is idempotent.
- **Given** source installed-ROM ID 42 has `cache/local_covers/42.png`, **when** the target assigns imported ROM ID 9, **then** the cover is copied to the target's local-covers folder as `9.png` and the source cover remains.

## Open questions

1. Should replacing credentials for an existing account preserve its last successful synchronization timestamp? The legacy behavior overwrites the last-sync time with an empty value when the account form performs the replacement; preserving it would avoid unnecessary resyncs but differs from existing behavior.
2. Should portable export include user-picked local cover images (currently database-only), or remain strictly a sanitized database snapshot?
3. Should legacy import from pre-v16 databases preserve memberships of the old stock lists (`want_to_play`, `playing`, `completed`, `abandoned`, `library`) as user-created lists instead of deleting them as the historical upgrade does?
4. Is an interactive import screen required, or is an offline/command-line import operation with the same rules sufficient for the first release?
5. For restore, should the application provide an in-app restore workflow, or is the documented offline restore procedure sufficient?
6. If the legacy source is version 1 with duplicate usernames, should import reject the whole source or allow selecting which duplicate account to import? This specification currently requires rejection to avoid ambiguity.