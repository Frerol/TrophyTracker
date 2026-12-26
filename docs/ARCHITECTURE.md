# TrophyTracker architecture

TrophyTracker is a Python 3.12+ desktop application installed from `src/trophytracker`.
PySide6 owns presentation, SQLite owns persistent state, and plain Python services
implement use cases. The only product reference is [the specification](spec/README.md).
[Decisions](DECISIONS.md) records the precedence applied where requirements disagree.

## Ownership and integration order

All paths starting with a module name in this table are relative to
`src/trophytracker/`. A directory includes its package initializer and all children.
Each work package exclusively owns its listed files and test directory.

| Work package | Production ownership | Test ownership | Dependencies |
| --- | --- | --- | --- |
| Foundation | Current top-level modules, `pyproject.toml`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `README.md` | Current `tests/test_*.py`, `tests/support.py`, `tests/__init__.py` | None |
| API + sync | `sync/` | `tests/sync/` | Foundation. Inject the library rematching callable |
| Library + hashing + matching | `library/` | `tests/library/` | Foundation |
| Artwork | `artwork/` | `tests/artwork/` | Foundation. Inject title suggestion callable |
| Emulators + launch | `launch/` | `tests/launch/` | Foundation |
| Legacy import + backup | `transfer/` | `tests/transfer/` | Foundation |
| GUI shell + settings | `ui_shell/`, `__main__.py` | `tests/ui_shell/` | All services and GUI factories at composition time |
| GUI home + awards | `ui_home/` | `tests/ui_home/` | Catalog, progress, ROMs, sync, artwork, launch, shell protocol |
| GUI explorer + lists | `ui_catalog/` | `tests/ui_catalog/` | Catalog, lists, sync, artwork, shell protocol |
| GUI library | `ui_library/` | `tests/ui_library/` | Library, sync, artwork, launch, ROMs, shell protocol |
| GUI details | `ui_detail/` | `tests/ui_detail/` | Progress, sync, artwork, launch, lists and shell protocol |
| Packaging | `packaging/`, `assets/branding/`, `assets/consoles/`, `assets/fonts/` at repository root | `tests/packaging/` | Foundation version, shell entry point |

Land the foundation first. All five service packages and the shell protocol can
then be built concurrently against these contracts. GUI packages can build
concurrently against fakes using the interfaces below. The shell owns final
construction and wiring, including service callbacks and page factory imports.
Merge service packages before enabling their corresponding UI paths. Integrate
the three page packages before running the frozen startup smoke check. Packaging
can stage assets, input validation and the smoke harness while implementation
continues. Contextual game and achievement details implement sections 15.1 and
15.2 after the baseline pages.

Only the foundation owns native SQL, migrations and repository updates. Other
packages call its repositories. The transfer source reader alone may use SQL
against historical databases. Service packages depend inward on foundation and
use injected ports for cross-package work. A type-only import may refer to a
peer contract. Qt dependencies stop at the GUI. Packaging never loads credentials
or opens the application database.

## Foundation modules

| Module | Responsibility |
| --- | --- |
| `domain`, `errors`, `paths` | Immutable records, safe exceptions and filesystem locations |
| `diagnostics` | Rotating UTF-8 logging, secret registration and crash capture |
| `database`, `schema` | SQLite connection policy, native migrations and verified upgrade snapshots |
| `accounts`, `preferences` | Selection, vault/fallback coordination and scoped typed preferences |
| `catalog`, `progress` | Console, game, achievement, hash and median metadata, completion, awards and event discovery |
| `lists`, `roms`, `emulators` | List memberships, shared Blocked predicate, index and folders, emulator configuration |
| `sessions` | Stored play sessions for launches started by TrophyTracker |
| `maintenance`, `import_store` | Native backup/export primitives and normalized legacy write boundary |
| `child_process` | Host environment and serialized Windows child creation |
| `jobs`, `foundation` | Coordinated work, cooperative cancellation and dependency construction |

Catalog search is a local read. `Catalog.search(..., CatalogFilter(explorer=True))`
requires an account and excludes finished games. UI Explorer applies display
sorting to the filtered rows using typed fields and the installed flag. For a
stable count it reads search results and `Catalog.total()` in one read transaction.
Library uses the grouped read model from `Roms.entries` and reports raw copy
counts separately. `Roms.continue_playing` supplies Home's ordered entries.
Lists and match pickers use their own predicates. Never apply the Explorer
finished-game rule to a match picker.

The service call captures an account ID on the UI thread from the current display
snapshot. The worker uses only that ID, including after sign-out, and may narrow
a result lookup to the now-deleted ID and stop. IDs are never reused by native
writes. For account mutations and recovery, share a single `Foundation` per
native database in the process. The shell acquires exclusive per-data-root
application ownership before initialization, including restore. Constructors
take injected paths, adapters or repositories. Tests supply temporary paths,
fake adapters and deterministic clocks.

### Threads, transactions and cancellation

- The UI thread owns widgets, view state, cancellation requests and delivery of
  results. Run startup storage/vault work, catalog and library reads, writes,
  subprocess operations, image decoding and network work off the UI thread.
  Native picker and modal presentation run on the UI thread.
- Each outer repository transaction owns a SQLite connection confined to its
  thread. Writes use `BEGIN IMMEDIATE`. Nested repository calls use savepoints
  and share the connection. An outer write can group one console import, one
  detail response, or another atomic unit. Never hold an SQL transaction across
  a network wait, hashing, image processing, or a UI prompt. Credentials and
  confirmed file cleanup methods that require an independent commit reject
  nesting. Credential mutations acquire the credential lock before SQLite.
- `Jobs` is the only coordinator for scan, verify, combined/profile/event sync,
  and hash/median or console backfills. Pass a worker callable to `Jobs.start`
  from the controller. Busy requests raise `BusyError` immediately. The active
  snapshot is also available while progress is coalesced. Running and terminal
  snapshots are delivered via the shell's UI-thread timer draining `updates()`.
  `JobHandle.result(timeout=0)` is safe after the matching terminal event.
- Activity, Now Playing, artwork, emulator discovery and read queries go through
  the shell's independent background dispatcher. Give each a cancellation token.
  Activity and Now Playing each have one in-flight refresh and share the Web API
  pacing object with coordinated jobs. On-demand game detail reads and refreshes
  also use the dispatcher and share Web API pacing. The shell uses account ID plus display
  generation to drop stale UI results even after switching away and back.
  Search/image requests also carry a view-specific generation. Service
  callbacks reporting partial results only enqueue immutable records.
- Each successful local launch retains its process handle and starts one daemon
  watcher thread that blocks in `process.wait()` without polling. The watcher
  removes the live session, computes duration from a monotonic clock when the
  end is observable, and finishes the stored row on that worker thread. Closing
  the application never joins the watcher or terminates the emulator; the row
  written at launch already holds an unknown duration.
- Every loop checks cancellation before taking another work item. Rate
  pacing/backoff uses `Cancellation.wait`. A request in progress may return
  within its configured timeout. Cancel stops new units and leaves committed
  results available. Scan-to-hash follow-up starts after the scan's terminal
  event. Hash jobs call the uncoordinated rematch function inside their own
  worker, including after a partially committed console fetch. Cooperative
  cancellation may report one final committed unit.
- On close, save global normal geometry, disable the shell, request coordinator
  and dispatcher shutdown, and poll while continuing event dispatch. After the
  five-second window budget, drop publication and close. Keep running worker
  resources referenced and free of widgets. Never block the UI waiting on a
  thread or force a worker to stop mid-transaction.

### Errors

`TrackerError` means a safe application failure. `ValidationError`,
`ConflictError`, `NotFoundError` and `StorageError` describe local failures.
`BusyError(ConflictError)` includes `running: str`. `SchemaError(StorageError)`
blocks startup. `RequestError` has `AuthenticationError` and `RateLimitError`
subtypes. `LaunchError` covers guarded spawn failures. `Cancelled` signals a
stop. Coordinated worker failures cross the job boundary as a safe message and
terminal state. Do not interpolate raw vault or SQLite exceptions. API clients
register the key before the request, redact all literals in any user-facing
diagnostic, and suppress the transport cause. Unexpected worker failures use
a generic message. No secret-bearing records go in UI models or progress events.

## Interfaces for remaining work

These signatures define the public integration boundary. Each service and GUI
package exports the names shown from its package initializer. Records below
are frozen, slotted dataclasses unless specified as enums or protocols. Types
such as `Game`, `RomCopy`, `JobContext` and `Cancellation` come from the
foundation declarations below. Methods in these sections run on a worker
unless expressly described as UI-thread methods.

### API + sync — `trophytracker.sync`

```python
# JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]
class WebApi:
    def __init__(self, session_factory: Callable[[], requests.Session] = requests.Session,
                 *, monotonic: Callable[[], float] = time.monotonic,
                 clock: Callable[[], datetime] = utc_now, cooldown_path: Path | None = None,
                 check_account: Callable[[int], object] | None = None) -> None: ...
    def artwork_allowed(self) -> bool: ...
    def artwork_rate_limited(self, hint: str | None, server_date: str | None) -> None: ...
    def get(self, endpoint: str, credentials: Credentials,
            parameters: Mapping[str, str | int], token: Cancellation,
            *, bulk: bool = False) -> JSONValue: ...

class SyncSummary:
    consoles: int = 0
    games: int = 0
    values: int = 0
    failures: int = 0
    new_events: int = 0
    rematched: int = 0
    remaining_unmatched: int = 0
    notice: str | None = None

class ActivityCard:
    username: str
    avatar: str | None = None
    last_seen: datetime | None = None
    presence: str | None = None
    game_id: int | None = None
    game_title: str | None = None
    console_name: str | None = None
    game_icon: str | None = None
    earned: int | None = None
    total: int | None = None
    played_seconds: int | None = None

class ActivityResult:
    cards: tuple[ActivityCard, ...]
    checked_at: datetime
    partial: bool
    failed: bool
    retry_seconds: int
    error: str | None = None
    rate_limited: bool = False

class LiveAchievement:
    definition: Achievement
    earned_at: datetime | None = None
    hardcore: bool = False

class NowPlayingResult:
    source: Literal["inactive", "local", "remote"]
    game_id: int | None
    title: str | None
    presence: str | None
    achievements: tuple[LiveAchievement, ...]
    checked_at: datetime
    retry_seconds: int = 60
    notice: str | None = None
    new_unlocks: tuple[str, ...] = ()

class Comment:
    author: str
    text: str
    submitted: datetime | None = None

class Comments:
    items: tuple[Comment, ...]
    total: int
    checked_at: datetime

class Sync:
    def __init__(self, foundation: Foundation, api: WebApi,
                 rematch: Callable[[int, Cancellation], int],
                 *, clock: Callable[[], datetime] = utc_now) -> None: ...
    def refresh_registry(self, ctx: JobContext) -> tuple[int, ...]: ...
    def fetch_catalog(self, ctx: JobContext, console_ids: tuple[int, ...], *,
                      if_stale: bool = False) -> SyncSummary: ...
    def combined(self, ctx: JobContext) -> SyncSummary: ...
    def profile(self, ctx: JobContext, *, force: bool = True) -> SyncSummary: ...
    def events(self, ctx: JobContext) -> SyncSummary: ...
    def hashes(self, ctx: JobContext, *, expanded: bool = False,
               force: bool = False) -> SyncSummary: ...
    def medians(self, ctx: JobContext, *, force: bool = False) -> SyncSummary: ...
    def console_hashes(self, ctx: JobContext, *, automatic: bool = False) -> SyncSummary: ...
    def game_detail(self, account_id: int, game_id: int, token: Cancellation, *,
                    force: bool = False) -> GameDetail: ...
    def comments(self, account_id: int, kind: Literal["game", "achievement"], identifier: int,
                 token: Cancellation, *, force: bool = False) -> Comments: ...
    def activity(self, account_id: int, token: Cancellation, *,
                 previous: ActivityResult | None = None,
                 publish: Callable[[ActivityCard], None] | None = None) -> ActivityResult: ...
    def now_playing(self, account_id: int, token: Cancellation, *,
                    local: LocalSession | None = None,
                    previous: NowPlayingResult | None = None) -> NowPlayingResult: ...
```

`utc_now() -> datetime` returns an aware UTC timestamp. The client owns
authentication, shared pacing, retries and normalization of API timestamps,
including naive API times as UTC. Cached legacy times retain their offsets
or their lack of offset. Each worker uses its own requests session.
`WebApi.get` takes an endpoint basename without authenticated parameters and
never lets caller parameters override `z` or `y`.
The `Sync` methods require `ctx.account_id`; raise `ValidationError` when absent.
`profile(force=False)` skips fresh cached statistics. Combined refreshes the
console registry, the lists and hashes of the consoles in use, the event list,
the profile, and the Achievement of the Week. Each unit commits independently.
Event progress comes from the completion pages; `game_detail` fetches it for a
single event. `finish_event_discovery` runs after the event list is saved.
`fetch_catalog` fetches the given consoles, and with `if_stale` only those
whose list is missing or older than 30 days.

A 429 response starts one cooldown shared by every request, including artwork.
`sync/cooldown.py` keeps it in `ra-cooldown` in the data directory, outside the
database, so it survives a restart, an account change and a restore. Bulk jobs
hold waits up to 60 seconds and report them through
`Cancellation.wait_with_status`. Longer waits raise `RateLimitError`, whose
`retry_seconds` gives the remaining time.
`game_detail` serves a fresh account/game snapshot or fetches the game progress
endpoint. At ten minutes the snapshot expires. A successful fetch replaces the
set atomically and a failed or cancelled response leaves the prior set available.
`comments` reads the 25 most recent comments, newest first, and keeps them only in
memory for ten minutes. `force=True` reads them again.
`console_hashes` owns the session attempt set. Activity and Now Playing take
prior immutable state for the same generation. Poll results keep cached
records and report the next interval on failure. The Home controller gates
visibility and concurrency. Now Playing computes aggregate counts and points
from the returned core achievements.

### Library + hashing + matching — `trophytracker.library`

```python
class ScanIssue:
    category: Literal["ambiguous", "unrecognized", "unreadable", "root_failed",
                      "changed", "manual_preserved", "missing"]
    path: Path
    detail: str = ""

class ScanResult:
    checked: int
    added: int
    unmatched: int
    unchanged: int
    changed: int
    matched: int
    issues: tuple[ScanIssue, ...] = ()
    invalidated_rom_ids: tuple[int, ...] = ()

class HashResult:
    digest: str | None
    method: Literal["rahasher", "psp-disc", "whole-file", "converted-disc", "unavailable"]

class RomHasher:
    def __init__(self, paths: AppPaths,
                 child_environment: Callable[[], Mapping[str, str]],
                 dolphin_folders: Callable[[], Iterable[Path]] = tuple) -> None: ...
    def hash(self, path: Path, console_id: int, token: Cancellation) -> HashResult: ...

class Library:
    def __init__(self, foundation: Foundation, hasher: RomHasher) -> None: ...
    def scan(self, ctx: JobContext, *, folder_id: int | None = None) -> ScanResult: ...
    def scan_file(self, ctx: JobContext, path: Path, console_id: int) -> ScanResult: ...
    def verify(self, ctx: JobContext) -> ScanResult: ...
    def automatic_match(self, ctx: JobContext, rom_ids: tuple[int, ...]) -> ScanResult: ...
    def rematch_unmatched(self, account_id: int, token: Cancellation) -> int: ...
    def purge_stale(self, account_id: int, token: Cancellation) -> int: ...

def suggest_title(title: str, candidates: Iterable[Game], *,
                  cutoff: float = 0.60) -> Game | None: ...
```

`dolphin_folders` gives the folders of the emulators set up for GameCube and Wii,
where the hasher looks for `DolphinTool.exe` on Windows. On Windows the hasher also
gives RAHasher a short name or a temporary copy when a path is outside the ANSI
code page, and time asleep does not count towards helper time limits.

`folder_id=None` scans all owned roots. Scan and verification preserve committed
units and report invalidated artwork IDs. Use `Catalog.hash_matches` and exact
digest equality, preferring an unambiguous console match. On verification pass
`verification=True` to retain explicit matches. Manual reassignment uses
`Roms.set_match`. The UI resolves user decisions before submitting jobs.
Follow-up auto fetch uses the same captured account after the original job
completes. `rematch_unmatched` counts newly matched copies and uses the
conditional repository update to avoid overwriting a concurrent manual choice.
`purge_stale` checks root reachability before forgetting entries. Source files
are never altered by these operations.

### Artwork — `trophytracker.artwork`

```python
class ArtRequest:
    kind: Literal["game", "rom", "award", "avatar", "activity"]
    size: int
    game: Game | None = None
    rom: RomCopy | None = None
    console_name: str | None = None
    title: str | None = None
    fragment: str | None = None
    username: str | None = None

class ArtworkImage:
    width: int
    height: int
    rgba: bytes

class Artwork:
    def __init__(self, foundation: Foundation,
                 suggest: Callable[..., Game | None],
                 session_factory: Callable[[], requests.Session] = requests.Session) -> None: ...
    def load(self, request: ArtRequest, token: Cancellation) -> ArtworkImage | None: ...
    def choose_cover(self, account_id: int, rom_id: int, source: Path,
                     token: Cancellation) -> None: ...
    def invalidate(self, rom_ids: Iterable[int]) -> None: ...
    def clear_decoded(self) -> None: ...
```

`size` is the square output pixel dimension. `rgba` contains packed top-to-bottom
RGBA rows. The GUI makes a Qt image/pixmap from the data on the UI thread.
Images are immutable, requests coalesce, cache writes publish atomically, and
the service enforces response, decode and cache budgets. Use
`suggest(title, candidates, cutoff=0.45)` for library artwork fallback. Cover
selection verifies ownership and unmatched status before publishing and checks
the record again at publication. Coordinate cover publication with the database
write transaction so it only publishes a cover for a still-indexed copy.
Forgetting copies leaves cover files in place. Account removal attempts to
delete the covers that belong to its still-indexed copies.

### Emulators + launch — `trophytracker.launch`

```python
class EmulatorCandidate:
    name: str
    executable: Path
    needs_core: bool
    flatpak_id: str | None = None
    installation: str | None = None

class DiscoveryResult:
    candidates: tuple[EmulatorCandidate, ...]
    limited: bool
    warnings: tuple[str, ...] = ()

class LocalSession:
    account_id: int
    rom_id: int
    game_id: int | None
    title: str
    started_at: datetime
    pid: int

class LaunchResult:
    session: LocalSession
    recency_saved: bool

class MissingRomError(LaunchError):
    path: Path

class MissingEmulatorError(LaunchError):
    console_id: int

class Launch:
    def __init__(self, foundation: Foundation) -> None: ...
    def discover(self, console_id: int, token: Cancellation, *, root: Path | None = None,
                 publish: Callable[[EmulatorCandidate], None] | None = None) -> DiscoveryResult: ...
    def configurable_consoles(self) -> tuple[Console, ...]: ...
    def play_copy(self, account_id: int, rom_id: int) -> LaunchResult: ...
    def play_game(self, account_id: int, game_id: int) -> LaunchResult: ...
    def game_copy(self, account_id: int, game_id: int) -> tuple[RomCopy | None, bool]: ...
    def session(self, account_id: int) -> LocalSession | None: ...

def child_environment() -> dict[str, str]: ...
def launch_arguments(config: EmulatorConfig, rom_path: Path) -> tuple[str, ...]: ...
```

`launch_arguments` returns the whole argv including the executable. Configure
offline consoles using the console IDs in the specification. The launch service
tracks process liveness by the retained process handle. Process creation is
the success point. `session` returns a live launch only for the requested
account. Diagnostics include the missing path or unconfigured console where
applicable. Hashing and launch use the same host environment adapter. On
Windows, use the foundation's `spawn_child` for emulator, Dolphin and Flatpak
process creation so they share the same lock. The launch package's
`child_environment` remains the public adapter for the hasher constructor.
After a successful spawn, the launch stores a `PlaySession` with an unknown
duration before returning and starts one daemon watcher thread that blocks in
`process.wait()`. Process exit completes the row with a monotonic duration. A
Flatpak or script launcher that exits within 60 seconds may have handed the
game over, so its duration stays unknown. A storage
failure never turns a successful spawn into a launch failure. The watcher is
never joined or asked to terminate the emulator when the application closes.

### Legacy import + backup — `trophytracker.transfer`

```python
class LegacySource:
    database: Path
    local_covers: Path

class ImportSummary:
    accounts: int
    needs_key: int
    games: int
    installed_roms: int
    folders: int
    lists: int
    memberships: int
    completions: int
    preferences: int
    emulators: int
    covers: int

class LegacyKeyReader(Protocol):
    def get(self, service: str, username: str) -> str | None: ...

class Transfer:
    def __init__(self, foundation: Foundation, source_vault: LegacyKeyReader) -> None: ...
    def import_legacy(self, source: LegacySource, token: Cancellation) -> ImportSummary: ...
    def backup(self, destination: Path | None = None) -> Path: ...
    def export(self, token: Cancellation, destination: Path | None = None) -> Path: ...

def restore_offline(source: Path, target: Path) -> None: ...
```

`restore_offline` requires exclusive ownership of the target data root before
connecting. For restore from Settings, the shell closes application services
and enters the offline operation before startup opens any pages again. Validate
source and target identity, include WAL data, check integrity and foreign keys,
and make the target commit only after the SQLite copy. Use the foundation
backup routine for native backups and `scrub_export_snapshot` for the private
export staging file. For import, validate and map historical data before or
inside `ImportStore.merge()`. Use source natural keys and capture all affected
IDs. The import store supplies operations whose semantics differ from normal
UI edits. Use standard repositories for additive writes and merge optional
catalog and emulator fields using existing typed records. Never import
source credential deletion intents. Any source key reader uses the old
`Retrocheevos` service read-only. Do not call normal account save, remove or
reconciliation inside the merge. Settings uses
`trophytracker.transfer.discovery.discover_legacy_database() -> Path` on a
worker to suggest a source for the explicit import. Prepare covers off to the side, check IDs at
publication and preserve existing choices. Report cover publication failures
and allow repeat import to fill missing covers.

### GUI shell + settings — `trophytracker.ui_shell`

Pages use the following UI-thread types and methods. Workers and result
callbacks have different thread affinity as indicated below.

```python
class Display:
    account: Account | None
    generation: int

class Services:
    foundation: Foundation
    library: Library
    sync: Sync
    artwork: Artwork
    launch: Launch
    transfer: Transfer

class GameRoute:
    game_id: int

class AchievementRoute:
    game_id: int
    achievement_id: int

class ShellPort(Protocol):
    def display(self) -> Display: ...
    def navigate(self, destination: Literal["home", "library", "lists", "settings"]) -> None: ...
    def configure_emulator(self, console_id: int) -> None: ...
    def open_detail(self, widget: QWidget) -> None: ...
    def open_game(self, route: GameRoute) -> None: ...
    def open_achievement(self, route: AchievementRoute) -> None: ...
    def back(self) -> None: ...
    def request_explorer(self, text: str = "") -> None: ...
    def notify_changes(self, areas: frozenset[str]) -> None: ...
    def submit[T](self, work: Callable[[Cancellation], T],
                  success: Callable[[T], None], failure: Callable[[TrackerError], None],
                  *, display: Display | None = None) -> Cancellation: ...
    def coordinate[T](self, name: str, work: Callable[[JobContext], T],
                      success: Callable[[T], None], failure: Callable[[TrackerError], None],
                      *, display: Display) -> JobHandle[T]: ...

class Page(QWidget):
    def set_display(self, display: Display) -> None: ...
    def refresh(self) -> None: ...
    def set_visible(self, visible: bool) -> None: ...
    def reset_root(self) -> None: ...
    def job_changed(self, snapshot: JobSnapshot) -> None: ...
    def data_changed(self, areas: frozenset[str]) -> None: ...

def create_settings(services: Services, shell: ShellPort) -> Page: ...
def run(argv: Sequence[str] | None = None) -> int: ...
```

`Page` defines no-op default hooks. `display=None` on a background submission
means global work. The worker callable must capture immutable inputs, never
read widget state, and check its token. Completion callbacks execute on Qt's
thread and are dropped when their display generation has changed. Coordinated
job broadcasts remain visible across account switches and navigation. The shell
owns status, navigation, confirmations specific to Settings, activation,
account-menu updates and startup/shutdown. Data-change areas use
`accounts`, `catalog`, `progress`, `lists`, `roms`, `emulators`, `events` and
`artwork`. Dispatch a change to visible pages with the current display.
`__main__.py` calls `run()` and is the single source/frozen application entry point.

The sidebar holds Search, the four destinations and the displayed account.
Search and Ctrl+K open Home's embedded Explorer. Shared controls live in
`components`, colours and the style sheet in `theme`, relative and exact times
in `times`, and console artwork in `console_icons`. `EditorDialog` is the
frameless base of the editor windows. Pages use these instead of defining their
own variants.

### GUI home + awards — `trophytracker.ui_home`

```python
class HomePage(Page):
    def open_explorer(self, text: str = "") -> None: ...

def create_home(services: Services, shell: ShellPort, explorer: Explorer) -> HomePage: ...
def create_awards(services: Services, shell: ShellPort) -> Page: ...
```

The shell passes the reusable embedded Explorer to Home. Home owns profile
freshness, metrics, Continue Playing, the awards summary, Now Playing with its
one-minute check, and followed-user activity, which is fetched only on request.
Awards shares display state and emits the events change after
marking notices read. Home owns invoking the opportunistic profile refresh
after activation/visibility. It and the shell cooperate via Page hooks.
Library and Home use the same cover and launch services.

### GUI explorer + lists — `trophytracker.ui_catalog`

```python
class Explorer(Page):
    query_changed: Signal  # str payload
    def set_query(self, text: str) -> None: ...
    def reload(self, *, immediate: bool = False) -> None: ...

def create_explorer(services: Services, shell: ShellPort) -> Explorer: ...
def create_lists(services: Services, shell: ShellPort) -> Page: ...
```

Explorer mirrors the Home query, owns filter/sort state and the virtualized
table, and dispatches synchronization through the shell. It never invokes
a sync service on Qt's thread. Lists owns confirmation and membership
editing. Both load cover bytes only for visible items. Preserve selection by
ID, and clamp retained scroll state after reload.

### GUI library — `trophytracker.ui_library`

```python
def create_library(services: Services, shell: ShellPort) -> Page: ...
def create_folders_dialog(services: Services, shell: ShellPort, parent: QWidget) -> QDialog: ...
```

The folder editor belongs to Library. Settings edits the same folders through
the system editor. It captures the displayed account when opening and routes scan
work through the coordinator. Library owns the virtualized cover grid, match
picker, visible summaries and artwork invalidation. After eligible
coordinated actions settle, schedule automatic hash retrieval with the original
account ID only if it remains displayed. Explicit retrieval uses the same
service with automatic suppression disabled.

### GUI details — `trophytracker.ui_detail`

```python
class GamePage(Page):
    def __init__(self, services: Services, shell: ShellPort, game_id: int, origin: str) -> None: ...

class AchievementPage(Page):
    def __init__(self, services: Services, shell: ShellPort, route: AchievementRoute,
                 game_title: str = "game", hardcore: bool = True) -> None: ...
```

`open_game` and `open_achievement` push these pages onto the shell detail stack.
Home's Explorer, Continue Playing, Library and Lists retain their origin widgets.
The achievement route inherits the game page's mode. Back or Alt+Left returns to
the previous widget. Awards opens an event as a game detail page. Each detail page
paints its local snapshot before requesting a refresh. Hiding the page cancels
its pending requests. Only visible achievement rows request badges, through the
existing artwork budgets. Comments load separately, so a failure there leaves the
rest of the page unchanged. The shared launch selector supplies the displayed ROM
path and checks for an existing file. Play calls the normal guarded launch path.

### Packaging

The repository-relative CLI contracts are `packaging/build_linux.py
--appimage-tool PATH --runtime PATH`, `packaging/build_windows.py`, and
`packaging/smoke.py EXECUTABLE`. Each exposes
`main(argv: Sequence[str] | None = None) -> int`. Build scripts use
`trophytracker.__version__` for artifact names.
Source and frozen launch both call `trophytracker.ui_shell.run`; the frozen
bootstrap inserts bundled resource roots and uses `resolve_paths(packaged=True)`
for startup data. Packaging tests verify manifest paths and helper notices
without running a bundler. Keep Linux and Windows vault backend imports
explicit in frozen manifests.

## Implemented foundation declarations

The following signatures and field declarations describe the foundation
boundary. `ImportStore.rom` accepts the field names
`console_id`, `digest`, `game_id`, `detected_at`, `last_launch`, `size`,
`mtime_ns`, and `manual` in its `present` set. The profile equivalent uses
the `ProfileStats` field names. Repository IDs are integers, times are `datetime` and paths are
`pathlib.Path`. All dataclasses are immutable and slotted. Use keyword arguments
for optional filters and history. Repository methods either complete normally
or raise a named application error.

### `trophytracker.domain`

```python
class MetadataKind(StrEnum):
    HASHES = 'hashes'
    MEDIAN = 'median_time'

class Outcome(StrEnum):
    VALUE = 'value'
    EMPTY = 'empty'
    FAILED = 'failed'

class GameType(StrEnum):
    RETAIL = 'Retail'
    HACK = 'Hack'
    HOMEBREW = 'Homebrew'
    DEMO = 'Demo'
    PROTOTYPE = 'Prototype'

class LibraryStatus(StrEnum):
    ALL = 'all'
    MATCHED = 'matched'
    UNMATCHED = 'unmatched'
    IN_PROGRESS = 'in_progress'
    MASTERED = 'mastered'

class Account:
    id: int
    username: str
    active: bool = False
    last_sync: datetime | None = None

class Credentials:
    account: Account
    key: str = field(repr=False)

class Console:
    id: int
    name: str
    icon: str | None = None

class Game:
    id: int
    console_id: int
    title: str
    icon: str | None = None
    has_achievements: bool = True
    genre: str | None = None
    median_seconds: int | None = None
    median_samples: int | None = None
    catalog_sync: datetime | None = None
    detail_sync: datetime | None = None
    game_type: GameType = GameType.RETAIL
    @property
    def url(self) -> str: ...

class MetadataFetch:
    game_id: int
    kind: MetadataKind
    outcome: Outcome
    checked_at: datetime

class Achievement:
    id: int
    game_id: int
    title: str
    description: str
    points: int
    badge: str | None = None

class Unlock:
    achievement_id: int
    earned_at: datetime | None
    hardcore: bool
    softcore_at: datetime | None = None
    hardcore_at: datetime | None = None

class ModeUnlock:
    unlocked: bool | None = None
    date: datetime | None = None

class DetailAchievement:
    id: int
    title: str | None
    description: str | None
    points: int | None
    badge: str | None
    hardcore: ModeUnlock = ModeUnlock()
    softcore: ModeUnlock = ModeUnlock()
    order: int | None = None
    def mode(self, hardcore: bool) -> ModeUnlock: ...

class GameDetail:
    achievements: tuple[DetailAchievement, ...]
    checked_at: datetime | None = None
    cover: str | None = None
    forum_topic: int | None = None

class Completion:
    game_id: int
    percentage: float
    award: str | None = None
    unlocked: int | None = None
    total: int | None = None
    synced_at: datetime | None = None
    @classmethod
    def from_counts(cls, game_id: int, unlocked: int | None, total: int | None, award: str | None=None, synced_at: datetime | None=None) -> 'Completion': ...

STATS_REVISION = 1
class ProfileStats:
    points: int = 0
    hardcore_points: int = 0
    true_points: int = 0
    games_beaten: int = 0
    games_mastered: int = 0
    average: float = 0.0
    synced_at: datetime | None = None
    avatar: str | None = None
    revision: int = STATS_REVISION
    def is_stale(self, now: datetime) -> bool: ...

class Award:
    name: str
    icon: str | None = None
    kind: str | None = None
    console_id: int | None = None
    awarded_at: datetime | None = None
    event: bool = False
    owned: bool = True
    progress: float | None = None

class Notification:
    kind: str
    game_id: int | None
    message: str
    created_at: datetime | None
    read: bool = False
    id: int | None = None

class Fingerprint:
    size: int
    mtime_ns: int

class RomFolder:
    id: int
    account_id: int | None
    path: Path
    console_id: int | None = None

class RomCopy:
    id: int
    account_id: int | None
    path: Path
    console_id: int
    digest: str | None = None
    game_id: int | None = None
    detected_at: datetime | None = None
    last_launch: datetime | None = None
    fingerprint: Fingerprint | None = None
    manual: bool = False

class EmulatorConfig:
    console_id: int
    executable: Path
    arguments: str | None = None
    core: Path | None = None
    flatpak_id: str | None = None
    installation: str | None = None

class PlaySession:
    id: int
    account_id: int
    game_id: int | None
    rom_id: int | None
    title: str
    console_id: int
    emulator: str
    started_at: datetime
    duration_seconds: int | None = None

class GameList:
    id: int
    account_id: int
    name: str
    blocked: bool
    created_at: datetime | None = None

class CatalogFilter:
    text: str = ''
    console_id: int | None = None
    game_type: GameType | None = None
    installed_only: bool = False
    list_id: int | None = None
    max_median_seconds: int | None = None
    explorer: bool = False
    console_ids: tuple[int, ...] = ()
    game_types: tuple[GameType, ...] = ()
    list_ids: tuple[int, ...] = ()

class CatalogRow:
    game: Game
    completion: Completion | None = None
    installed: bool = False

class LibraryEntry:
    title: str
    console_id: int
    copies: tuple[RomCopy, ...]
    game: Game | None = None
    completion: Completion | None = None

```

### `trophytracker.paths`

```python
class AppPaths:
    root: Path
    @property
    def database(self) -> Path: ...
    @property
    def backups(self) -> Path: ...
    @property
    def exports(self) -> Path: ...
    @property
    def log(self) -> Path: ...
    @property
    def crash_log(self) -> Path: ...
    def cache(self, name: str) -> Path: ...
    def local_cover(self, rom_id: int) -> Path: ...

def resolve_paths(*, packaged: bool | None=None, source_root: Path | None=None, environ: Mapping[str, str] | None=None, home: Path | None=None) -> AppPaths: ...
```

Source runs use `.local-data/` inside the project. Packaged runs use the
platform's per-user data directory with a `TrophyTracker` subdirectory.
The database and main log are `database/trophytracker.db` and
`logs/trophytracker.log`.

### `trophytracker.diagnostics`

```python
class Redactor:
    def __init__(self) -> None: ...
    def register(self, secret: str) -> None: ...
    def redact(self, message: str) -> str: ...

redactor = Redactor()
def configure_logging(paths: AppPaths, *, stream: TextIO | None=None) -> None: ...
def enable_native_crash_log(paths: AppPaths) -> None: ...
```

### `trophytracker.child_process`

```python
def child_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]: ...
def spawn_child(argv: Sequence[str | os.PathLike[str]], *,
                env: Mapping[str, str] | None = None, **options: Any) -> subprocess.Popen[Any]: ...
```

`child_environment` copies the parent or supplied environment and restores the
host library settings on frozen Linux. `spawn_child` uses that environment by
default. Pass an explicit `env` if the caller already prepared a child
environment. Other keyword options, such as pipe configuration, are forwarded
to `Popen`. Use an argv sequence and leave shell evaluation disabled. On
frozen Windows the helper holds a process-wide lock while resetting the DLL
directory, spawning, and restoring the PyInstaller bundle directory, including
when process creation fails. Do any waiting or cancellation after spawn returns.
See [PyInstaller's external program guidance](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#launching-external-programs-from-the-frozen-application).

### `trophytracker.database`

```python
def timestamp(value: datetime | None) -> str | None: ...
def read_time(value: str | None) -> datetime | None: ...
def verify_snapshot(connection: sqlite3.Connection) -> None: ...
def write_snapshot(source: sqlite3.Connection, destination: Path) -> Path: ...
def automatic_backup(source: sqlite3.Connection, directory: Path) -> Path: ...
class Database:
    def __init__(self, path: Path) -> None: ...
    def initialize(self) -> None: ...
    @property
    def in_transaction(self) -> bool: ...
    def transaction(self, *, write: bool=False) -> AbstractContextManager[sqlite3.Connection]: ...
    def compact(self) -> None: ...

```

### `trophytracker.accounts`

```python
VAULT_SERVICE = 'TrophyTracker'
IMPORTED_VAULT_SERVICE = VAULT_SERVICE
class Vault(Protocol):
    def get(self, service: str, username: str) -> str | None: ...
    def set(self, service: str, username: str, key: str) -> None: ...
    def delete(self, service: str, username: str) -> None: ...

class KeyringVault:
    def get(self, service: str, username: str) -> str | None: ...
    def set(self, service: str, username: str, key: str) -> None: ...
    def delete(self, service: str, username: str) -> None: ...

class Accounts:
    def __init__(self, db: Database, vault: Vault, paths: AppPaths, *, clock: Callable[[], datetime]=lambda: datetime.now(UTC)) -> None: ...
    def all(self) -> tuple[Account, ...]: ...
    def active(self) -> Account | None: ...
    def get(self, account_id: int) -> Account: ...
    def credentials(self, account_id: int) -> Credentials: ...
    def save(self, username: str, key: str, *, activate: bool=False) -> Account: ...
    def activate(self, account_id: int) -> Account: ...
    def sign_out(self) -> None: ...
    def removal_counts(self, account_id: int) -> dict[str, int]: ...
    def remove(self, account_id: int) -> None: ...
    def reconcile(self) -> int: ...

```

### `trophytracker.preferences`

```python
class Preferences:
    def __init__(self, db: Database) -> None: ...
    def text(self, key: str, default: str, *, account_id: int | None=None) -> str: ...
    def boolean(self, key: str, default: bool, *, account_id: int | None=None) -> bool: ...
    def integer(self, key: str, default: int, *, account_id: int | None=None) -> int: ...
    def set(self, key: str, value: str | int | bool, *, account_id: int | None=None) -> None: ...

```

### `trophytracker.catalog`

```python
def classify_title(title: str) -> GameType: ...
class Catalog:
    def __init__(self, db: Database) -> None: ...
    def save_consoles(self, consoles: Iterable[Console]) -> None: ...
    def consoles(self) -> tuple[Console, ...]: ...
    def configurable_consoles(self) -> tuple[Console, ...]: ...
    def console_name(self, console_id: int, fallback: str | None = None) -> str: ...
    def save_registry(self, consoles: tuple[Console, ...]) -> None: ...
    def registry_ids(self) -> tuple[int, ...]: ...
    def save_console_list(self, console_id: int, entries: tuple[tuple[Game, tuple[str, ...]], ...],
                          checked_at: datetime) -> None: ...
    def console_list_fetched_at(self, console_id: int) -> datetime | None: ...
    def list_coverage(self) -> frozenset[int]: ...
    def system_console_ids(self, account_id: int) -> tuple[int, ...]: ...
    def save_games(self, games: Iterable[Game]) -> None: ...
    def game(self, game_id: int) -> Game | None: ...
    def search(self, account_id: int | None, criteria: CatalogFilter=CatalogFilter(), *, limit: int | None=None, offset: int=0) -> tuple[CatalogRow, ...]: ...
    def total(self) -> int: ...
    def events(self, account_id: int | None) -> tuple[CatalogRow, ...]: ...
    def save_achievements(self, game_id: int, definitions: Iterable[Achievement]) -> None: ...
    def achievements(self, game_id: int) -> tuple[Achievement, ...]: ...
    def hashes(self, game_id: int) -> tuple[str, ...]: ...
    def hash_matches(self, digest: str) -> tuple[Game, ...]: ...
    def replace_hashes(self, game_id: int, hashes: Iterable[str], checked_at: datetime | None) -> None: ...
    def record_median(self, game_id: int, seconds: int | None, samples: int | None, checked_at: datetime) -> None: ...
    def record_failure(self, game_id: int, kind: MetadataKind, checked_at: datetime) -> None: ...
    def metadata_fetch(self, game_id: int, kind: MetadataKind) -> MetadataFetch | None: ...
    def backfill_queue(self, account_id: int, kind: MetadataKind, now: datetime, *, force: bool=False) -> tuple[int, ...]: ...
    def missing_hash_consoles(self, account_id: int) -> tuple[int, ...]: ...

```

`list_coverage` names the consoles whose game list was fetched, so that a
partial catalog is never shown as complete. `console_names.py` holds the
console names known offline; names from RetroAchievements take precedence.

### `trophytracker.systems`

```python
class SystemConfiguration:
    console: Console
    emulator: EmulatorConfig | None
    folders: tuple[RomFolder, ...]
    has_game_list: bool = False

class SystemsSnapshot:
    consoles: tuple[Console, ...]
    systems: dict[int, SystemConfiguration]
    unassigned: tuple[RomFolder, ...]
    counts: dict[Path, int]

def read_systems(foundation: Foundation, account_id: int | None, token: Cancellation, *,
                 count_roms: bool = False) -> SystemsSnapshot: ...
def save_system(foundation: Foundation, account_id: int | None, console_id: int,
                emulator: EmulatorConfig | None, original: SystemConfiguration | None,
                paths: tuple[Path, ...], token: Cancellation) -> tuple[RomFolder, ...]: ...
```

A system joins a console's shared emulator with the displayed account's ROM
folders. `save_system` stores both parts in one transaction and returns the
newly assigned folders.

### `trophytracker.lists`

```python
class Lists:
    def __init__(self, db: Database) -> None: ...
    def blocked(self, account_id: int) -> GameList: ...
    def definitions(self, account_id: int | None) -> tuple[GameList, ...]: ...
    def create(self, account_id: int, name: str, *, created_at: datetime | None=None) -> GameList: ...
    def rename(self, account_id: int, list_id: int, name: str) -> GameList: ...
    def delete(self, account_id: int, list_id: int) -> None: ...
    def add(self, account_id: int, list_id: int, game_id: int, *, added_at: datetime | None=None) -> None: ...
    def remove(self, account_id: int, list_id: int, game_id: int) -> None: ...
    def games(self, account_id: int, list_id: int) -> tuple[CatalogRow, ...]: ...
    def memberships(self, account_id: int, game_id: int) -> tuple[int, ...]: ...

```

### `trophytracker.progress`

```python
class Progress:
    def __init__(self, db: Database) -> None: ...
    def profile(self, account_id: int) -> ProfileStats | None: ...
    def awards(self, account_id: int, *, event: bool | None=None) -> tuple[Award, ...]: ...
    def completion(self, account_id: int, game_id: int) -> Completion | None: ...
    def save_completions(self, account_id: int, completions: Iterable[Completion]) -> None: ...
    def save_profile(self, account_id: int, stats: ProfileStats, completions: Iterable[Completion], awards: Iterable[Award]) -> None: ...
    def unlocks(self, account_id: int, game_id: int) -> tuple[Unlock, ...]: ...
    def save_unlocks(self, account_id: int, unlocks: Iterable[Unlock]) -> None: ...
    def game_detail(self, account_id: int, game_id: int) -> GameDetail | None: ...
    def save_game_detail(self, account_id: int, game_id: int, detail: GameDetail) -> None: ...
    def finish_event_discovery(self, account_id: int, discovered: Iterable[int], now: datetime) -> int: ...
    def save_notice(self, account_id: int, notice: Notification) -> None: ...
    def notices(self, account_id: int, *, kind: str | None=None, unread_only: bool=False) -> tuple[Notification, ...]: ...
    def mark_read(self, account_id: int, *, kind: str | None=None) -> None: ...

```

### `trophytracker.roms`

```python
def normalize_path(path: Path) -> Path: ...
def rom_title(path: Path) -> str: ...
class Roms:
    def __init__(self, db: Database, paths: AppPaths) -> None: ...
    def folders(self, account_id: int) -> tuple[RomFolder, ...]: ...
    def save_folder(self, account_id: int | None, path: Path, console_id: int | None=None) -> RomFolder: ...
    def remove_folder(self, account_id: int, folder_id: int) -> None: ...
    def copies(self, account_id: int, *, game_id: int | None=None) -> tuple[RomCopy, ...]: ...
    def copy(self, account_id: int, rom_id: int) -> RomCopy: ...
    def by_path(self, account_id: int, path: Path) -> RomCopy | None: ...
    def save_scan(self, account_id: int, path: Path, console_id: int, digest: str | None, fingerprint: Fingerprint, detected_at: datetime, game_id: int | None, *, verification: bool=False) -> RomCopy: ...
    def set_match(self, account_id: int, rom_id: int, game_id: int | None, *, manual: bool) -> RomCopy: ...
    def rematch_unmatched(self, account_id: int, rom_id: int, digest: str, game_id: int) -> bool: ...
    def record_launch(self, account_id: int, rom_id: int, launched_at: datetime) -> None: ...
    def forget_copy(self, account_id: int, rom_id: int) -> bool: ...
    def forget_game(self, account_id: int, game_id: int) -> int: ...
    def entries(self, account_id: int | None, *, text: str='', console_id: int | None=None, status: LibraryStatus=LibraryStatus.ALL) -> tuple[LibraryEntry, ...]: ...
    def continue_playing(self, account_id: int, limit: int) -> tuple[LibraryEntry, ...]: ...

```

Creating a scan root through `Roms.save_folder` requires a console. Omitting
the console for an existing root retains its settings. Import roots with no
console through `ImportStore.folder`. When `save_scan` updates an existing
copy, it retains its console, detection time, launch time and manual match.
Both forget methods remove index records only.

### `trophytracker.sessions`

```python
class Sessions:
    def __init__(self, db: Database) -> None: ...
    def start(self, account_id: int, game_id: int | None, rom_id: int | None, title: str,
              console_id: int, emulator: str, started_at: datetime) -> PlaySession: ...
    def finish(self, session: PlaySession, duration_seconds: int | None) -> PlaySession | None: ...
    def for_account(self, account_id: int, start: datetime | None = None,
                    end: datetime | None = None) -> tuple[PlaySession, ...]: ...

```

`start` writes a session row with an unknown duration and stores the start time
in UTC. `finish` records the observed nonnegative duration only once; it is
idempotent and returns `None` when that session no longer exists, as after
account removal or a restored backup, even if its ID was reused. `for_account` returns sessions newest first and treats `start`
as inclusive and `end` as exclusive. Deleting an account cascades its sessions;
deleting a game or ROM keeps the session by nulling its foreign keys while the
stored title and console remain. Account removal counts include `sessions`.

### `trophytracker.emulators`

```python
class Emulators:
    def __init__(self, db: Database) -> None: ...
    def all(self) -> tuple[EmulatorConfig, ...]: ...
    def get(self, console_id: int) -> EmulatorConfig | None: ...
    def save(self, config: EmulatorConfig) -> None: ...
    def remove(self, console_id: int) -> None: ...

```

### `trophytracker.jobs`

```python
class Cancellation:
    def __init__(self, report_wait: Callable[[str | None], None] | None = None) -> None: ...
    def cancel(self) -> None: ...
    @property
    def cancelled(self) -> bool: ...
    def check(self) -> None: ...
    def wait(self, seconds: float) -> None: ...
    def wait_with_status(self, seconds: float, message: str) -> None: ...

class JobState(StrEnum):
    RUNNING = 'running'
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'
    CANCELLED = 'cancelled'

class JobProgress:
    phase: str
    completed: int = 0
    total: int | None = None
    detail: str | None = None

class JobSnapshot:
    id: int
    name: str
    account_id: int | None
    state: JobState
    progress: JobProgress | None = None
    error: str | None = None

class JobContext:
    account_id: int | None
    token: Cancellation
    report: Callable[[JobProgress], None]

class JobHandle(Generic[T]):
    def __init__(self, job_id: int, token: Cancellation) -> None: ...
    def cancel(self) -> None: ...
    def done(self) -> bool: ...
    def result(self, timeout: float | None=None) -> T: ...

class Jobs:
    def __init__(self) -> None: ...
    def active(self) -> JobSnapshot | None: ...
    def updates(self) -> tuple[JobSnapshot, ...]: ...
    def start[T](self, name: str, account_id: int | None, work: Callable[[JobContext], T]) -> JobHandle[T]: ...
    def shutdown(self) -> None: ...
    def wait_idle(self, timeout: float | None=None) -> bool: ...

```

### `trophytracker.maintenance`

```python
class DatabaseMaintenance:
    def __init__(self, database: Database) -> None: ...
    def backup(self, destination: Path | None=None) -> Path: ...
    def scrub_export_snapshot(self, path: Path) -> None: ...

```

### `trophytracker.import_store`

```python
class ImportStore:
    def __init__(self, db: Database) -> None: ...
    def merge(self) -> AbstractContextManager[None]: ...
    def account(self, username: str, key: str, active: bool, last_sync: datetime | None) -> int: ...
    def rom(self, record: RomCopy, *, present: frozenset[str]) -> RomCopy: ...
    def folder(self, account_id: int | None, path: Path, console_id: int | None) -> int: ...
    def preference(self, account_id: int, key: str, value: str | None) -> None: ...
    def metadata(self, record: MetadataFetch) -> None: ...
    def notification(self, account_id: int, record: Notification) -> None: ...
    def hashes(self, game_id: int, digests: Iterable[str]) -> None: ...
    def profile(self, account_id: int, stats: ProfileStats, *, present: frozenset[str]) -> None: ...
    def award(self, account_id: int, award: Award) -> None: ...

```

### `trophytracker.foundation`

```python
class Foundation:
    paths: AppPaths
    database: Database
    accounts: Accounts
    preferences: Preferences
    lists: Lists
    catalog: Catalog
    progress: Progress
    roms: Roms
    emulators: Emulators
    maintenance: DatabaseMaintenance
    jobs: Jobs
    import_store: ImportStore
    sessions: Sessions

def open_foundation(paths: AppPaths, *, vault: Vault | None=None) -> Foundation: ...
```
