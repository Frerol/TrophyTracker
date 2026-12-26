# Roadmap

Behavior is defined in [the specification](spec/README.md). This file owns
order and status.

Linux is released first. Windows follows once it is validated on a real
machine, and the Android companion starts only after desktop 1.0.

## 1. Desktop 0.1 beta, Linux — in progress

**Done when** the AppImage is published and every item below is checked.

**Built**

- [x] Foundation, sync, library, artwork, emulators, interface
- [x] Legacy import, checked against a copy of a real database (2026-12-23)
- [x] Game and achievement detail screens
- [x] License: GPL-3.0-or-later

**Features**, specified in [section 16](spec/gui.md)

- [ ] Show finished games in the catalog (PLAN-CAT-1)
- [ ] Mark missable, progression and win condition achievements (PLAN-TYPE-1)
- [ ] Sort the library by title, progress or last launched (PLAN-SORT-1)

**Settings**, also in section 16

- [x] Systems: emulator and ROM folders in one place, with readable console
  names (PLAN-SYS-1 to PLAN-SYS-5)
- [x] Accounts, Sync and Backup sections (PLAN-SYS-6)

**New look**, from the [supplied design](design/README.md)

- [x] Shared components, sidebar and Home (PLAN-LOOK-2 and PLAN-LOOK-3)
- [x] Settings with console icons (PLAN-LOOK-6 and PLAN-LOOK-7)
- [x] Library, game and achievement screens (PLAN-LOOK-4 and PLAN-LOOK-5)
- [x] Read comments in the game and achievement screens (PLAN-COMMENT-1)
- [ ] The remaining screens, such as Lists and the catalog (PLAN-LOOK-1)
- [ ] Shared messages for errors and empty screens (PLAN-LOOK-8): in use on Home,
  Settings, Library and the game and achievement screens
- [ ] First-run setup (PLAN-LOOK-9)
- [x] Record play sessions (PLAN-SESSION-1)

**Safety and service use**, also in section 16

- [x] Tell the user when an API key is not in the system vault (PLAN-SAFE-1)
- [x] Save a safety copy before a restore (PLAN-SAFE-2) and state what a backup
  covers (PLAN-SAFE-3)
- [x] Restore a backup when the current database is damaged (PLAN-SAFE-5)
- [x] Fetch followed-user activity only on request (PLAN-NET-1)
- [x] Respect the full wait time RetroAchievements asks for (PLAN-NET-2)
- [x] Fetch game lists by console (PLAN-NET-3) and event progress on demand
  (PLAN-NET-4)

**Build and packaging**

- [x] CI: run the tests on Linux and Windows for every push
- [ ] Include `LICENSE` in the AppImage and Windows packages
- [ ] Linux AppImage
- [ ] Test the AppImage on a clean system of a second distribution: first start,
  bundled tools, notices and assets, keyboard use, and display scaling

**Real use, with the AppImage and a real account**

A first round from source on 2026-12-25, on Linux with a real account, passed:
sync, comparison with the website, scanning and launching one SNES game through
an EmuDeck RetroArch launcher and one Wii game through Dolphin, use without a
connection, and creating a backup. Later that day one GameCube game through
Dolphin, the new Home and Settings, and the recording of play sessions, with
correct durations, passed too. Restoring a backup, native and Flatpak RetroArch
and a larger library are still untested. The items below
are checked once they pass with the AppImage.

- [ ] Sync the profile and the catalog
- [ ] Scan a real library and record how many ROMs stay unmatched, and why
- [ ] Launch games through native RetroArch, a Flatpak and an EmuDeck launcher
- [ ] Use previously loaded data without a connection
- [ ] Back up and restore
- [ ] One week of regular use without data loss, crashes or a blocking bug

**Release**

- [ ] Update notice: connect the existing notice strip to GitHub releases
- [ ] Issue template that warns against sharing the web API key
- [ ] Version number, changelog and checksums
- [ ] New README screenshots of Library and a game, after their new look
- [ ] Publish 0.1 beta and update the README with the download

## 2. Desktop 0.2, Windows — planned

A first validation from source on 2026-12-25, on Windows 11, covered the
credential vault, scanning, hashing, launching, display scaling, backup and
restore. The problems it found are fixed. The maintainer then tried profile sync,
Find and launching a game with a real account and emulator. See the
[validation log](WINDOWS-VALIDATION.md). The validation item below is checked once
it passes with the Windows build.

- [x] First validation from source, with its problems fixed
- [ ] Match a real RVZ, WIA or GCZ disc through `DolphinTool.exe`
- [ ] Windows build
- [ ] Validation on a real Windows machine: credential vault, scan and hashing,
  launching games, display scaling, backup and restore
- [ ] Publish for Windows and Linux, and update the README

## 3. Desktop 1.0 — planned

In this order. The requirements are in sections 15 and 16 of the
[interface specification](spec/gui.md).

1. What remains of PLAN-SET, with covers in the full backup (PLAN-SAFE-4)
2. Lists redesign (PLAN-LISTS), with the Want to Play import (PLAN-WANT-1)
3. Choosing which copy to launch (PLAN-COPY-1) and multi-disc playlists
   (PLAN-DISC-1)
4. ROM help: why a file is not recognized (PLAN-WHY-1) and moving a ROM folder
   (PLAN-MOVE-1)
5. Achievement help: rarity (PLAN-RARE-1), pinned goals and notes (PLAN-NOTE-1)
6. Own recent unlocks (PLAN-UNLOCK-1) with the Achievements screen
   (PLAN-ACHV-1), and the Almost there filter (PLAN-NEAR-1)
7. Sessions (PLAN-SESSION-2), Statistics (PLAN-STATS-1) and search everywhere
   (PLAN-SEARCH-1)
8. What to play now (PLAN-PICK-1)
9. Remaining screen states and accessibility review (PLAN-X)

**Done when** these are released on both platforms and two weeks of regular use
pass without data loss, crashes or a blocking bug.

If 1.0 grows too large, postpone multi-disc playlists and What to play now
first.

**After 1.0**

- Achievement set changes (PLAN-DIFF-1)
- Duplicate ROM report (PLAN-DUP-1)
- Controller mode (PLAN-PAD-1)
- Tray mode (PLAN-TRAY), last because it depends on investigating how to detect
  running emulators and read their logs

## 4. Android companion — planned, blocked by desktop 1.0

**Starts only when desktop 1.0 is released.** The one exception is step 1 below,
which can happen now because the answer may also affect the desktop app.

**Purpose:** consult RetroAchievements progress on a phone, mainly "what is
missing in this game" while playing elsewhere. Unofficial, free and without ads,
published on Google Play.

**First version**

- Sign in with username and web API key, stored securely on the device only
- Home: points, recent games and recent unlocks
- Played games with search and progress filters
- Achievements per game: all, unlocked and missing; hardcore and softcore apart
- Previously loaded data available offline

**Out of scope:** emulators, ROM scanning, hashing, launching games, a server of
our own, and syncing data with the desktop app. A home-screen widget is a
candidate for the second version.

**Proposed direction:** native Kotlin and Compose in a separate repository,
reusing the functional specification rather than desktop code. Confirm it with
the prototype.

**Steps**

1. Ask RetroAchievements about third-party apps, API use and naming.
2. Prototype: sign-in, recent games and one game's achievements. Use it for a
   week and decide whether to continue.
3. Complete the first version and test on real devices.
4. Create the Google Play developer account (one-time fee), privacy policy and
   data safety form.
5. Closed test, then request production access.

**Google Play rules checked on 2026-12-23** (check again before step 4):

- Personal accounts created after 2023-11-13 need at least 12 testers opted in
  for 14 consecutive days before requesting production access
  ([source](https://support.google.com/googleplay/android-developer/answer/14151465?hl=en)).
- New apps must target Android 16, API level 36
  ([source](https://support.google.com/googleplay/android-developer/answer/11926878?hl=en)).
