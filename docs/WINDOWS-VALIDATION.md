# Windows validation log

First validation on a real Windows machine. Started 2026-12-25 at commit
`6cb6933`. Every problem is recorded here before any fix.

**Machine:** Windows 11 IoT Enterprise LTSC 2024 (10.0.26100), 1920×1080 at 125%,
code page 1252, Developer Mode off, standard user, Python 3.12.10, PySide6 6.10.1.
No emulator was installed.

## Checks

| Area | Result |
| --- | --- |
| Install from the README | Works, see W-01 |
| Automated tests | 463 run, 457 passed, 3 skipped, 3 errors, see W-02. Same result with and without `PYTHONUTF8=1` |
| Start and close | Pass: window in 1.9 s, exit code 0, empty crash log |
| Credential vault | Pass: save, read, replace, two accounts, accented name, removal. The key is in no database, backup, export or log file. The notice for an unavailable vault appears |
| Scan and hashing | Headered, zipped and unknown SNES ROMs pass. See W-04, W-06 and W-07 |
| Launching games | Pass with a stand-in emulator: path with spaces and accents, live session, 4 s duration recorded. Finding emulators fails, see W-03 |
| Display scaling | Text, icons and layout are correct at 100%, 125%, 150% and 175%. Window size fails, see W-05 |
| Backup and restore | Pass: later change undone; accounts, library, emulator, session and vault key kept; safety copy saved |

Scan to restore ran in the real application window with a separate data folder,
invented accounts, synthetic ROMs and the network blocked. Scales other than 125%
used `QT_SCALE_FACTOR`, not the Windows setting. Not tested: a real account and
sync, a real emulator, real disc images, native file pickers, moving between
monitors with different scales, and a packaged build.

The table shows the first run. After the fixes, 468 tests ran: 462 passed and 6 were
skipped. The application checks passed again, including the ROM with a Japanese name.
The maintainer then tried profile sync, Find and launching a game with a real account
and emulator. The other items listed as not tested are still open.

The fixes were merged in pull request #9 on 2026-12-26.

## Problems

### W-01 — Installing from source leaves an untracked folder

`pip install .` creates `src/trophytracker.egg-info/`, which `.gitignore` does not
cover (`build/` and `.venv/` are covered). Severity: low.
Status: fixed, `*.egg-info/` is ignored.

### W-02 — Three tests need the symbolic link privilege

`tests/launch/test_cores.py:195`, `tests/launch/test_discovery.py:107` and
`tests/launch/test_discovery.py:141` call `symlink_to`, which fails with
`WinError 1314` for a standard user without Developer Mode. CI does not show it
because its runner may create links. The application is not affected.
Severity: low.
Status: fixed, the three tests are skipped when Windows refuses the link.

### W-03 — Find never leaves the Windows folder

The common-location search walks every `PATH` folder recursively, in order
(`launch/discovery.py`, `_common_roots` and `_scan_tree`). Windows puts
`C:\WINDOWS\system32` and `C:\WINDOWS` in `PATH`, so the search spent all 15,000
allowed directories there in 13.4 s and visited none in Desktop, Downloads,
Program Files or Program Files (x86). An emulator in any of those places is not
found. It also reports 70 warnings. LIB-39, LIB-41. Severity: high.
Status: fixed. Folders inside the Windows folder are left out. The same search
now reaches every location, visits 6,874 directories and takes 5 to 10 s here.

### W-04 — ROMs with characters outside the Windows code page get a wrong hash

`RAHasher.exe` cannot open paths with characters outside code page 1252. With
synthetic SNES and NES ROMs it failed 20 of 20 times in Japanese and Polish
folders, and worked 30 of 30 times in plain, spaced and Portuguese ones. The app
then silently stores the whole-file MD5 (`library/hashing.py`, `_hash_file`),
which is wrong for ROMs with a header, so the game stays unmatched. LIB-13 to
LIB-15. Severity: high for affected names.
Status: fixed. RAHasher gets the short 8.3 name, or a temporary copy when there is
none. Checked with the real RAHasher in both ways. A CUE, GDI or M3U on a drive
without short names is still affected.

### W-05 — The first window is taller than the usable screen

At 1920×1080 and 125%, the default window is 1518×1047 physical pixels
(about 1214×837 logical) and the area above the taskbar is 1536×816 logical. The
bottom of the window is behind the taskbar. `ui_shell/window.py`,
`apply_window_state` does not limit the size to the screen. At 150% and 175% the
area is 1280×680 and 1097×583, so even the 1024×720 minimum size does not fit and
the user cannot make the window smaller. Severity: medium.
Status: fixed. The first window fits at 125%, 150%, 175% and 200%. The maintainer
approved lowering the 1024×720 minimum of GUI-WIN-1 when the screen has less room.
At 200% the catalog table shortens some titles ("Pock… Quest").

### W-06 — Sleep during a scan can store a wrong hash

The machine slept from 21:51:44 to 22:09:15 while a ROM was being hashed. On
Windows `time.monotonic()` includes sleep, so the 600-second RAHasher limit
appeared to have passed on wake. `_run` stopped the helper and the app kept the
whole-file MD5 instead. The same ROM hashed correctly in 0.03 to 0.06 s afterwards.
A normal rescan would not correct it because size and date are unchanged
(LIB-21). Observed once, by accident. Severity: medium.
Status: fixed. A gap between polls counts as at most one second. Covered by a test
with a simulated clock, not by another real sleep. Hashes stored wrongly before need
Verify hashes.

### W-07 — The Dolphin converter is never found on Windows

RVZ, WIA and GCZ conversion looks for `dolphin-tool` in `PATH`
(`library/hashing.py`, `_convert`). Dolphin names it `DolphinTool.exe` on Windows
(`OUTPUT_NAME DolphinTool` in Dolphin's public build file), and its Windows
download is a folder that is not added to `PATH`. These discs therefore get no hash
unless RAHasher reads them directly. Found by reading the code; not run with a real
disc. LIB-18. Severity: high for GameCube and Wii.
Status: fixed, not tested with a real disc. `DolphinTool.exe` is also accepted, from
`PATH` or the folder of the emulator set up for GameCube or Wii.
