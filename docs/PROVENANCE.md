# Provenance

This repository was started on 2026-12-23 to replace an application derived
from RetroCheevos, whose repository carries no license.

- Specification team: AI agents (Codex, DeepSeek V4.1 Flash) with read-only
  access to the earlier application, coordinated by Claude, which had also read
  it. They wrote the functional documents in `docs/spec/`, without code.
- Implementation team: new AI sessions (Codex, DeepSeek V4.1 Flash) that
  receive only this repository. They run in a sandbox where the earlier
  project, its history and saved agent sessions are not mounted.
- The coordinator (Claude) reviews results by behavior, tests and automated
  similarity reports. Until 2026-12-25 it did not write application code here.
  Since that date the maintainer allows it. It had read the earlier application
  before this repository was started, so its changes follow the same rule: they
  come from the specification and public documentation, never from the earlier
  code. Its commits carry a `Co-Authored-By: Claude` line, as do the commits in
  which it records work done by the implementation sessions.

Limits: the implementation sessions have network access to reach their model
providers, so not using public copies of the earlier code relies on the rules
in `AGENTS.md`. Models may also have seen public code during training. This
record documents the process; it is not a legal opinion.

## Files from other sources

- `assets/consoles/`: console icons from
  [ZXTune System Icons](https://zxtune.com/system-icons), LGPL-3.0, with a
  notice. Four came with the interface design. The others were downloaded
  unmodified on 2026-12-25.
- `docs/design/`: interface design supplied by the maintainer, with the same
  icons.

## Files brought from the earlier project

- `assets/branding/`: icons, wordmark and illustration created for TrophyTracker
  by its maintainer; none existed in RetroCheevos.
  On 2026-12-24 the icons were redrawn with cut-out openings and the
  `trophytracker-logo*` files were added, with original pixel lettering.
- `assets/fonts/`: Inter and Space Grotesk, SIL Open Font License (texts included).
- `tools/rahasher/`: RetroAchievements' RAHasher, GPL-3.0, with its license and
  source notices. It runs as a separate program.
