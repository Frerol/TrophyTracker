<h1 align="center">
  <img src="assets/branding/trophytracker-logo.png" alt="Trophy Tracker" width="480">
</h1>

<p align="center"><a href="https://ko-fi.com/P2S82BD7LL"><img src="https://img.shields.io/badge/Ko--fi-Support%20the%20project-FF5E5B?logo=ko-fi&amp;logoColor=white" alt="Support the project on Ko-fi"></a></p>

TrophyTracker is a desktop companion for
[RetroAchievements](https://retroachievements.org). It brings your ROM library,
achievement progress and game lists together in one place, and starts games in
the emulators you already use.

> **Status: in development.** There is no download yet. Linux is the platform
> used for development and will be released first. The app also runs from source
> on Windows 11, where a [first validation](docs/WINDOWS-VALIDATION.md) is done.
> You can [run it from source](#run-from-source).

![Home with points, the game being played, awards and games to continue](docs/images/home.png)

![Systems in Settings: one card per console with its emulator and ROM folders](docs/images/systems.png)

*The games and progress in these screenshots are invented. A new look is being
applied: Home, Settings, Library and the game screens already have it, and Lists
and the catalog are next.*

## Features

- **Library:** scan your ROM folders, match files to RetroAchievements games by
  hash, and see cover art and progress for each game.
- **Achievements:** see what you unlocked and what is missing in a game, with
  hardcore and softcore kept separate. Recent RetroAchievements comments are shown
  with each game and achievement.
- **Home:** points, beaten and mastered games, the game you are playing with its
  session time, games to continue, awards, and recent activity from the people
  you follow.
- **Catalog and lists:** search the RetroAchievements catalog, filter it by
  console, type or completion time, and organize games in your own lists.
- **Emulators:** set up a console's emulator and ROM folders together, find
  installed emulators, including Flatpaks, and start games from the app. For
  RetroArch, it suggests the installed cores that fit each console. On Linux, it
  also finds EmuDeck launchers, which keep EmuDeck's cloud saves working.
- **Play sessions:** the start and duration of games opened from the app are
  recorded on your computer. A screen to see them is planned for 1.0.
- **Light on the network:** game lists are fetched only for the consoles you
  use, and the app respects the waits RetroAchievements asks for.
- **Offline use:** information that was already loaded stays available without
  a connection.
- **Your data:** several accounts, backup and restore, and an importer for data
  from earlier TrophyTracker versions.

TrophyTracker does not download ROMs or emulators, and it never moves or deletes
your ROM files. It does not detect unlocks by itself: achievements are earned in
an emulator that supports RetroAchievements, and the app shows the result.

## Run from source

You need Git, Python 3.12 or later, and a
[RetroAchievements](https://retroachievements.org) account.

**Linux**

```sh
git clone https://github.com/Frerol/TrophyTracker.git
cd TrophyTracker
python3 -m venv .venv
.venv/bin/pip install .
PYTHONPATH=src .venv/bin/python -m trophytracker
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/Frerol/TrophyTracker.git
cd TrophyTracker
py -m venv .venv
.venv\Scripts\pip install .
$env:PYTHONPATH = "src"
.venv\Scripts\python -m trophytracker
```

## First steps

1. In **Settings → Accounts**, select **Add account** and enter your
   RetroAchievements username and web API key. The key is in the settings page of your RetroAchievements account.
2. In **Settings → Systems**, select **Add system**. Choose a console, use
   **Find** to select its emulator, and add the folder that holds its ROMs.
   RetroArch also needs a core. Saving fetches the console's game list.
3. Accept the scan offered after saving, or run **Scan** in **Library**.
4. On **Home**, select **Sync Profile** to load your progress. To load events and
   your systems' game lists as well, use **Sync Catalog and Profile** in
   **Settings → Sync**.
5. In **Library**, select **Play** on a game, or select its card to see the
   achievements. **Search** in the sidebar, or Ctrl+K, opens the
   RetroAchievements catalog.

GameCube and Wii images in RVZ, WIA or GCZ format need `dolphin-tool`, which
comes with Dolphin, to be matched. On Windows it is named `DolphinTool.exe` and is
found in the folder of the Dolphin you set up for either console.

## Data and privacy

- Your API key is stored in the operating system's credential vault. If the
  vault is unavailable, the key is kept in the local database instead, and local
  backups can then contain it. Portable exports never include it.
- Backups cover the database. Covers you chose yourself are not included yet.
- Library, progress, play sessions and settings stay on your computer. The app contacts
  RetroAchievements for your data and artwork, and the libretro thumbnails on
  GitHub and GameTDB for other covers.
- When run from source, data is stored in `.local-data/` inside the project.
  Packaged versions will use `~/.local/share/TrophyTracker` on Linux and
  `%LOCALAPPDATA%\TrophyTracker` on Windows.

## Development

Run the tests:

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -t .
```

- [Architecture](docs/ARCHITECTURE.md) and [design decisions](docs/DECISIONS.md)
- [Specification](docs/spec/README.md)
- [Roadmap](docs/ROADMAP.md) and [Windows validation log](docs/WINDOWS-VALIDATION.md)
- [Provenance](docs/PROVENANCE.md): this version was rewritten from a written
  specification, without reusing the code of the earlier project. AI tools were
  used extensively to write it.

## Support

TrophyTracker is free and maintained in spare time. If it is useful to you, you
can support it on [Ko-fi](https://ko-fi.com/P2S82BD7LL).

## License

Copyright (C) 2026 Frerol

TrophyTracker is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It comes without any warranty. See [LICENSE](LICENSE).

Bundled components keep their own licenses: Inter and Space Grotesk (SIL Open
Font License, in `assets/fonts/`), the console icons from
[ZXTune System Icons](https://zxtune.com/system-icons) (LGPL-3.0, in
`assets/consoles/`) and RAHasher (GPL-3.0, in `tools/rahasher/`).

This project is not affiliated with or endorsed by RetroAchievements.
