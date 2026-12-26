# Errata

These corrections override the specification documents.

- **GUI-ACCT-4**: Selecting a saved account from the sidebar opens Home. Selecting Display Selected Account in Settings keeps Settings open. A successful account change closes open details, clears and collapses Home’s catalog search, and leaves window geometry unchanged. A failed selection shows a warning and preserves the displayed account.
- **GUI-ACCT-7 / GUI-HOME-17**: Account-specific background results belong to the account that started the operation. Record new-event notifications for that account if it still exists, and update Home’s unread count only when that account is displayed.
- **GUI-STATE-4**: Catalog and profile synchronization, Library scans and verification, and catalog hash fetching share one job slot. Navigation does not stop the job. Show progress and any available cancellation control in the view that owns the operation.
- **GUI-HOME-2 / GUI-LIB-8**: When Home or Library checks for missing ROMs, retain entries under configured folders that are currently unreachable. Remove a missing entry when its configured folder is reachable. Check individually added files outside configured folders directly. These checks remove index records only.
- **GUI-HOME-8**: Continue Playing shows up to 50 entries drawn from installed, unblocked games with achievement sets and from unmatched ROMs. Include eligible games whose progress is unavailable. For a game with multiple local copies, use its most recent recorded launch.
- **GUI-HOME-13**: While Home is visible, schedule periodic Recent Activity refreshes at a three-minute base interval. The visibility-triggered refresh checks whether a fetch is due, while a full Home refresh can request one sooner. Suppress duplicate in-flight requests for the same account. Show cards as they arrive on a cold load and keep cached cards visible during background refreshes.
- **GUI-HOME-14**: Use the displayed account’s running local launch unless RetroAchievements reports activity within the last ten minutes that is at least as recent as that launch. In the absence of a running local launch, use RetroAchievements activity from the same ten-minute window. For an active unmatched local ROM, prompt the user to match it to a catalog game to track achievements.
- **GUI-EXP-8**: Sync Everything runs Catalog, Profile, and Events in that order and shows progress for the current phase. Sync ROM Hashes starts a hash-only run on No, the default, and includes achievement definitions and median times on Yes. A subsequent run resumes eligible work. On completion, report how many games received hashes in that run and state that previously unmatched ROMs were rechecked.
- **GUI-LIB-2**: Enable Remove folder and Scan this folder only when a configured folder is selected. Allow Scan a ROM file without a folder selection and require the user to select a console before picking the file.
- **GUI-LIB-7**: In progress includes matched, non-mastered games with more than zero unlocks and fewer unlocks than the known total. When counts are unavailable, use completion strictly between 0% and 100%. Exclude games with unknown progress.
- **GUI-LIB-9**: Display an adaptive cover grid with a target minimum card width of 200 px and at least two columns. At the reference window widths of 1024 px and 1240 px, show three and four columns respectively. Keep column layout stable while scrolling and provide a Play action within each card.
- **GUI-LIB-14**: Remove from Library removes every indexed copy represented by a matched game card, or the single indexed file represented by an unmatched card. Leave all ROM files on disk and refresh Library.
- **GUI-LIB-16**: Use automatic match rehashes only the manually matched copies represented by the card and resolves their matches again. If an unresolved copy needs catalog hashes, the follow-up fetch can run even if the console has already had an automatic fetch in the current session.
- **GUI-LIB-20**: Show a matched Library card only when the displayed account has an indexed copy of an achievement-enabled game outside its Blocked list. Beaten and mastered games remain eligible. Show unmatched files separately. Scanning leaves files in place.
- **GUI-LIB-1**: Count the individual files represented by eligible Library entries before applying the search, status, or system filters. Multiple indexed copies represented by one game card each contribute to the count.
- **GUI-WIN-4**: On close, save window state, disable interaction, and request cancellation. Keep the interface responsive while waiting and close when background work stops or five seconds elapse, whichever occurs first. Discard late updates and show no shutdown error dialog.
- **PLAN-X-1**: The restyled catalog explorer retains its table, filters, reset, result count, metadata, list and Block actions, keyboard selection, sorting, exclusions as changed by PLAN-CAT-1, artwork limits, and return-state behavior.
- **DATA-1**: Keep structured application records in a shared local database and scope personal records by account. Store vault-backed credentials in the operating-system credential vault. Keep artwork, user-chosen covers, and logs in separate local files.
- **DATA-7 / DATA-9**: On folder rescan, skip an indexed file when its recorded size and modification time both match. If either is missing or differs, recompute the hash and update those observations in place, preserving the console, detection time, last launch time, and any manual match. Verify hashes rereads every available indexed file regardless of its recorded size and modification time.
- **DATA-23**: Preserve user-chosen covers as local user data. Removing an indexed ROM leaves its stored cover file in place. Account removal attempts to clear user-chosen covers for the ROMs still indexed to that account.
- **DATA-35**: Require confirmation and default to Cancel. If any counted categories contain data, list their nonzero counts and explain that removal is irreversible and leaves ROM files untouched. If every counted category is empty, say the account has no stored data yet.
- **DATA-38**: Record pending credential removal when the saved account is removed. Attempt vault cleanup after removal commits. Retain a failed deletion for retry at a subsequent startup or account removal.
- **DATA-50**: Each account has one built-in Blocked list, created when needed. The desktop Lists page disables Rename and Delete for that list. Its blocking behavior follows its built-in identity regardless of the name stored in legacy data.
- **DATA-82**: Reject a database with a newer format before applying upgrades and close the failed connection. Treat an unversioned database as an upgrade candidate, back it up if it contains an existing layout, and stop if the upgrade fails. Opening a database can change its journaling configuration before format validation.
- **LIB-02**: Adding a scan root requires choosing its console. Roots without a console can exist through legacy import; they apply to any console and rely on detection.
- **LIB-15**: RVZ, WIA and GCZ files never receive a whole-container MD5, whatever console is selected. A missing or failed Dolphin path leaves the digest empty.
- **LIB-30**: Choose the likely catalog game for artwork among locally available achievement-enabled games of the same console, excluding events, subsets and games without achievements, with a 0.45 title-similarity cutoff.
- **DATA locations and vault (overrides every conflicting path or name in data.md)**: The new application never shares storage with the earlier one. Packaged Linux data root: `$XDG_DATA_HOME/TrophyTracker`, else `~/.local/share/TrophyTracker`. Packaged Windows: `%LOCALAPPDATA%\TrophyTracker`. Source runs: `.local-data/` in the project root (git-ignored). Database `trophytracker.db`, log `trophytracker.log`, credential vault service `TrophyTracker`. The names `Retrocheevos`, `.retrocheevos`, `retrocheevos.db` and the old vault service are used only by the legacy importer, strictly read-only: it must not write, migrate, rename or delete old files or old vault entries.

## PLAN-GAME-4: unlocked achievements first, locked badges in grey

Requested by the project owner on 2026-12-23. In a game's achievement list,
achievements unlocked in the selected mode come first and the others follow.
The chosen sorting applies inside each group. Unlocked rows show the badge in
colour; locked rows show the same badge in greyscale. Switching mode updates
both order and badges. An unknown state is grouped with the locked rows and is
also grey, while its text keeps saying that the state is unavailable. The state
text stays, so colour is never the only signal.

## PLAN-GAME-2 and PLAN-ACH-4: a hardcore unlock also counts in softcore

On RetroAchievements, unlocking an achievement in hardcore also unlocks it in
softcore. In Softcore mode such an achievement is unlocked: it counts, comes
first and has a coloured badge. This does not add the two modes together. A
softcore date is shown only when the general date is earlier than the hardcore
date; otherwise the softcore text says it was unlocked with hardcore, without
a separate date. Observed with a real account on 2026-12-23: every hardcore
unlock was stored with an unavailable softcore state.

## GUI-SET-4 and LIB-44: installed RetroArch cores are offered

Added on 2026-12-23 after the project owner had to locate a core by hand.

- When the selected executable is RetroArch, native or Flatpak, the Core field
  offers the cores installed for that RetroArch that serve the selected
  console. Typing, pasting and browsing for any other path keep working.
- Locate cores with `libretro_directory` and `libretro_info_path` in that
  RetroArch's `retroarch.cfg`, expanding `~`. Otherwise use the usual folders:
  `~/.var/app/org.libretro.RetroArch/config/retroarch/{cores,info}` for
  Flatpak, `~/.config/retroarch/{cores,info}` for native Linux, and `cores` and
  `info` beside `retroarch.exe` on Windows. EmuDeck on Linux uses the Flatpak
  folders. Reading is offline and read-only.
- Match a core to a console with its `.info` file: `database` holds
  `|`-separated names such as `Nintendo - Super Nintendo Entertainment System`.
  Show `corename`. A core without a readable `.info` file is not suggested, and
  the interface says that Browse can still select it.
- When the Core field is empty, preselect the only match, or a well-known
  default if several match: Snes9x for SNES/Super Famicom. Never replace a
  saved or typed core. With several matches and no default, ask the user.
- Browse for a core opens in that cores folder when it exists.
- If no core matches, say so and point to RetroArch's own core downloader.
  TrophyTracker does not download cores.

## LIB-41, LIB-44 and GUI-SET-5: EmuDeck launchers

EmuDeck installs one launcher script per emulator. Each forwards its arguments
to the emulator and synchronizes saves with the cloud when the user has set
that up. Starting the emulator directly skips the synchronization. Observed on
Linux on 2026-12-23.

- On Linux, find the launchers folder from `emulationPath` in EmuDeck's
  `settings.sh` (`~/.config/EmuDeck/settings.sh` or `~/emudeck/settings.sh`),
  then `<emulationPath>/tools/launchers`; otherwise try `~/Emulation`. Values
  may be quoted and start with `$HOME` or `~`. Parse the file as text; never
  source or execute it or any script during discovery, and never log its
  contents, which can include credentials.
- In that folder only, an executable `.sh` file whose stem matches a known
  emulator is a candidate. Known names include `retroarch.sh`,
  `dolphin-emu.sh`, `duckstation.sh` and `pcsx2-qt.sh`.
- Find lists the launcher beside the direct installation, labelled as the
  EmuDeck launcher, and explains that it keeps EmuDeck's cloud saves working
  when they are enabled and can take longer to start. When EmuDeck's settings
  contain `cloud_sync_status=true`, the launcher is listed first and marked as
  recommended. Read no other setting. Existing configurations are never
  changed automatically.
- A launcher is configured as a native executable without a Flatpak identity.
  RetroArch's launcher needs a core, passed as `-L`, core and ROM, and gets the
  same installed-core suggestions, using the Flatpak folders. Switching between
  RetroArch and its launcher keeps the chosen core.
- The launcher's process lives as long as the game, so the running session is
  tracked as for any native emulator.
- **SYNC-03 / SYNC-04**: Replaced by PLAN-NET-2 in the interface specification. The server's wait is not capped at 120 seconds. The 1, 2 and 4 second retries remain when the server gives no wait time.
- **SYNC-20 / GUI-EXP-8**: Replaced by PLAN-NET-3. The combined action is named Sync Profile, Systems and Events, and fetching every console is a separate action.
- **SYNC-35 / SYNC-36**: Replaced by PLAN-NET-4. Progress is not requested for every event.
- **GUI-HOME-1 / GUI-HOME-2**: The control named Sync now is named Sync Profile.
- **GUI-SET-1 / GUI-SET-4 / GUI-SET-6**: Replaced by PLAN-SYS-1 to PLAN-SYS-4.
- **LIB-19**: A Dolphin conversion always uses application cache space on disk, never `XDG_RUNTIME_DIR`, because a converted disc can be larger than a memory-backed directory.
- **LIB-14**: On Windows, RAHasher receives a short 8.3 name or a temporary copy when the ROM path has characters outside the ANSI code page. A CUE, GDI or M3U is never copied, because it names other files beside it. Time while the computer sleeps does not count towards the 600-second timeout.
- **LIB-18**: On Windows, `DolphinTool.exe` is also accepted, from `PATH` or from the folder of the emulator configured for GameCube or Wii.
- **LIB-39**: On Windows, the common-location search leaves out `PATH` folders inside the Windows folder.
