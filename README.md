# TrophyTracker

TrophyTracker is a clean-room RetroAchievements desktop companion for Linux
and Windows. The shared foundation is implemented. Application services and
the Qt interface are assigned in the [architecture](docs/ARCHITECTURE.md).

Run the offline unit suite using the project's Python 3.12+ environment.

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -t .
```

Run an individual module in a separate process as needed.

```sh
PYTHONPATH=src .venv/bin/python -m unittest tests.test_repositories
```
