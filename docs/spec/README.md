# Specification

- [sync.md](sync.md): RetroAchievements API, sync, activity (SYNC)
- [lib.md](lib.md): ROM library, hashing, artwork, emulators (LIB)
- [gui.md](gui.md): interface (GUI-*)
- [data.md](data.md): persistence, accounts, backup, legacy import (DATA)

`ERRATA.md`, when present, overrides these files. The answers below resolve
their open questions and also take precedence. They are defaults chosen by the
coordinator; the maintainer can change them.

## Answers to open questions

**Sync.** Treat server quotas as unknown; rely on pacing and `Retry-After`.
The first event discovery sets a silent baseline. Events found by an
interrupted run stay eligible for a notice. Replace the local awards with the
latest visible set after a complete successful response. Average completion
uses the per-game percentage of started games, excluding events. Unknown award
kinds are stored as received and count as no known award; malformed timestamps
become unknown; clamp contradictory counts to the total.

**Library.** Recognize `.gcz` and `.gcm`. Launch the most recently played
existing copy, then the first existing path in name order. If one hash belongs
to several games, prefer the file's console; if still ambiguous leave it
unmatched and let the user choose. Rescanning never drops a manual match unless
the contents changed. Support CISO v1 only and report damaged images as
unreadable. Restore the system library search path for child processes on both
platforms. Cap the artwork disk cache at 512 MiB with least-recently-used
eviction; never evict user-picked covers.

**Interface.** Keep the full sidebar at 1024×720. "Scan a file" opens console
choice and file picker directly. Lists shows an explicit no-account message
with a way to Settings. Unknown progress reads the same everywhere. Game detail
refreshes when older than 10 minutes and always keeps cached data. Cards use the
combined count. Window geometry is global, not per account. An update notice is
dismissed per version, globally. Removing an emulator configuration asks for
confirmation. Close-to-tray and its setting belong to the tray milestone.

**Data.** Replacing a credential preserves the last sync time. Export contains
the database only. Legacy import keeps memberships of old stock lists as
ordinary user lists. Provide import as a service with a small Settings dialog.
Restore is available from Settings. Reject a legacy source with ambiguous
duplicate usernames.
