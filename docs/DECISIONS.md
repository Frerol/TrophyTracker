# Implementation decisions

- The native database uses its own schema and a native format sentinel. Native
  versions 26 to 28 are the initial migration chain, with 28 current. Fresh
  creation applies the chain in one transaction and upgrades apply one
  transaction per version, following a verified backup. Historical layouts from
  the existing application enter through the read-only import flow. A file
  without the native sentinel must never be migrated in place. If the historical
  file occupies the default database path, the import workflow needs a separate
  native target and must preserve the source in place.
- Window geometry and dismissed release version are global per the specification
  README. Library and Continue Playing cover sizes are account-scoped.
  Historical account preferences remain available to export. An imported
  active account can seed missing global window and update values.
- Standard credentials use the prescribed `Retrocheevos` service. The import
  contract requires read-only access to that same service on the source system.
  A newly imported username is isolated under `TrophyTracker.Imported` for
  later native vault operations on that profile. Preserve that isolation on
  removal and re-add. Existing target accounts retain their credential binding
  and key during import. Local backups can contain fallback credentials.
- Usernames preserve case and use exact identity. List names use Unicode casefold
  after trimming. A Blocked list has a stable identity independent of its name.
  The service supports renaming it under DATA-50. The baseline Lists toolbar
  disables that action per GUI-LST-2. If a custom list already uses the default
  name during recovery, choose the first available numbered Blocked name.
- Scans preserve manual matches unless two known digests prove the content
  changed, following the specification README. Explicit verification preserves
  manual matches under LIB-22 even when it discovers a different digest.
  Returning to automatic is an explicit edit. Absolute ROM paths are normalized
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
- Catalog match and search are disk-backed. Explorer and Library share
  `Progress unavailable` for unknown progress and use combined counts on
  baseline cards. Explicit single-file scan goes straight to the console and
  file picker. The full sidebar stays at minimum size. Close-to-tray and its
  preference belong to the tray milestone. Emulator removal requires
  confirmation. Planned game detail uses cached values and refreshes once
  ten minutes old.
