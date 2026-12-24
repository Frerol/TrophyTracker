# TrophyTracker

TrophyTracker is a clean-room RetroAchievements desktop companion for Linux
and Windows. The shared foundation is implemented. Application services and
the Qt interface are assigned in the [architecture](docs/ARCHITECTURE.md).

Source runs store data in the project's `.local-data/` directory. Packaged
runs store data in `$XDG_DATA_HOME/TrophyTracker` on Linux (defaulting to
`~/.local/share/TrophyTracker`) and `%LOCALAPPDATA%/TrophyTracker` on Windows.
The database lives at `database/trophytracker.db`, the rotating app log at
`logs/trophytracker.log`, and the credential vault service is `TrophyTracker`.
Use **Import legacy data** in Settings to copy data from an earlier installation.

Run the offline unit suite using the project's Python 3.12+ environment.

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -t .
```

Run an individual module in a separate process as needed.

```sh
PYTHONPATH=src .venv/bin/python -m unittest tests.test_repositories
```

## License

Copyright (C) 2026 Frerol

TrophyTracker is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It comes without any warranty. See [LICENSE](LICENSE).

Bundled components keep their own licenses: Inter and Space Grotesk (SIL Open
Font License, in `assets/fonts/`) and RAHasher (GPL-3.0, in `tools/rahasher/`).

This project is not affiliated with or endorsed by RetroAchievements.
