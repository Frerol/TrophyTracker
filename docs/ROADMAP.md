# Roadmap

Behavior is defined in [the specification](spec/README.md). This file owns
order and status.

## 1. Desktop — in progress

- [x] Foundation, sync, library, artwork, emulators, interface
- [x] Legacy import, checked against a copy of a real database (2026-12-23)
- [x] Game and achievement detail screens
- [ ] Use with a real account: sync, scan and launching a game
- [x] License: GPL-3.0-or-later
- [ ] Include `LICENSE` in the AppImage and Windows packages
- [ ] Linux AppImage
- [ ] Windows build and native validation
- [ ] First release

Later: lists redesign, onboarding, tray mode.

## 2. Android companion — planned, blocked by the desktop

**Starts only when the desktop app is stable.** Proposed meaning of stable: the
first release is published for Linux, Windows is validated, and two weeks of
regular use pass without data loss, crashes or a blocking bug.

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

1. Ask RetroAchievements about third-party apps, API use and naming. This can
   happen before the desktop is stable.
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
