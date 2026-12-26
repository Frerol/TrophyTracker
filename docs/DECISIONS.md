# Implementation decisions

- The native database uses its own schema and a native format sentinel. Native
  versions 26 to 28 are the initial migration chain, with 29 current. Fresh
  creation applies the chain in one transaction and upgrades apply one
  transaction per version, following a verified backup. Historical layouts from
  the existing application enter through the read-only import flow. A file
  without the native sentinel must never be migrated in place. An unversioned
  database with an existing layout is backed up before validating its format.
  The legacy importer discovers historical locations on demand and validates a
  private copy, including committed WAL data when present. If the source
  changes during copying or has a rollback journal with content, import asks
  the user to close the source application and retry.
- Window geometry and dismissed release version are global per the specification
  README. Library and Continue Playing cover sizes are account-scoped.
  Historical account preferences remain available to export. An imported
  active account can seed missing global window and update values.
- Native and imported credentials use the `TrophyTracker` vault service.
  Imported keys are staged in the native fallback and reconciled through the
  normal startup path. Existing target accounts retain their key during
  import. The legacy importer reads the historical service on demand. Local
  backups can contain fallback credentials.
- When Windows lacks `LOCALAPPDATA`, use `AppData/Local` under the user's
  home. On Linux, an unset, empty, or relative `XDG_DATA_HOME` uses the
  per-user XDG default.
- Usernames preserve case and use exact identity. List names use Unicode casefold
  after trimming. A Blocked list has a stable identity independent of its name.
  The service supports renaming it under DATA-50. The baseline Lists toolbar
  disables that action per GUI-LST-2. If a custom list already uses the default
  name during recovery, choose the first available numbered Blocked name.
- Rescans and verification preserve manual matches even when the digest changes
  under DATA-7 / DATA-9 in the errata. Returning to automatic is an explicit edit. Absolute ROM paths are normalized
  lexically with the native OS case rules. Symlink targets do not define index
  identity. An imported Windows path can be retained on Linux without treating it
  as a Linux file. Blocked matched games are hidden in Library per LIB-24 and
  DATA-54. Beaten and mastered games remain visible under the Library filters.
- Normalized hashes use per-game deduplication and case-insensitive lookup.
  Failed fetches retain usable cached values and become eligible immediately.
  A successful empty lookup expires at exactly 30 days. A historical value
  without a marker remains available. An offset-less stored timestamp is
  preserved and compared only to another offset-less timestamp. A freshness
  comparison against a timestamp with incompatible offset information treats
  the cache as eligible for refresh.
- Discovery has a durable shared silent first baseline. Each new event ID is
  consumed upon successful discovery and its notice belongs to the account that
  completed discovery. Interrupted catalog activity can store event IDs without
  consuming discovery. Read notices remain stored so repetition cannot recreate
  them. Profile calculation and endpoint normalization belong to the sync
  package. Unknown completion counts remain nullable.
- Restore is an offline operation reachable from Settings. Portable export is
  a sanitized database only. Old stock lists found in a source are imported as
  ordinary lists. Ambiguous duplicate usernames reject the source. The importer
  retains target IDs and preserves its existing credentials when merging.
- PLAN-SAFE-2 safety copies are verified SQLite snapshots in
  `backups/pre-restore/`, with unique `.db` filenames. Upgrade retention looks
  only at files directly in `backups/`. The rebuilt window shows the copy's
  path in a restore result dialog. The restore uses SQLite's destination
  transaction with full synchronization and leaves journal and WAL recovery
  to SQLite. [SQLite Online Backup API](https://www.sqlite.org/c3ref/backup_finish.html)
  [SQLite synchronous settings](https://www.sqlite.org/pragma.html#pragma_synchronous)
- PLAN-SAFE-5 runs full integrity and foreign key checks on a disposable copy
  during offline restore so SQLite can read its journal without changing the
  live files. When companion files exist at startup, the disposable copy is
  opened and queried for the same schema information as the live database.
  Only SQLite damage errors from that probe trigger recovery. If the probe
  fails for another reason, startup logs the failure and opens the live files.
  After consent, recovery keeps the original bytes in a unique
  `damaged-database-*` folder beside the database, outside backup retention.
  It verifies a staged replacement on the same filesystem before removing the
  old companions. A marker records the kept folder during replacement. Startup
  offers recovery again if the marker survives an interruption. A retry reuses
  the recorded copy when available, or keeps the current files in a new folder
  and replaces the unusable marker. Cancelling a restore from Settings reruns
  startup preparation with the current data. Quitting startup recovery exits
  the application.
  An upgrade immediately after restore keeps the selected backup within the
  usual five-file retention limit when it is directly in `backups/`.
- Catalog match and search are disk-backed. Explorer and Library share
  `Progress unavailable` for unknown progress and use combined counts on
  baseline cards. Explicit single-file scan goes straight to the console and
  file picker. The full sidebar stays at minimum size. Close-to-tray and its
  preference belong to the tray milestone. Emulator removal requires
  confirmation.
- For matched ROMs, fall back to adjacent artwork after cached or downloaded
  RetroAchievements artwork and Libretro box art. Use the same adjacent-file
  lookup as for unmatched ROMs. The painted Library Play control is 40 px
  high, with fixed space above it for the missing-emulator label.
- Game detail opens in Hardcore and remembers its mode, filter, sort, selection
  and scroll while an achievement is open. Details refresh at ten minutes or on
  request. Migration 29 adds account-scoped game snapshots with nullable
  definition fields and per-mode state and dates. Existing catalog definitions
  and legacy unlocks can render before the first successful detail response.
  A legacy date is used only for its recorded mode. The RetroAchievements
  endpoint's general unlock date can equal the hardcore date for a single
  hardcore unlock. A hardcore unlock also counts as unlocked in softcore,
  without adding the modes together. The general unlock date is shown as a
  separate softcore date only when it is earlier than the hardcore date;
  otherwise the softcore state is unlocked with no separate date and is
  described as unlocked with hardcore. Cached hardcore unlocks without a stored
  softcore state read as softcore unlocked without a schema migration. Mode
  totals stay unavailable only when a row's mode state cannot be established.
  [RetroAchievements User Game Progress API](https://api-docs.retroachievements.org/v1/get-game-info-and-user-progress)
- RetroArch core discovery maps RetroAchievements console IDs to Libretro
  `database` names and suggests only cores with a readable `.info` file. When
  several installed cores match and the Core field is empty, only widely
  accepted defaults are preselected: Snes9x for Super Nintendo/Super Famicom,
  mGBA for Game Boy Advance, and Genesis Plus GX for Mega Drive/Genesis. A
  single match is always preselected; other multiple matches are left to the
  user.
- PLAN-SAFE-1: Settings shows one inline notice naming every account whose key
  is still held in the database fallback, says that local backups can contain
  the key, and offers a single Try the Vault Again control that runs the
  existing `Accounts.reconcile()` in the background. The fallback condition is
  exposed as the boolean `Account.key_in_fallback`; no API returns the key for
  the notice. A failed retry keeps the notice with an inline failure message
  until a later retry moves the key or the affected accounts change.
- PLAN-SYS-1–6: Systems opens first. The account form, profile sync and
  database transfer controls keep their existing workflows in the new
  sections while the remaining Accounts, Sync and Backup design is pending.
  Configured systems are sorted by name, with the most recently saved system
  highlighted at the top for the displayed account. Folder counts include
  indexed files below each root, including overlapping roots.
- PLAN-SYS-2–4: A folder already assigned to a different console is reported
  by name, so the user can remove that assignment before adding the folder
  to a new console. Selecting an imported folder with no console explicitly
  assigns it. Imported unassigned folders appear in Systems and remain
  manageable from Library. EmuDeck suggestions use mapped console IDs and
  require the corresponding directory to exist. Applying a suggestion adds
  it to the draft. The optional post-save scan opens Library and scans the
  newly added roots in one coordinated job.
- PLAN-SYS-5: The stored RetroAchievements name takes precedence over the
  offline name. Empty names and generated `Console <id>` names resolve from
  the offline list when read, including in existing databases. Newly seeded
  records use the offline name when available. No schema upgrade is needed.
- Dolphin conversions for RVZ, WIA and GCZ always use a temporary directory in
  the application cache folder (`trophytracker-disc-hash`), never
  `XDG_RUNTIME_DIR`, so large temporary ISOs stay on disk-backed application
  storage instead of consuming the desktop runtime folder. Conversion failures
  log one warning with the failure cause and only the file basename, never the
  user's full ROM path. Unmatched entries without a digest are explained as a
  hash-calculation failure in Library rather than as missing from the catalog;
  explicit Verify hashes retries them after a helper becomes available.
- PLAN-NET-2: Coordinated jobs hold waits up to 60 seconds with a visible retry
  time and a cancel control. A longer wait ends the job and shows the retry time
  in the system's local timezone. A hintless bulk request uses the existing
  1, 2 and 4 second retry sequence, followed by a shared 4 second cooldown if
  the final attempt also receives a 429. One-shot requests stop on a 429.
  RetroAchievements artwork uses the same cooldown and can still use its cache.
- PLAN-NET-2: The cooldown file holds the UTC receipt and expiry times and the
  monotonic receipt time. It lives outside the database so switching accounts or
  restoring a backup cannot clear it. In-session waits use monotonic time.
  On relaunch, the UTC deadline survives a reboot and the monotonic time protects
  against early requests when the clock jumps forward on the same boot. An
  HTTP-date hint uses the server's Date header when present. Invalid, expired
  or implausible hints beyond 100 years use the local backoff.
- PLAN-NET-3: A system list and its hashes stay fresh for 30 days. A save commits
  before requesting the list, and a failed request leaves a retry control in
  Systems. Regular sync refreshes the console registry and the union of shared
  emulators, the displayed account's assigned folders and its indexed ROM
  consoles. It also fetches the Events list before saving completion progress.
  The explicit full fetch confirms one request per console from the cached
  registry. With no registry it first makes one lookup to obtain the count.
  Successful fetches, including empty lists, are recorded in existing global
  preferences. Catalog timestamps establish coverage for older databases that
  already have games, including consoles outside the scope of future regular
  syncs. Imported rows without a list timestamp can still be browsed.
- PLAN-NET-4: A regular sync makes one optional Achievement of the Week lookup.
  Only its title, game, console and start time are cached in existing global
  preferences. A failed lookup keeps the previous entry and its date. The
  existing silent first-discovery baseline and deduplicated unread notices
  still apply. Participation requires at least one unlock. Profile refresh
  replaces old event progress from the completion pages, preserving snapshots
  obtained by opening an event. Zero unlocks from an explicit lookup can be
  shown in that event's detail. No schema migration is needed.

## Desktop redesign, part 1

- The sidebar keeps its 220 px width at the minimum window size, with full
  destination names and keyboard shortcuts. Search opens the catalog within
  Home. The dashboard uses its own space for profile and library data, with
  the catalog search field shown when the explorer opens.
- Home keeps the four existing profile metrics, with a short note under each
  number. RetroAchievements activity for followed users stays in Recent
  Activity with a manual Refresh button. Dates there are relative, with the
  exact UTC time in the tooltip and accessible description. This and the two
  points below replace the visible texts and fixed heights of GUI-HOME-8, 12,
  14 and 15 with those of the design, under PLAN-LOOK-3.
- Continue Playing shows five games and Recent Activity three users. Show all
  expands the panel in place, so Home has a single scroll bar. A game's title
  opens its details and Play is the row's only button.
- Now Playing shows the title without a prefix. A turquoise dot and the
  session time mark a local launch, and "Recent RA activity" marks a remote
  one. The percentage is in the count's tooltip and accessible name. The
  session time and the unlocks counted for it come from a matching active
  local launch. View achievements expands the achievement tabs.
- An award without an image uses a coloured star. The colour follows the kind
  reported by RetroAchievements, and the kind is always written below. The
  design's gold, silver and bronze tiers have no source and are not shown.
  Below 860 px of page width Home previews three awards instead of four.
- Editors are frameless rounded windows that can be moved by any empty area.
  Fields keep Alt shortcuts without an underlined letter.
- Settings groups routine sync actions in Sync, and the explorer retains
  selected-console and full-catalog fetches. The Sync result describes the
  operation run in the current Settings session. The profile sync date comes
  from the database.
- System cards show example extensions only where the scanner can identify
  the console from the extension alone. The shared ROM folder form accepts a
  path or a folder picked with Browse. It stages the folder in Add/Edit
  System and saves it in the Library folder manager. Scanning is requested
  separately. Existing folder assignments and removal confirmations still
  apply.
- PLAN-SESSION-1: Migration 30 adds `play_session` with account, nullable game
  and ROM references, a stored title snapshot, console ID, emulator label, UTC
  start time, and nullable duration in seconds. Account deletion cascades
  sessions; deleting a game or ROM sets its session reference to NULL and keeps
  the row identifiable through the stored title and console. Account removal
  counts report the category as `sessions`.
- PLAN-SESSION-1: A session row is committed immediately after successful
  process creation with an unknown (`NULL`) duration, then completed by one
  daemon watcher thread blocked in `process.wait()` without polling. Duration
  is the nonnegative integer difference of `time.monotonic()` readings from
  launch to observed exit, never derived from wall-clock time, so system clock
  changes do not alter it. Start time is stored in UTC. Suspend is not detected
  or corrected from the wall clock: the raw platform monotonic clock is used,
  so on platforms whose monotonic clock pauses during suspend (such as Linux
  `CLOCK_MONOTONIC`) suspended time is excluded, and where it continues it is
  included. We do not attempt to estimate or add suspend time.
- PLAN-SESSION-1: The exit of a native emulator executable is the observed
  end. Flatpak and script launchers (`.sh`, `.bat`, `.cmd`, including EmuDeck)
  normally stay until the emulator closes, so their exit counts too, unless it
  comes within 60 seconds. Such an early exit may only mean that the launcher
  handed the game over, so the duration stays unknown. The stored emulator
  label is the existing display name (`emulator_display_name`), with the
  executable path as fallback. Period reads in the typed `Sessions` repository
  are half-open: start inclusive, end exclusive, newest first. A storage
  failure while starting or finishing a session is logged as a warning and
  never turns a successful launch into a failure; failures leave the row with
  its unknown duration instead of losing the session. Session rows are local
  only and are included in backups and portable exports by copying the
  database.
- PLAN-LOOK-4: The catalog stores only games with achievements, so an
  unmatched file cannot be told apart from a game without any. A file is "not
  recognized" when it has no hash, when its console's hashes were never
  fetched, or when the catalog has a game with the same title, which means
  another version of the file. Any other unmatched file is listed under No
  achievements and keeps Play. This replaces the Unmatched filter of GUI-LIB-6
  to 8 and the cover, title and button sizes of GUI-LIB-10.
- PLAN-LOOK-4: Folders are checked when Library opens or its data changes, not
  while the user searches or filters. A folder that is missing, unreadable or
  empty counts as unavailable, because a disconnected drive often leaves its
  empty mount folder behind. A file outside every configured folder is checked
  through its own parent folder. The check is per folder: a single missing file
  still gets the existing question when the user tries to play it.
- PLAN-LOOK-4: Each card has one button: Play, How to fix, or Set up emulator.
  How to fix opens one shared message with the actions for that problem. Play
  anyway stays available there for a file that is not recognized.
- PLAN-LOOK-4: Covers are square, so the wide cover area shows the whole cover
  over a blurred copy of itself. A game without a cover shows two letters of
  its title on a colour chosen from the title.
- PLAN-LOOK-5: Game detail shows both modes at once; the mode selector applies
  to the list and its filters. An achievement row is opened with a click or
  Enter, so the separate View achievement button is gone. Type, rarity, the
  missable notice, author, dates and recent unlocks have no stored source yet
  and are left out.
- PLAN-COMMENT-1: Each page asks for the 25 most recent comments, newest first,
  and reuses them for ten minutes. Refresh progress also refreshes them. The
  link opens `/game/{id}/comments` or `/achievement/{id}/comments`. Avatars
  are initials, so that comments cost a single request. Only http, https and
  www addresses become links; a long one is shortened on screen and shown whole
  in its tooltip.
- LIB-39: On Windows, `PATH` folders inside the Windows folder are not searched.
  They would use the whole directory limit before any other location.
- LIB-14: On Windows, RAHasher receives a short 8.3 name or a temporary copy when
  a path has characters outside the ANSI code page, because it cannot open it.
  Time while the computer sleeps does not count towards its limit. If the copy
  fails, Dolphin containers and PSP images continue with their other methods; any
  other file is reported instead of storing a whole-file MD5.
- LIB-18: On Windows, `DolphinTool.exe` is accepted from `PATH` or from the folder
  of the emulator configured for GameCube or Wii.
- GUI-WIN-1: A normal window opens no larger than the usable screen area, and one
  that starts maximized or fullscreen restores down to a size that fits. The
  maintainer approved lowering the 1024×720 minimum to that area when it does not
  fit, for example on a 1920×1080 screen at 150%.
