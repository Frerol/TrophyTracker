# Working rules

This is an independent implementation of TrophyTracker, a RetroAchievements
desktop companion for Linux and Windows (Python 3.12+, PySide6, SQLite).

## Clean-room rules

- The only product reference is `docs/spec/`. Implement behavior from it.
- Never open, search for, download or reproduce the source of the earlier
  TrophyTracker application or of RetroCheevos, in any copy, repository,
  package, release or cached session. If you recognize or remember such code,
  do not use it.
- Use public documentation for libraries, file formats and the
  RetroAchievements API. Do not copy code from other projects.
- If the specification is ambiguous, choose sensibly and record the choice in
  `docs/DECISIONS.md`. Do not look for the earlier implementation.
- Design names, structure, schema, UI wording and tests yourself.

## Engineering rules

- All code, UI text and documentation are in English.
- No blocking work on the UI thread. The UI never calls the network directly.
- Never log API keys or put them in error messages.
- Tests use `unittest`, temporary data and fake network/vault backends. They
  must never touch the real home directory, credential vault or internet.
- Reference the requirement IDs a test covers (for example `LIB-12`).
- Keep modules focused; type-annotate public functions.
- Do not add a license or claim one; the maintainer decides that.
