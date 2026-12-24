# TrophyTracker functional specification — LIB

## Library scope and scan lifecycle

**LIB-01 MUST** Keep ROM folders, indexed copies, manual matches, and play recency separate for each account. With no active account, show an empty library and explain that an account must be selected. Emulator settings apply across accounts.

**LIB-02 MUST** Let the user add, update, and remove scan roots. A root has an absolute, normalized location and an optional console selection. Re-adding the same root for the same account updates its settings. Support scanning one root, all configured roots, or one file. For a single-file scan, require the user to select the console and use that console for hashing.

**LIB-03 MUST** Scan recursively, including hidden directories, without following directory symlinks below the root. Skip dot-prefixed filenames and any descendant directory named `saves`, `savestates`, `states`, `screenshots`, `media`, `images`, `covers`, `artwork`, `cheats`, `patches`, `system`, `bios`, `already-extracted`, or `__macosx`, ignoring case. These exclusions apply below the configured root.

**LIB-04 MUST** Silently skip loose files with these suffixes during folder scans, ignoring case:

- Saves and state files: `sav`, `srm`, `st0`–`st9`, `state`, `ss0`, `ss1`, `mcr`, `mcd`, `vmp`, `vms`, `gci`, `dsv`, `sa1`, `rtc`, `brk`, `cht`, `sram`, `eep`, `fla`.
- Patches and metadata: `ips`, `bps`, `ups`, `xdelta`, `dat`, `xml`, `nfo`, `sfv`, `md5`, `sha1`, `txt`, `log`, `ini`, `cfg`, `json`, `db`, `url`.
- Images, documents, archives, and executables: `png`, `jpg`, `jpeg`, `gif`, `bmp`, `webp`, `pdf`, `html`, `htm`, `rar`, `7z`, `tar`, `gz`, `exe`, `dll`, `lnk`, `bat`.

**LIB-05 MUST** Leave source files in place. Scanning, changing a match, forgetting a library entry, and removing a configured root must leave ROM files intact. Forgetting a matched game removes all its indexed copies for the active account. Forgetting an unmatched entry removes only that copy. A later scan can rediscover files that were forgotten.

**LIB-06 MUST** Keep the UI responsive during scans. Show discovery progress and the current path, support cancellation, and retain completed indexing work. Summarize new entries, newly indexed unmatched copies, known unchanged copies, changed paths, preserved manual matches, ambiguous formats, unrecognized paths, and failures. Make relevant paths available in details. A root that cannot be scanned must be reported. During an all-root scan, a failed root or unreadable subtree must allow work on other accessible paths to continue.

**LIB-07 MUST** During library maintenance, remove stale records for excluded files and for files that have disappeared from a reachable configured root. Preserve records beneath an inaccessible root so unplugging a drive or disconnecting a share does not purge its library. Check individually added files outside configured roots directly.

**Acceptance examples**

- **Given** `/games/nova` contains `stage/Orchard.GBA`, `.imports/Harbor.gba`, `Saves/Backup.gba`, `.hidden.gba`, and `readme.txt`, **when** the root is scanned, **then** the first two files are indexed and the last three do not appear in the unrecognized report.
- **Given** one account has indexed a ROM from an external drive and a second account has no entries, **when** the drive is disconnected and the accounts are viewed in turn, **then** the first account retains the entry and the second account has an empty library.

## Format catalog, console detection, and ZIP archives

**LIB-08 MUST** Recognize suffixes case-insensitively. The following are single-console mappings. The numbers are RetroAchievements console IDs. Recognition identifies a console candidate. Hash compatibility depends on the selected hashing method.

| Console | ID | Suffixes |
|---|---:|---|
| Mega Drive | 1 | `md` |
| Nintendo 64 | 2 | `n64`, `ndd`, `v64`, `z64` |
| Super Nintendo | 3 | `bs`, `fig`, `sfc`, `smc`, `swc` |
| Game Boy | 4 | `gb` |
| Game Boy Advance | 5 | `gba` |
| Game Boy Color | 6 | `gbc` |
| NES / Famicom | 7 | `fds`, `nes` |
| PC Engine | 8 | `pce`, `sgx` |
| Master System | 11 | `sms` |
| Atari Lynx | 13 | `lnx` |
| Neo Geo Pocket | 14 | `ngc` |
| Game Gear | 15 | `gg` |
| Atari Jaguar | 17 | `jag` |
| Nintendo DS | 18 | `nds` |
| Wii | 19 | `wad` |
| Pokémon Mini | 24 | `min` |
| Atari 2600 | 25 | `a26` |
| MS-DOS | 26 | `dosz` |
| Arcade | 27 | `7z`, `neo`, `zip` |
| Virtual Boy | 28 | `vb` |
| MSX | 29 | `cas`, `mx1`, `mx2`, `ri`, `rom` |
| Commodore 64 | 30 | `d64`, `tap` |
| SG-1000 | 33 | `sg` |
| Apple II | 38 | `woz` |
| Dreamcast | 40 | `gdi` |
| PSP | 41 | `cso`, `pbp` |
| ColecoVision | 44 | `col` |
| Atari 7800 | 51 | `a78` |
| WonderSwan | 53 | `wsc` |
| Super Cassette Vision | 55 | `cart` |
| Fairchild Channel F | 57 | `chf` |
| ZX Spectrum | 59 | `csw`, `pzx`, `scl`, `trd`, `tzx` |
| Nintendo 3DS | 62 | `3ds`, `3dsx`, `app`, `axf`, `cci`, `cia`, `cxi`, `elf` |
| Watara Supervision | 63 | `sv` |
| Sharp X1 | 64 | `2d` |
| TIC-80 | 65 | `tic` |
| Thomson TO8 | 66 | `fd`, `k7`, `m5`, `m7`, `sap` |
| Arduboy | 71 | `arduboy`, `hex` |
| WASM-4 | 72 | `wasm` |
| Elektor TV Games Computer | 75 | `pgm`, `tvc` |
| TI-83 | 79 | `83g`, `83p` |
| Uzebox | 80 | `uze` |

The loose-file `7z` exclusion takes precedence during folder scans. `zip` has the additional rules in LIB-11.

**LIB-09 MUST** Use these candidate sets for shared suffixes.

| Suffix | RetroAchievements console IDs |
|---|---|
| `bin` | 43, 12, 21, 9, 1 |
| `chd` | 12, 21, 40, 9, 41, 76, 43, 56, 49 |
| `cue` | 12, 21, 40, 9, 76, 43, 49, 56, 77 |
| `d88` | 47, 64 |
| `iso` | 21, 41, 43, 9, 16, 19 |
| `nib` | 38, 30 |
| `rvz`, `wia` | 16, 19 |

**LIB-10 MUST** Accept single-console mappings regardless of the root label. For shared formats, first use positive content identification where supported, then use the root label if it appears in the candidate set. A loose ISO containing `PSP_GAME/PARAM.SFO` in the PSP disc layout identifies as PSP. A loose RVZ or WIA identifies from a header starting with `52 56 5A 01` or `57 49 41 01` and a big-endian 32-bit disc type at offset `0x48`. Type `1` is GameCube and type `2` is Wii. A failed probe provides no positive evidence. Report unresolved shared formats as ambiguous and other eligible unknown formats as unrecognized. Do not index either as an unmatched ROM. A root label cannot claim an unknown suffix.

**LIB-11 MUST** Inspect ZIPs before applying the Arcade mapping. A ZIP with exactly one non-directory member, a declared uncompressed size of at most 4 GiB, and a recognized member suffix is classified by that suffix. Use the root label for ambiguous members under the same candidate restriction. ZIP inspection supplies suffix evidence only. Ignore directory entries when counting members. A ZIP with multiple files, no eligible member, an oversized member, or an unreadable archive directory follows the Arcade path as a whole file.

**LIB-12 MUST** For a qualifying single-member ZIP, hash the extracted member using its basename in scratch space and clean up the scratch copy. Prevent archive paths from directing extraction outside scratch space. If reading the selected member fails, report the file failure and continue the scan. Keep the outer ZIP as the indexed and launchable path. Do not recursively unpack nested archives.

**Acceptance examples**

- **Given** a root labeled PlayStation 2 contains `Spruce.GBA`, `Quarry.iso` with a detectable PSP filesystem, and an ordinary `Transit.iso`, **when** scanned, **then** they are classified as Game Boy Advance, PSP, and PlayStation 2 respectively.
- **Given** `Tidal.zip` contains a directory record and `nested/Tidal.sfc`, **when** it is indexed, **then** its digest is computed from `Tidal.sfc` and the retained path is `Tidal.zip`.
- **Given** an unlabeled root contains a single-member ZIP with a lone ISO and a ZIP with two entries, **when** scanned, **then** the first is reported as ambiguous and the second follows Arcade handling.

## Hashing and verification

**LIB-13 MUST** Prefer RAHasher for a known console. Search `RETROCHEEVOS_RAHASHER`, then available bundled and application-relative copies, then `PATH`. Recognize `RAHasher.exe` on Windows and `RAHasher` on Linux. Packaged locations include `tools/rahasher` and legacy `tools` within the bundle and beside the application, plus the executable directly beside the packaged application. A source checkout can provide the helper under `tools/rahasher` or `tools`. A newly available helper must be usable on a later operation without restarting. Helper discovery is local.

**LIB-14 MUST** Pass the numeric console ID and ROM path as separate arguments to RAHasher. Use a 600-second timeout and suppress per-ROM console windows on Windows. Accept only exit status zero with exactly 32 lowercase hexadecimal digits after trimming surrounding whitespace from standard output. Treat startup errors, timeouts, nonzero exits, and malformed output as helper failures.

**LIB-15 MUST** Use RAHasher’s console-specific result when available, including special cartridge header or byte-order handling and disc layouts such as CUE, GDI, and CHD where the selected RAHasher supports them. Outside the Dolphin-container cases below, a missing or failed helper permits fallback to whole-file MD5. PSP ISO and CSO use the PSP disc rule before that fallback. A parse failure that identifies an unsupported PSP layout permits whole-file fallback. A file read failure must be reportable. A fallback digest can identify a catalog game only through a catalog hash hit. PSP PBP uses whole-file MD5 in the fallback.

**LIB-16 MUST** For PSP disc hashing, use ISO9660 with 2,048-byte sectors and the `CD001` signature in the descriptor at sector 16. Identify `PSP_GAME/PARAM.SFO` and `PSP_GAME/SYSDIR/EBOOT.BIN` case-insensitively, accepting ISO9660 version suffixes. For reference compatibility, search the root extent and the first sector of each relevant subdirectory. Compute one MD5 over the bytes of `PARAM.SFO` followed by those of `EBOOT.BIN`, limited to the first 64 MiB of each entry. Both entries are required for this digest. PSP console detection requires only the former.

**LIB-17 MUST** For PSP ISO and CSO, distinguish plain ISO from CISO using the file magic. The supported compressed format is CISO v1. Its little-endian layout starts with `CISO` at byte 0, a 32-bit header size at 4, a 64-bit uncompressed length at 8, a 32-bit block size at 16, a version byte at 20, an alignment shift byte at 21, and two reserved bytes. The index starts at the declared header size with a minimum of 24 bytes. Its 32-bit entries cover the ceiling of uncompressed length divided by block size, plus one terminal entry. The high bit denotes a stored block. The remaining 31 bits, shifted left by the alignment shift, give the block offset. Consecutive offsets delimit raw DEFLATE blocks, with allowance for alignment padding. PSP images normally use 2,048-byte blocks. Reject a zero block size, a truncated header or index, and an index declaring more than 8,388,608 blocks. Equivalent ISO and CISO images must yield identical PSP disc hashes. No ZSO or DAX compatibility is required.

**LIB-18 MUST** For RVZ, WIA, and GCZ with console 16 or 19, when direct RAHasher hashing is unavailable for that file, support conversion to ISO with `dolphin-tool`, then hash the ISO with RAHasher for the same console. Prefer native `dolphin-tool` on `PATH`. Otherwise, if Flatpak is available, check `flatpak info org.DolphinEmu.dolphin-emu` with a five-second timeout. Use `convert -i <input> -o <output> -f iso`. The Flatpak form uses `flatpak run`, `--die-with-parent`, read-only filesystem access to the input parent, writable access to the output parent, and `--command=dolphin-tool` for `org.DolphinEmu.dolphin-emu`.

**LIB-19 MUST** Bound Dolphin conversion to 180 seconds, stop any remaining conversion processes, and clean up the temporary ISO after success or failure. A conversion can use a writable `XDG_RUNTIME_DIR` with at least 768 MiB free, otherwise application cache space. Missing tools, failed or incomplete conversion, or failed converted-ISO hashing leave the indexed compressed disc without a compatible digest. Keep it available for manual matching and launch. Never substitute a whole-container MD5 on this path.

**LIB-20 MAY** Stop conversion once the complete byte range needed by RAHasher is available, provided the resulting hash equals that of the fully converted disc. GameCube and decrypted Wii use disc or partition headers and DOL content. Wii additionally uses the main header, region and partition metadata, and TMD data. The retail encrypted Wii hash covers up to 1,024 encrypted clusters per relevant partition. Update partitions are excluded.

**LIB-21 MUST** Use the indexed path, size in bytes, and modification time at nanosecond resolution when available for ordinary rescan change detection. Skip rehashing when both saved attributes agree. Rehash using the indexed console when either attribute differs or either saved attribute is absent. A failed reread preserves the previous indexed result and is reported. Changes to an automatic digest can change or clear the match. Preserve manual associations and play recency.

**LIB-22 MUST** Provide explicit verification of all indexed copies for the active account. Recompute hashes even when size and modification time agree. Update fingerprints on successful reads, re-evaluate changed automatic hashes and previously unmatched copies, and keep manually assigned games. Report checked copies, changed hashes, resulting new matches, missing files, failures, and manual choices preserved despite a conflicting result. Show progress and allow cancellation, keeping completed results.

**Acceptance examples**

- **Given** a synthetic PSP ISO and a CISO encoding of the same disc with a mixture of compressed and stored blocks, **when** no RAHasher is available, **then** both yield the digest of the same two PSP entries in the stated order.
- **Given** a Wii RVZ with a valid header and no available converter, **when** scanned, **then** the copy appears as Wii and can be assigned a game manually, with no compatible digest recorded.
- **Given** two indexed ROMs were overwritten with equal-length data and their previous modification times restored, **when** the user runs a normal scan and then explicit verification, **then** only verification detects the changed digests. A manual match survives even if the new digest resolves to another game.

## Catalog association and unmatched entries

**LIB-23 MUST** Match automatically by exact digest equality, ignoring hexadecimal case, against locally available RetroAchievements hashes. A recognized ROM may be indexed without a match, including when no compatible digest could be produced. Filename similarity and artwork selection cannot create an association.

**LIB-24 MUST** Present one library entry per matched catalog game, retaining all its local copies, and one entry per unmatched copy. Hide blocked matched games for the active account. Support finding entries by title, console, and match status. Show matched items with catalog titles and available achievement progress. Derive unmatched titles from file basenames by dropping the final suffix and parenthesized or bracketed tags, converting underscore and period runs to spaces, and collapsing whitespace. Use the original stem if cleaning leaves an empty title.

**LIB-25 MUST** Let the user assign an unmatched copy or correct a matched copy through a searchable picker of locally available catalog games with achievements for that console. Include completed or mastered titles. If there are several copies, ask which copy to edit. Explain that catalog synchronization is needed if the picker has no eligible games. Selecting a suggestion requires confirmation.

**LIB-26 SHOULD** Suggest a title using normalized equality first, then whole-word containment in either direction, favoring the shortest contained-title candidate by normalized length, then sequence similarity at a minimum score of 0.60. For comparison, fold case, drop RetroAchievements tilde-delimited markers, and normalize punctuation and spaces. The suggestion does not change the match on its own.

**LIB-27 MUST** Persist a manual association through background matching and rehashing. Provide a return to automatic matching for manually assigned copies. Try to recompute a current digest. If the file is missing or the read fails, use the saved digest. Clear the manual assignment and use the current catalog result, which can be unmatched. Offer or initiate catalog hash retrieval when a needed console’s hashes are absent.

**LIB-28 MUST** Explain in the unmatched view when a console represented by an unmatched copy with a digest lacks local catalog hashes. Provide manual retrieval and automatically attempt retrieval after scanning or verification, at most once per eligible console per session. Use `https://retroachievements.org/API/API_GetGameList.php` with `i=<console ID>`, `f=1`, and `h=1`, one logical request per console. Read `ID`, `Title`, `Hashes`, and available `ImageIcon` and `NumAchievements`. Refresh the returned games and their hashes, keep completed console results on interruption, and retry association for previously unmatched copies using their saved digests. Report progress and retrieval failures.

**LIB-29 MUST** Explain that a file can remain unmatched when there is no equal catalog hash, for example with a different dump, hack, or translation. Explain that manual association is available and does not establish achievement compatibility. Distinguish a recognized compressed disc with no compatible digest from positive evidence that a particular dump is unsupported.

**Acceptance examples**

- **Given** `Green_Orbit (Rev 2).gba` has a lower-case digest and the catalog supplies its upper-case equivalent, **when** catalog hashes become available, **then** it matches without a reread.
- **Given** a game has two copies and one is reassigned manually, **when** its digest later resolves to the original title, **then** the manual assignment persists until the user explicitly restores automatic matching.

## Artwork and caches

**LIB-30 MUST** For a matched library entry, prefer a valid cached RetroAchievements game image, then fetch its `ImageIcon` fragment from `https://i.retroachievements.org`, then try Libretro box art using the catalog title and console. For an unmatched entry, take the first usable source in this order:

1. An image explicitly chosen for that indexed copy.
2. A readable image found alongside the ROM or in its artwork subdirectories.
3. Dolphin’s existing disc cover, followed by cached or downloaded GameTDB art.
4. Libretro box art for the derived ROM title and console.
5. Artwork from a likely local catalog game for the same console. Apply the catalog image fallback order to that game, using a title suggestion cutoff of 0.45.
6. A placeholder.

**LIB-31 MUST** Allow a user-selected image for an unmatched copy, report invalid images, and retain a usable copy independently of the source filename. For automatic local lookup, consider the full file stem before the derived title. For each stem, search the ROM directory, `covers`, `images`, and `media/images` in order. Within each directory try the bare stem, then `-image`, `-thumb`, and `-cover`, each using `.png`, `.jpg`, `.jpeg`, and `.webp` in that order. Skip unreadable images.

**LIB-32 MUST** Use a six-character uppercase ASCII alphanumeric disc ID for Wii or GameCube artwork. For RVZ/WIA, require the corresponding magic and console type and read the ID at `0x58`. For ISO/GCM, read the ID from byte zero after checking Wii magic `5D 1C 9E A3` at `0x18` or GameCube magic `C2 33 9F 3D` at `0x1C`. Look for `<disc ID>.png` in `$XDG_CACHE_HOME/dolphin-emu/GameCovers` with `~/.cache` as the default cache root, then in `~/.var/app/org.DolphinEmu.dolphin-emu/cache/dolphin-emu/GameCovers`.

**LIB-33 MUST** For GameTDB use `https://art.gametdb.com/wii/cover/<region>/<disc ID>.png`. Select the first region from the fourth ID character using `E→US`, `P→EN`, `J→JA`, `K→KO`, `W→ZH`, `D→DE`, `F→FR`, `I→IT`, `S→ES`, `H→NL`, `U→AU`, and `EN` otherwise. Try `EN` and `US` afterward, skipping duplicates. Cache successful covers by disc ID, suppress requests for 24 hours after all regions return 404, and defer retry for 60 seconds after a transient failure.

**LIB-34 MUST** Discover Libretro platform repositories through `https://api.github.com/orgs/libretro-thumbnails/repos`, requesting up to ten pages of 100 entries. Use repository `name` and `default_branch`, with `master` as the branch fallback. Retrieve Git trees under `https://api.github.com/repos/libretro-thumbnails/<repository>/git/trees/<branch or tree SHA>` and use PNG files directly in `Named_Boxarts`. Reject a truncated box-art listing. Download selected images at `https://raw.githubusercontent.com/libretro-thumbnails/<repository>/<branch>/Named_Boxarts/<filename>`, escaping path segments.

**LIB-35 MUST** Select the Libretro platform by a known alias or an exact normalized full platform name or system portion after the vendor prefix. Avoid partial platform selection such as treating Wii U as Wii. Recognize these aliases for the indicated RetroAchievements IDs.

| ID | Libretro platform names |
|---:|---|
| 1 | Sega - Mega Drive - Genesis |
| 8 | NEC - PC Engine - TurboGrafx 16 |
| 9 | Sega - Mega-CD - Sega CD |
| 11 | Sega - Master System - Mark III |
| 23 | Magnavox - Odyssey2 |
| 26 | DOS |
| 27 | MAME, FBNeo - Arcade Games |
| 30 | Commodore - 64 |
| 37 | Amstrad - CPC |
| 43 | The 3DO Company - 3DO, 3DO |
| 47 | NEC - PC-88 |
| 48 | NEC - PC-98 |
| 52 | Sharp - X68000 |
| 57 | Fairchild - Channel F |
| 60 | Nintendo - Game and Watch |
| 66 | Thomson - MOTO |
| 81 | Nintendo - Family Computer Disk System |

**LIB-36 MUST** For Libretro titles, prefer an exact `<title>.png` filename, then normalized title equality, favoring the closest case-insensitive filename stem when several files normalize alike. Normalize compatibility characters, case, Latin accents, punctuation, regional or other bracketed tags, and the articles `a`, `an`, and `the`. Separate adjacent Latin letters and digits and preserve non-Latin scripts. Fuzzy selection requires sequence similarity of at least 0.92, identical sets of Arabic and standalone Roman sequel numbers I–X, and a lead of at least 0.03 over the next eligible normalized title.

**LIB-37 MUST** Keep artwork retrieval responsive, reuse valid cached images, and coalesce concurrent requests for the same image. Publish complete downloads and keep showing a placeholder if all sources fail. For GameTDB and Libretro, enforce a 5 MiB cover payload limit, a 16,000,000-pixel image limit, and connect/read timeouts of 3/8 seconds. Use the same pixel limit when validating local and cached images. RetroAchievements image requests use a 10-second request timeout. Cap each Libretro index response at 16 MiB, refresh indexes after seven days, and allow a stale valid index on refresh failure. Wait 60 seconds before retrying a failed Libretro index or unavailable cover URL.

**LIB-38 SHOULD** Load library covers on demand for displayed entries. Bound the decoded thumbnail cache to approximately 4 MiB, equivalent to 64 covers at 128 × 128 pixels and four bytes per pixel. Allow failed display requests to become eligible again after 30 seconds, subject to source-specific retry delays. Refresh affected covers after file changes, match changes, or explicit cover selection.

**Acceptance examples**

- **Given** unmatched `Dawn (JP).gba` has both a valid chosen cover and a valid adjacent `Dawn-cover.png`, **when** the card is displayed, **then** the chosen cover appears.
- **Given** Wii ID `NAXE42` has no local Dolphin cover and every eligible GameTDB region returns 404, **when** the entry requests artwork again an hour later, **then** GameTDB is skipped and later sources remain eligible.
- **Given** the Libretro catalog has `Beacon III.png` and a ROM named `Beacon II.gba`, **when** only fuzzy matching would select that file, **then** the sequel mismatch disqualifies the image.

## Emulator discovery

**LIB-39 MUST** Provide a discovery search for the selected console with common-location and user-chosen-folder modes. Common locations include `PATH` and the home folders `Applications`, `Emulators`, `Games`, `Downloads`, `Desktop`, `Aplicativos`, `Emuladores`, `Jogos`, `Transferências`, and `Área de Trabalho`. On Windows also use `ProgramFiles`, `ProgramFiles(x86)`, and `LOCALAPPDATA`. On Linux also use `/opt`, `~/.local/bin`, `~/.local/opt`, and `~/AppImages`. A chosen-folder search is limited to that tree. Discovery may inspect files and query the installed Flatpak inventory. It must leave candidates unexecuted and must not install software.

**LIB-40 MUST** Match known executable names case-insensitively. Accept Windows `.exe` builds and executable Linux native and AppImage builds, including portable variants with recognized version, platform, architecture, or Qt suffixes separated by a hyphen or underscore. Ignore installers, uninstallers, updaters, libraries, and archives. On Linux exclude the bare `dolphin` alias, which can identify the KDE file manager. Skip hidden directories below a root, directory symlinks, and `node_modules`, `__pycache__`, `.git`, `.venv`, `venv`, `cache`, `caches`, `trash`, `$recycle.bin`, and `system volume information`. Skip unreadable locations and deduplicate aliases resolving to the same executable while preserving a usable launch path.

**LIB-41 MUST** Bound the filesystem search to depth 7 below each root, 15,000 directories, and 30 seconds. Allow cancellation. Display candidates as they are found, including their executable path or Flatpak installation and whether a core is required. Report limited searches, errors, and empty results. Let the user select a candidate for configuration.

**LIB-42 MUST** Filter known candidates by these console IDs.

| Emulator | Executable basenames | IDs |
|---|---|---|
| RetroArch | `retroarch` | 1–19, 21, 23–30, 33, 35, 37–41, 43–59, 61–69, 71–74, 76, 77, 81 |
| DuckStation | `duckstation`, `duckstation-qt` | 12 |
| PCSX2 | `pcsx2`, `pcsx2-qt` | 21 |
| PPSSPP | `ppsspp`, `ppssppqt`, `ppssppsdl`, `ppssppwindows`, `ppssppwindows64` | 41 |
| Dolphin | `dolphin-emu`, `dolphin_emulator`, `dolphin` | 16, 19 |
| mGBA | `mgba`, `mgba-qt` | 4, 5, 6 |
| melonDS | `melonds` | 18, 78 |
| DeSmuME | `desmume`, `desmume-gtk`, `desmume-cli` | 18 |
| Snes9x | `snes9x`, `snes9x-gtk`, `snes9x-x64` | 3 |
| bsnes | `bsnes` | 3 |
| Mesen | `mesen` | 3, 4, 6, 7, 8, 76, 81 |
| FCEUX | `fceux` | 7, 81 |
| Project64 | `project64` | 2 |
| RMG | `rmg` | 2 |
| simple64 | `simple64-gui`, `simple64` | 2 |
| Mupen64Plus | `mupen64plus` | 2 |
| Flycast | `flycast` | 27, 40 |
| MAME | `mame`, `mame64` | 27 |
| Mednafen | `mednafen` | 1, 3–8, 11–15, 28, 39, 49, 53, 76, 81 |
| RPCS3 | `rpcs3` | 82 |
| Cemu | `cemu` | 20 |
| Azahar | `azahar` | 62 |
| DOSBox | `dosbox`, `dosbox-x`, `dosbox-staging` | 26 |

**LIB-43 MUST** In Linux common-location discovery, query `flatpak list --app --columns=application,installation` if Flatpak is on `PATH`, before filesystem discovery. Use a five-second timeout, stop the inventory process on cancellation, and continue local discovery after a query failure or timeout. Recognize `org.libretro.RetroArch`, `org.DolphinEmu.dolphin-emu`, `org.ppsspp.PPSSPP`, `net.pcsx2.PCSX2`, `org.duckstation.DuckStation`, and `io.mgba.mGBA`. Other installed IDs can qualify by matching the last ID component to a known executable alias. Preserve distinct installations of the same app and discard malformed or duplicate inventory rows.

**Acceptance examples**

- **Given** a portable folder contains `PPSSPPWindows64.exe` and `PPSSPP-setup.exe`, **when** it is searched on Windows for console 41, **then** only the first file appears.
- **Given** Linux lists two installations of `org.libretro.RetroArch` and has `/usr/bin/dolphin`, **when** common locations are searched for Wii, **then** both RetroArch installations appear with a core requirement and the KDE executable is excluded.

## Emulator settings, launch, and recovery

**LIB-44 MUST** Allow saving, replacing, and removing one emulator configuration per console. Require a console and a nonempty executable path. Permit typing or browsing for the executable and an optional core, or selecting a discovered candidate. Store the optional argument template and, for Flatpak, the application ID and installation. Choosing a native executable clears the Flatpak selection. Indicate when a discovered RetroArch requires a libretro core and allow browsing for `.so`, `.dll`, and `.dylib` files. Saving settings is not a launch test.

**LIB-45 MUST** Start the emulator as an independent process without shell evaluation or waiting for it to exit. Supply the ROM path as a single positional argument if no argument template applies. In templates, whitespace separates arguments outside quotes, single and double quotes group text, backslashes remain literal, and `#` has no comment meaning. Replace occurrences of the literal `{rom_path}` inside each parsed argument. If the placeholder is absent, append the path. Preserve spaces in substituted paths. Report malformed quoting as a launch failure.

**LIB-46 MUST** When a core is configured, use `-L`, the core path, and the ROM path as three separate arguments. This form takes precedence over the custom template. For Flatpak, launch the configured Flatpak executable with `run`, any installation selector, the application ID, and the emulator arguments. Use `--user`, `--system`, or `--installation=<name>` as appropriate. With no recorded installation, omit the selector. Require at least three nonempty dot-separated app ID components made of ASCII alphanumerics, underscores, or hyphens.

**LIB-47 MUST** Resolve play from the active account’s indexed copy or a local copy associated with the selected game. An unmatched copy can be played using its recorded console. Before spawning, require an existing ROM path and an emulator configuration for that copy’s console. Explain when no indexed copy exists. For a missing file, identify the path and offer removal of its library entry where applicable. For an unconfigured console, offer to open settings for that console. Report invalid arguments and process creation errors visibly.

**LIB-48 MUST** Record the launch for the account and update the copy’s play recency only after process creation succeeds. If persisting recency fails after startup, keep the launch successful and avoid a duplicate spawn. Process creation is the success point for the launch action.

**LIB-49 MUST** Use the host environment for emulator launches and Dolphin/Flatpak helper processes. In frozen Linux builds, restore `LD_LIBRARY_PATH` from a nonempty `LD_LIBRARY_PATH_ORIG`, or omit `LD_LIBRARY_PATH` when no original value is available. Remove `QT_PLUGIN_PATH` and `QT_QPA_PLATFORM_PLUGIN_PATH` from those children. Preserve the parent environment and pass through the usual environment for source runs and Windows.

**Acceptance examples**

- **Given** template `--open "{rom_path}" --profile "Portable Mode"` and ROM `D:\My ROMs\Summit.gba`, **when** launched, **then** the emulator receives four arguments after its executable, with the full path and `Portable Mode` each occupying one argument.
- **Given** a user Flatpak RetroArch configuration has a core and an old template, **when** play is requested, **then** Flatpak receives `run`, `--user`, `org.libretro.RetroArch`, `-L`, the core path, and the ROM path.
- **Given** a frozen Linux process has a bundled Qt plugin path and an original library path, **when** it launches an emulator, **then** the child receives the original library path with both Qt plugin overrides removed.
- **Given** process creation succeeds and saving play recency fails, **when** the action returns, **then** one emulator has been spawned and the UI does not report that startup failed.

## Open questions

- Should `.gcz` and `.gcm` be recognized during folder scans? Explicitly selected files can reach parts of the Dolphin support, but neither suffix has a folder detection mapping. Loose `.7z` is listed for Arcade and excluded by the folder scan.
- When several paths are indexed for one game, what rule should choose the launch copy or fall back from a missing path? There is no explicit user-facing tie-breaker.
- If a digest appears against more than one catalog game, should console agreement disambiguate it, or should the user choose?
- When a single-file scan is repeated for a path with a manual association, should it behave exactly like a changed-file folder scan if the user supplies a different console?
- Which CISO versions beyond v1, if any, should be supported? What diagnostic should users see for damaged PSP images that yield only a fallback digest?
- Should Windows launch preparation explicitly restore the host DLL search path in frozen builds? The established environment cleanup is Linux-specific. Windows support for early termination of Dolphin conversion also needs a platform-specific acceptance case.
- What disk quota or eviction policy should apply to successfully cached artwork? The observed limits cover payloads, decoded thumbnails, indexes, and retry intervals.