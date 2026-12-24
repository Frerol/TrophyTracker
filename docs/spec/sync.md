# TrophyTracker functional specification — RetroAchievements sync

## Authentication, pacing, and errors

- **SYNC-01 MUST** Send JSON Web API requests as HTTPS GETs to `https://retroachievements.org/API`. Include the selected account’s saved username as `z` and Web API key as `y` on every request. For endpoints that accept a target username, send it separately as `u`. Looking up a followed user uses the selected account’s credentials.
- **SYNC-02 MUST** Use a 10-second request timeout and space Web API request starts at least 300 milliseconds apart across the application instance. Bulk sync, activity refresh, Now Playing, and retries share this spacing. Network work and pacing delays must leave the UI responsive.
- **SYNC-03 MUST** Interpret HTTP 429 as rate limiting. Accept `Retry-After` as seconds or an HTTP date, cap the resulting delay at 120 seconds, and defer subsequent Web API requests from all callers until the applicable delay expires. Missing, invalid, or expired hints supply no additional delay.
- **SYNC-04 MUST** For catalog, hash, median, profile, and event sync requests, allow up to four attempts when rate limited. The waits before the three retries are 1, 2, and 4 seconds, each increased to the capped server delay if that delay is longer. Both pacing and retry waits must be cancellable. Transport errors and other HTTP errors receive no automatic retry under this rule. If rate limiting persists, apply the operation’s failure behavior.
- **SYNC-05 MUST** Treat HTTP 401 as an invalid-credentials error and HTTP 429 as a rate-limit error. Treat other unsuccessful HTTP responses, transport failures, invalid JSON, and a truthy top-level `Error` as request failures. Report enough context to identify the failed operation and distinguish authentication, rate limiting, and ordinary failure.
- **SYNC-06 MUST** Keep the API key out of logs and user-visible diagnostics. Log the endpoint name without the authenticated query string. Sanitize transport error details and suppress any underlying exception details or traceback that can expose the authenticated URL. For a normal-length key, replace literal occurrences in diagnostic text with a redaction marker.
- **SYNC-07 SHOULD** Treat API timestamps without an offset as UTC and accept both space-separated and ISO 8601 date-times with offsets. Resolve relative avatar and game image paths against `https://i.retroachievements.org`.

**Acceptance examples**

- Given a catalog request starts at 12:00:00.000, when an activity request is ready 100 milliseconds later, then it starts at or after 12:00:00.300.
- Given a hash request receives a 429 with a 10-second hint, when the hash retry and an activity request are both ready, then neither starts during that 10-second delay. Given four consecutive 429s without hints, then the hash operation makes four attempts with waits of at least 1, 2, and 4 seconds.
- Given a network exception contains a URL with a fixture API key in `y`, when the request fails, then the endpoint and failure are diagnosable and the key is absent from the UI, log text, and logged exception chain.

## Web API request and response contract

All parameters below are in addition to `z` and `y`.

| Requirement | Endpoint | Parameters | Response fields consumed |
| --- | --- | --- | --- |
| **SYNC-08 MUST** | `API_GetConsoleIDs.php` | None | Array entries use `ID` and `Name`. |
| **SYNC-09 MUST** | `API_GetGameList.php` | `i` = console ID, `f=1` for achievement-enabled games. Add `h=1` for console-wide hash fetches. | Array entries use `ID`, `Title`, `ImageIcon`, and `NumAchievements`, with a missing count treated as zero. With `h=1`, also use `Hashes`, treating an absent or empty list as empty and ignoring blank entries. The request identifies the console. |
| **SYNC-10 MUST** | `API_GetGameExtended.php` | `i` = game ID | Read `ID`, `Title`, `ConsoleID`, `ImageIcon`, and `Achievements`. The achievement map uses achievement IDs as keys. Read each entry’s `Title`, `Description`, `Points`, and `BadgeName`. The number of entries gives the set size for this lookup. |
| **SYNC-11 MUST** | `API_GetGameHashes.php` | `i` = game ID | Read each `Results[].MD5`. An absent or empty `Results` means no hashes were returned. |
| **SYNC-12 MUST** | `API_GetGameProgression.php` | `i` = game ID, `h=1` | Read `MedianTimeToBeatHardcore` in seconds and `TimesUsedInHardcoreBeatMedian` as its sample count. Both can be absent. |
| **SYNC-13 MUST** | `API_GetUserProfile.php` | `u` = selected username | Use `TotalPoints`, `TotalTruePoints`, and `UserPic` for profile display. `RichPresenceMsg` and `LastGameID` can also be read, with live activity sourced from the summary endpoint. |
| **SYNC-14 MUST** | `API_GetUserCompletionProgress.php` | `u` = selected username, `c=100`, `o` = zero-based offset | Read `Results`, `Total`, and each row’s `GameID`, `Title`, `HighestAwardKind`, `NumAwarded`, and `MaxPossible`. Start at offset zero and advance by the number received. Finish at `Total`, on an empty page, or after the current page if `Total` is absent. Accept a bare array as a complete response. |
| **SYNC-15 MUST** | `API_GetUserAwards.php` | `u` = selected username | Read `VisibleUserAwards` entries. `Title` and `ImageIcon` identify the displayed award. `AwardType` and `ConsoleID` classify it. `AwardedAt` is available as a timestamp and has no required display role. |
| **SYNC-16 MUST** | `API_GetUsersIFollow.php` | `c=30`, `o=0` | Use `Results[].User` to build the feed roster. The response can also supply `ULID`, `Points`, `PointsSoftcore`, and `IsFollowingMe`. Those fields do not determine inclusion or ordering. |
| **SYNC-17 MUST** | `API_GetUserSummary.php` | `u` = target username, `g=1`, `a=1` | Read `UserPic`, `RichPresenceMsg`, `RichPresenceMsgDate`, `LastGameID`, and `LastGame.Title`, `LastGame.ConsoleName`, and `LastGame.ImageIcon` when available. |
| **SYNC-18 MUST** | `API_GetGameInfoAndUserProgress.php` | `u` = target username, `g` = game ID | For event and activity progress, read `NumAwardedToUser` and `NumAchievements`, with absent counts defaulting to zero. `UserTotalPlaytime` is optional and measured in seconds. The response also provides `Title` and optionally `ConsoleName`. For achievement detail, read `Title` and the `Achievements` map. Each entry can supply `ID`, `Flags`, `Title`, `Description`, `Points`, `DateEarned`, and `DateEarnedHardcore`. Use the map key when `ID` is absent. |
| **SYNC-19 MAY** | `API_GetUserRecentAchievements.php` | `u` = target username, `m` = lookback in minutes | For a separate recent-unlock lookup, use array fields `Date`, `GameID`, `GameTitle`, `GameIcon`, `ConsoleName`, `Points`, and `TrueRatio`. The Recent Activity feed and Now Playing require no call to this endpoint. |

**Acceptance examples**

- Given completion progress reports `Total=126` and returns 100 rows at offset zero, when profile sync continues, then it requests offset 100 and includes the remaining 26 rows in the statistics.
- Given an activity card for followed user `FernArc` under the account `MapleArc`, when the app looks up game 843, then it uses `z=MapleArc`, `u=FernArc`, and `g=843`, with MapleArc’s key.
- Given a console-wide hash fetch for console 27, when the request is sent, then its parameters include `i=27`, `f=1`, and `h=1`, and hashes are read from the game-list entries.

## Catalog, ROM hashes, and median time

- **SYNC-20 MUST** Run the combined sync in this order: full catalog, selected account profile and awards, selected account event progress. The catalog phase refreshes the console registry and retrieves basic game metadata by console. The combined action does not schedule hash or median backfills or fetch achievement definitions for every game. Catalog browsing and filtering use the local catalog.
- **SYNC-21 MUST** Retain basic metadata by RetroAchievements game ID, including title, console, icon, and whether the achievement count is positive. A basic refresh must preserve previously obtained detail. Use `https://retroachievements.org/game/{game_id}` for the external game page. The browsable game catalog and its bulk hash and median queues exclude games without achievements, Events console `101`, Standalone console `102`, and titles containing `[Subset` case-insensitively.
- **SYNC-22 SHOULD** Recognize leading tilde-delimited title tags for hack, homebrew, demo, and prototype, ignoring case and surrounding whitespace. Treat titles without a recognized leading tag as retail.
- **SYNC-23 MUST** Offer a catalog-wide hashes-only backfill and an optional expanded mode. The default uses one lookup per eligible game. Expanded mode fetches game details, hardcore median, and hashes, using three requests per game before retries. If the detail lookup reports no achievement set, skip that game’s expanded update. Store the achievement definitions alongside the expanded game metadata.
- **SYNC-24 MUST** Offer a separate median backfill. Describe a published value as the hardcore median time to beat and retain its sample count when provided. A missing duration means no published value. Count games with published durations in the result.
- **SYNC-25 MUST** For both backfills, prioritize games matched to installed ROMs, then other games on consoles represented by installed ROMs, then the rest. Use ascending game ID within each priority tier. By default, skip populated values, suppress rechecking a successful empty response for 30 days, and allow failed or unattempted items to be retried on the next run. At 30 days an empty response is eligible again. A force refresh, if exposed, must bypass this selection by freshness.
- **SYNC-26 MUST** Replace a game’s known hash list on a successful fetch, including when the response is empty. Compare hashes case-insensitively. Repeating the fetch must not accumulate copies from earlier runs. A failed lookup must preserve usable cached data. During a per-game backfill, continue after an individual lookup failure and report the count of games that returned a usable result.
- **SYNC-27 MUST** Support the console-wide hash fetch for library matching. A console is eligible when the selected account has an unmatched ROM with a computed hash and there are no cached catalog hashes for the console. Fetch each eligible console in one catalog request before retries and keep each completed console’s results. Attempt each eligible console automatically at most once per application session after scanning, with a manual retry available from the unmatched library view.
- **SYNC-28 MUST** Recheck previously indexed unmatched ROMs after a completed hash backfill, and after a console-wide fetch that stops after saving some consoles. A user must be able to benefit from the new hashes without rescanning the original folders.

**Acceptance examples**

- Given an installed game, another game on that console, and a game on an unrepresented console, when a median backfill starts, then those three are attempted in that order.
- Given game 804 returned no hashes 29 days ago and game 805’s request failed yesterday, when the normal backfill runs, then it skips 804 and tries 805. At age 30 days, 804 is eligible.
- Given an indexed ROM has hash `aa12` and a successful console response supplies `AA12` for game 806, when the fetch finishes, then the existing ROM becomes matched without a folder scan.

## Profile, completion, and awards

- **SYNC-29 MUST** Refresh profile points and avatar, all pages of completion progress, and visible awards for the selected account. Use `TotalPoints` for the displayed points and hardcore points and `TotalTruePoints` for RetroRatio-weighted points. Missing point totals default to zero. Publish a new successful profile refresh time only once the profile, progress, and awards requests have succeeded.
- **SYNC-30 MUST** Count a game as beaten when `HighestAwardKind` is `beaten-softcore`, `beaten-hardcore`, `completed`, or `mastered`. Count it as mastered only for `mastered`. Mastered games contribute to both totals. A missing award supplies no beaten or mastered classification. Achievement percentage alone confers neither classification.
- **SYNC-31 MUST** Compute individual game completion as 100 times `NumAwarded` divided by `MaxPossible`, using zero percent when either an earned count or a nonzero total is unavailable. Display earned and possible achievement counts when meaningful. Associate per-game results only with known local catalog games, while including eligible remote rows in the profile aggregates even when the catalog has no matching game.
- **SYNC-32 MUST** Compute profile average completion as the unweighted arithmetic mean of per-game percentages across all completion pages. Include rows with an earned count and a nonzero possible count, including earned counts of zero. Exclude titles containing the RetroAchievements subset marker `[Subset -`. Report zero percent if no rows qualify. Apply this subset exclusion only to the average. Home displays the average to one decimal place.
- **SYNC-33 MUST** Display visible awards as owned by the account and classify them as regular badges or event awards. An award is regular when `AwardType` is `Game Beaten` or `Mastery/Completion` and its console is not the Events console. The Events console takes precedence over those labels. Other or missing award types fall into the event-award category.
- **SYNC-34 MUST** On account activation, refresh a profile opportunistically when the last successful profile sync is absent, at least six hours old, or produced under superseded statistics rules. Use the cached profile while it is fresh. Explicit profile sync bypasses the freshness window. Show freshness as never synced, just now for less than one minute, whole minutes for less than one hour, whole hours for less than 24 hours, or the sync date thereafter.

**Acceptance examples**

- Given one mastered game, one completed game, one beaten-softcore game, and one game at 100% with no award, when the profile is computed, then it shows three beaten and one mastered.
- Given rows at 1 of 2, 9 of 10, and 0 of 8 for a title containing `[Subset -`, when profile average is calculated, then it is 70.0%. The subset can still contribute to the award counts.
- Given a visible `Game Beaten` award for console `101`, when awards are displayed, then it appears under event awards. Given a profile synced 5 hours 59 minutes ago with current statistics rules, when the account is activated, then cached data is used. An explicit sync starts a refresh.

## Event progress and new-event notices

- **SYNC-35 MUST** Treat community events as games on console `101`. Refresh the event list and request each listed event’s progress for the selected account. Show unknown counts before event progress has been obtained. For a successful lookup, show earned and total achievements and derive percentage using the same zero-total rule as game progress.
- **SYNC-36 MUST** Keep successful event progress when an individual event lookup fails and continue through the remaining events. Events with at least one unlock appear first, ordered by decreasing completion ratio. Break ties by title case-insensitively and list all remaining events alphabetically. Event entries link to their RetroAchievements game pages.
- **SYNC-37 MUST** Identify a new event by an event ID newly added during a sync with event discovery. A change in title, progress, or award status does not make a known ID new. Discovery must include event IDs first seen during the catalog phase of the same combined run.
- **SYNC-38 MUST** After successful discovery, record at most one unread in-app notice per account and event ID, including the event title. Show the unread count on Home and in the Events view. In the Events view, identify unread rows and summarize up to three event titles plus the count of remaining unread events. Provide a control to mark all event notices for that account read. A repeat sync must not recreate a notice that has already been read.

**Acceptance examples**

- Given event 910 was already known and event 911 first appears in the combined run’s catalog phase, when the event phase succeeds, then event 911 is eligible for a notice and event 910 is not.
- Given an account has four unread event notices, when the Events view opens, then it displays four unread, names up to three, and marks the four rows as new. When the user marks them read and syncs the same IDs again, then the unread count stays at zero.
- Given event A has four of five unlocks, event B has two of three, and event C has no progress, when the list is displayed, then it orders A, B, C.

## Job exclusivity, cancellation, and account changes

- **SYNC-39 MUST** Allow at most one coordinated job per application instance. Coordinated jobs include combined sync, manual and opportunistic profile sync, hash and median backfills, console-wide hash fetches, library scans, and library rehashes. When a manual action conflicts, indicate the running job and leave the requested action unstarted. Recent Activity and Now Playing may run concurrently with a coordinated job, sharing the Web API rate budget.
- **SYNC-40 MUST** Show active phase and progress where totals are known. In combined sync, show catalog progress by console, then the profile phase, then event progress by event. In backfills, show completed work against the eligible queue. Distinguish completion, failure, and cancellation. Allow another coordinated job to start after any of these outcomes.
- **SYNC-41 MUST** Stop scheduling new work when a cancellation or shutdown is requested. Observe cancellation while waiting for request pacing or retry backoff and between work items. An in-flight request may finish subject to its timeout. Preserve work already saved. Rerunning a hash or median backfill must resume through normal eligibility rules without requiring a separate checkpoint or restarting the completed queue.
- **SYNC-42 MUST** Bind account-specific requests and results to the account that initiated them. Discard superseded activity and Now Playing results after account changes. If the initiating account is deleted during a sync, do not recreate it or publish its profile, progress, or notices under another account. Stop account-specific event work once removal is detected.

**Acceptance examples**

- Given a library scan is running, when the user requests a combined sync from Home, then no combined sync starts and the UI identifies the scan as the blocker. An activity poll may still run.
- Given six of ten hash lookups have saved results and the seventh is in a retry wait, when shutdown requests cancellation, then the wait stops without another request. On restart, the saved games are skipped and missing or failed games remain eligible.
- Given an event lookup for account A is in flight when A is deleted and B is selected, when the response arrives, then it produces no progress or unread notice for B and does not recreate A.

## Recent Activity

- **SYNC-43 MUST** Fetch the selected account and up to 30 followed users. Process the selected account first and deduplicate usernames case-insensitively. Obtain a summary for each unique user and fetch game progress only when the summary has a last-game ID. Use the last played game and rich-presence time as the activity source.
- **SYNC-44 MUST** Order cards by last-seen timestamp descending, with users of unknown last-seen time last. Keep entries regardless of recency. Show username, avatar if available, last-seen time if available, last game with console and icon when available, and rich presence or an indication that there is no recent activity. Display last-seen time to the minute in UTC. Show achievement counts when available and positive playtime as hours and whole minutes. When no last game is reported, omit game progress.
- **SYNC-45 MUST** Attempt a visible Home refresh when due, with a base interval of three minutes. Allow initial results to appear progressively and keep existing cards visible during periodic refresh. Allow only one activity refresh in flight. Clear the previous account’s display and refresh cadence on account change. Activity status is session data, with images independently cacheable.
- **SYNC-46 MUST** If the following list fails for an ordinary reason, continue with the selected account. If a summary fails, continue with the other users. If only game progress fails, use the fresh summary and retain earlier progress for the same game when available. Retain previously displayed entries for failed users or an unavailable following list and identify partial results. Authentication and rate limiting terminate the current fetch. On complete failure, keep the last available feed and indicate the refresh failed, or show an unavailable state if nothing is available. Double the interval after either a partial or complete failure up to 25 minutes, and restore three minutes after a full success.

**Acceptance examples**

- Given the selected user also appears in the follow list with different capitalization, and another user has played more recently without earning an achievement, when the feed refreshes, then the selected user appears once and the other user appears first.
- Given a card previously showed 6 of 12 achievements for a game and the next game-progress lookup fails while the summary succeeds for the same game, when the feed updates, then the new presence is shown alongside the retained counts and a partial-refresh indication. The next interval is six minutes. A subsequent full success restores three minutes.

## Now Playing

- **SYNC-47 MUST** Refresh Now Playing at most once concurrently and normally once every 60 seconds while visible, with an active account and a window that is not minimized. Support immediate manual refresh and refresh after a successful local launch. A forced refresh requested during an in-flight refresh may be deferred until it finishes. Make at most two Web API requests per refresh: selected-user summary, then game progress when a game ID is available.
- **SYNC-48 MUST** Use a tracked local launch as evidence of an active local game. Accept a RetroAchievements last game as recent when its last-seen timestamp is at most 10 minutes old and no later than the time of the check. When a local game is running, prefer recent RetroAchievements activity only if its timestamp is at or after the local session’s start. This can identify a switch to a different game within the same emulator. Distinguish local play from recent remote activity in the panel.
- **SYNC-49 MUST** Show an account-selection state without an account, a checking state before a result, and an inactive state when neither source provides a current game. With an active local game lacking a catalog ID, show its title and guidance to match the ROM if no qualifying remote game supplies an ID. With a game ID but no core achievement set, indicate that achievement tracking is unavailable for that game.
- **SYNC-50 MUST** For live progress, include core achievements with `Flags` equal to numeric or string `3`, treating absent `Flags` as core. Prefer `DateEarnedHardcore` over `DateEarned` when both are present, and display the corresponding hardcore status. Without either date, the achievement is locked. Use the progress response title when available and fall back to a label identifying the game ID.
- **SYNC-51 MUST** Show locked and unlocked lists, with unlocked entries newest first. Show unlocked versus total core achievements, percent to one decimal place, earned versus possible points, and the hardcore unlock count. Make the achievement description available. On successive results for the same game, surface up to three newly detected unlock titles, including a change from softcore to hardcore. The first result for a game establishes the comparison baseline.
- **SYNC-52 MUST** Save the obtained definitions, observed unlocks, and game completion for the selected account when the game is already in the local catalog. Updating those counts must preserve award classification from profile sync. An uncataloged game’s achievements can still be shown live.
- **SYNC-53 MUST** On refresh failure, preserve the previous display and show the failure and next retry interval. Double the automatic interval after each failure up to 15 minutes. Reset to 60 seconds after success. Live polling uses this interval backoff rather than a multi-attempt bulk-sync retry.

**Acceptance examples**

- Given a local session started at 14:00 UTC and the check is at 14:05, when the summary reports a different game last seen at 13:59, then the local game remains selected. When the summary instead reports 14:03, then the remote game is selected and its achievements are fetched.
- Given a response contains one core hardcore unlock, one core locked achievement, and one unofficial unlock, when progress is rendered, then it shows 1 of 2 and 50.0%, with one hardcore unlock. If the locked achievement appears as newly earned in the next result for the same game, then its title is surfaced.
- Given the last successful result is visible and the next automatic refresh times out, when the failure is shown, then the game and counts stay visible and the next interval is two minutes.

## Open questions

- What server-side hourly or burst quotas should be documented as contractual? The local evidence provides application pacing and observed rate limiting, with no verified numeric server quota.
- Should an initial import generate a notice for every discovered event, or establish a silent baseline? Should events saved by an interrupted run remain eligible for a notice on the next successful run? Discovery during a combined sync should cover the whole run, even when the catalog phase has already saved the IDs.
- Which explicit award types does RetroAchievements use for site awards, and should those have their own category? Should awards that disappear from `VisibleUserAwards` be removed from the local display?
- Does RetroAchievements use `NumAwarded` for average completion when a profile has mixed softcore and hardcore progress? Should event or standalone rows affect the average, and should awarded subsets count toward beaten and mastered totals?
- How should future `HighestAwardKind` values, malformed timestamps, or contradictory achievement counts be handled? The known award tiers and valid timestamp formats are specified above.