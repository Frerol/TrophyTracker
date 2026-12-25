"""Coordinated catalog, profile, event, and metadata work."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from ..domain import (AchievementOfTheWeek, Award, Completion, Console, Credentials, Game, GameDetail,
                      MetadataKind, ProfileStats)
from ..errors import Cancelled, NotFoundError, RateLimitError, RequestError, ValidationError
from ..foundation import Foundation
from ..jobs import Cancellation, JobContext, JobProgress
from .api import WebApi, utc_now
from .comments import COMMENT_LIMIT, KINDS, decode_comments
from .detail import decode_detail, detail_due
from .models import ActivityCard, ActivityResult, Comments, NowPlayingResult, SyncSummary
from .normalize import Row, api_time, definitions, digest_list, image_url, integer, object_response, rows, string
from .polling import activity, now_playing

if TYPE_CHECKING:
    from ..launch import LocalSession

_EVENTS = 101
_COMMENT_FRESHNESS = timedelta(minutes=10)
_COMMENT_CACHE = 64
_LIST_FRESHNESS = timedelta(days=30)
_BEATEN = {"beaten-softcore", "beaten-hardcore", "completed", "mastered"}
_REGULAR_AWARDS = {"Game Beaten", "Mastery/Completion"}


def _account_id(ctx: JobContext) -> int:
    if ctx.account_id is None:
        raise ValidationError("Select a saved account before synchronizing.")
    ctx.token.check()
    return ctx.account_id


def _id(row: Row, field: str = "ID") -> int:
    result = integer(row.get(field))
    if not result:
        raise RequestError(f"The Web API returned an invalid {field}.")
    return result


def _basic_game(row: Row, console_id: int, now: datetime) -> Game:
    return Game(_id(row), console_id, string(row.get("Title")) or "",
                image_url(row.get("ImageIcon")), bool(integer(row.get("NumAchievements"))),
                catalog_sync=now)


def _award(row: Row) -> Award:
    kind = string(row.get("AwardType"))
    console = integer(row.get("ConsoleID"))
    return Award(string(row.get("Title")) or "", image_url(row.get("ImageIcon")), kind,
                 console, api_time(row.get("AwardedAt")), console == _EVENTS or kind not in _REGULAR_AWARDS)


class Sync:
    def __init__(self, foundation: Foundation, api: WebApi,
                 rematch: Callable[[int, Cancellation], int],
                 *, clock: Callable[[], datetime] = utc_now) -> None:
        self._foundation = foundation
        self._api = api
        self._rematch = rematch
        self._clock = clock
        self._attempted_consoles: set[int] = set()
        self._comments: dict[tuple[str, int], Comments] = {}

    def _owner(self, ctx: JobContext, account_id: int) -> None:
        ctx.token.check()
        self._foundation.accounts.get(account_id)

    def _registry(self, ctx: JobContext, credentials: Credentials) -> tuple[int, ...]:
        ctx.report(JobProgress("Console registry"))
        consoles = tuple(Console(_id(row), string(row.get("Name")) or "")
                         for row in rows(self._api.get("API_GetConsoleIDs.php", credentials, {},
                                                      ctx.token, bulk=True), "Console registry"))
        ctx.token.check()
        self._foundation.catalog.save_registry(consoles)
        return tuple(dict.fromkeys(console.id for console in consoles))

    def refresh_registry(self, ctx: JobContext) -> tuple[int, ...]:
        credentials = self._foundation.accounts.credentials(_account_id(ctx))
        return self._registry(ctx, credentials)

    def _fetch_console(self, ctx: JobContext, credentials: Credentials, console_id: int) -> tuple[int, int]:
        self._owner(ctx, credentials.account.id)
        response = rows(self._api.get("API_GetGameList.php", credentials,
                                     {"i": console_id, "f": 1, "h": 1}, ctx.token, bulk=True),
                        "Console game lookup")
        now = self._clock()
        entries = tuple((_basic_game(row, console_id, now), digest_list(row.get("Hashes"), "Console hash lookup"))
                        for row in response)
        self._owner(ctx, credentials.account.id)
        self._foundation.catalog.save_console_list(console_id, entries, now)
        return len(entries), sum(bool(hashes) for _, hashes in entries)

    def _fetch_consoles(self, ctx: JobContext, credentials: Credentials, queue: tuple[int, ...],
                        *, for_matching: bool = False) -> SyncSummary:
        account_id = credentials.account.id
        catalog = self._foundation.catalog
        completed = games = values = failures = 0
        phase = "Console hashes" if for_matching else "Catalog"
        ctx.report(JobProgress(phase, 0, len(queue)))
        try:
            for console_id in queue:
                self._owner(ctx, account_id)
                if for_matching:
                    self._attempted_consoles.add(console_id)
                try:
                    game_count, hash_count = self._fetch_console(ctx, credentials, console_id)
                except RateLimitError:
                    raise
                except RequestError:
                    if not for_matching:
                        raise
                    failures += 1
                    break
                completed += 1
                games += game_count
                values += hash_count
                ctx.report(JobProgress(phase, completed, len(queue), catalog.console_name(console_id)))
            ctx.token.check()
        except (Cancelled, RequestError):
            if completed:
                self._rematch_saved(account_id)
            raise
        result = SyncSummary(consoles=completed, games=games, values=values, failures=failures)
        return self._rematch_result(ctx, account_id, result) if completed or for_matching else result

    def _lists_due(self, queue: tuple[int, ...]) -> tuple[int, ...]:
        catalog = self._foundation.catalog
        now = self._clock()
        return tuple(console_id for console_id in queue
                     if (checked := catalog.console_list_fetched_at(console_id)) is None
                     or not timedelta(0) <= now - checked < _LIST_FRESHNESS)

    def fetch_catalog(self, ctx: JobContext, console_ids: tuple[int, ...], *,
                      if_stale: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        queue = tuple(dict.fromkeys(console_ids))
        if if_stale:
            queue = self._lists_due(queue)
        if not queue:
            return SyncSummary()
        return self._fetch_consoles(ctx, self._foundation.accounts.credentials(account_id), queue)

    def combined(self, ctx: JobContext) -> SyncSummary:
        account_id = _account_id(ctx)
        credentials = self._foundation.accounts.credentials(account_id)
        self._registry(ctx, credentials)
        systems = self._foundation.catalog.system_console_ids(account_id)
        # The event list must be local before profile results can be saved for new events.
        queue = tuple(console for console in systems if console != _EVENTS) + (_EVENTS,)
        catalog = self._fetch_consoles(ctx, credentials, queue)
        self.profile(ctx)
        events = self._finish_events(ctx, credentials)
        return replace(catalog, new_events=events.new_events, failures=events.failures, notice=events.notice)

    def _completion_rows(self, credentials: Credentials, ctx: JobContext) -> Iterator[Row]:
        offset = 0
        account_id = credentials.account.id
        while True:
            self._owner(ctx, account_id)
            response = self._api.get("API_GetUserCompletionProgress.php", credentials,
                                     {"u": credentials.account.username, "c": 500, "o": offset},
                                     ctx.token, bulk=True)
            if isinstance(response, list):
                yield from rows(response, "Completion progress")
                return
            page = object_response(response, "Completion progress")
            items = rows(page.get("Results"), "Completion progress")
            yield from items
            offset += len(items)
            total = integer(page.get("Total"))
            if not items or total is None or offset >= total:
                return

    def profile(self, ctx: JobContext, *, force: bool = True) -> SyncSummary:
        account_id = _account_id(ctx)
        self._foundation.accounts.get(account_id)
        cached = self._foundation.progress.profile(account_id)
        if not force and cached is not None and not cached.is_stale(self._clock()):
            return SyncSummary()
        ctx.report(JobProgress("Profile", 0, 3))
        credentials = self._foundation.accounts.credentials(account_id)
        target = {"u": credentials.account.username}
        response = object_response(self._api.get("API_GetUserProfile.php", credentials, target,
                                                 ctx.token, bulk=True), "Profile")
        ctx.report(JobProgress("Profile", 1, 3))
        completion_rows = tuple(self._completion_rows(credentials, ctx))
        ctx.report(JobProgress("Profile", 2, 3))
        self._owner(ctx, account_id)
        awards = object_response(self._api.get("API_GetUserAwards.php", credentials, target,
                                               ctx.token, bulk=True), "Awards")
        visible = tuple(_award(row) for row in rows(awards.get("VisibleUserAwards"), "Visible awards"))
        now = self._clock()
        completions = []
        beaten = mastered = measured = 0
        total_percentage = 0.0
        with self._foundation.database.transaction():
            event_ids = {row.game.id for row in self._foundation.catalog.events(None)}
            for row in completion_rows:
                ctx.token.check()
                title = string(row.get("Title")) or ""
                award = string(row.get("HighestAwardKind"))
                game_id = _id(row, "GameID")
                completion = Completion.from_counts(game_id, integer(row.get("NumAwarded")),
                                                    integer(row.get("MaxPossible")), award, now)
                beaten += award in _BEATEN
                mastered += award == "mastered"
                if (completion.total and completion.unlocked is not None
                        and "[subset -" not in title.casefold()
                        and game_id not in event_ids and integer(row.get("ConsoleID")) != _EVENTS):
                    total_percentage += completion.percentage
                    measured += 1
                completions.append(completion)
        points = integer(response.get("TotalPoints")) or 0
        stats = ProfileStats(points, points, integer(response.get("TotalTruePoints")) or 0,
                             beaten, mastered, total_percentage / measured if measured else 0.0,
                             now, image_url(response.get("UserPic")))
        self._owner(ctx, account_id)
        self._foundation.progress.save_profile(account_id, stats, completions, visible)
        ctx.report(JobProgress("Profile", 3, 3))
        return SyncSummary(values=1)

    def game_detail(self, account_id: int, game_id: int, token: Cancellation, *,
                    force: bool = False) -> GameDetail:
        token.check()
        progress = self._foundation.progress
        cached = progress.game_detail(account_id, game_id)
        if cached is not None and not force and not detail_due(cached, self._clock()):
            return cached
        credentials = self._foundation.accounts.credentials(account_id)
        response = self._api.get("API_GetGameInfoAndUserProgress.php", credentials,
                                 {"u": credentials.account.username, "g": game_id}, token)
        game = self._foundation.catalog.game(game_id)
        event = game is not None and game.console_id == _EVENTS
        detail = decode_detail(response, game_id, self._clock(), token, event=event)
        token.check()
        progress.save_game_detail(account_id, game_id, detail)
        if event and detail.completion is None:
            prior = cached.completion if cached else progress.completion(account_id, game_id)
            if prior is not None and (cached is not None or prior.unlocked):
                detail = replace(detail, completion=prior)
        return detail

    def comments(self, account_id: int, kind: Literal["game", "achievement"], identifier: int,
                 token: Cancellation, *, force: bool = False) -> Comments:
        """Read the latest comments, kept in memory for a short while."""
        token.check()
        key = kind, identifier
        cached = self._comments.get(key)
        if cached is not None and not force and self._clock() - cached.checked_at < _COMMENT_FRESHNESS:
            return cached
        response = self._api.get("API_GetComments.php", self._foundation.accounts.credentials(account_id),
                                 {"t": KINDS[kind], "i": identifier, "c": COMMENT_LIMIT,
                                  "sort": "-submitted"}, token)
        comments = decode_comments(response, self._clock())
        token.check()
        if len(self._comments) >= _COMMENT_CACHE:
            self._comments.clear()
        self._comments[key] = comments
        return comments

    def events(self, ctx: JobContext) -> SyncSummary:
        credentials = self._foundation.accounts.credentials(_account_id(ctx))
        catalog = self._fetch_consoles(ctx, credentials, (_EVENTS,))
        result = self._finish_events(ctx, credentials)
        return replace(catalog, new_events=result.new_events, failures=result.failures, notice=result.notice)

    def _finish_events(self, ctx: JobContext, credentials: Credentials) -> SyncSummary:
        account_id = credentials.account.id
        self._owner(ctx, account_id)
        ctx.report(JobProgress("Events", 0, 1))
        progress = self._foundation.progress
        discovered = (row.game.id for row in self._foundation.catalog.events(None))
        notices = progress.finish_event_discovery(account_id, discovered, self._clock())
        try:
            data = object_response(self._api.get("API_GetAchievementOfTheWeek.php", credentials, {}, ctx.token),
                                   "Achievement of the Week")
        except RateLimitError as error:
            return SyncSummary(new_events=notices, failures=1, notice=str(error))
        except RequestError:
            return SyncSummary(new_events=notices, failures=1,
                               notice="Could not refresh the Achievement of the Week.")
        self._owner(ctx, account_id)
        achievement = data.get("Achievement")
        console = data.get("Console")
        game = data.get("Game")
        progress.save_achievement_of_the_week(AchievementOfTheWeek(
            string(achievement.get("Title")) if isinstance(achievement, dict) else None,
            string(game.get("Title")) if isinstance(game, dict) else None,
            string(console.get("Title")) if isinstance(console, dict) else None,
            api_time(data.get("StartAt")),
        ))
        ctx.report(JobProgress("Events", 1, 1))
        return SyncSummary(new_events=notices)

    def _median(self, game_id: int, credentials: Credentials,
                token: Cancellation) -> tuple[int | None, int | None]:
        response = object_response(self._api.get("API_GetGameProgression.php", credentials,
                                                 {"i": game_id, "h": 1}, token, bulk=True), "Hardcore median lookup")
        return (integer(response.get("MedianTimeToBeatHardcore")),
                integer(response.get("TimesUsedInHardcoreBeatMedian")))

    def _game_hashes(self, game_id: int, credentials: Credentials, token: Cancellation) -> tuple[str, ...]:
        response = object_response(self._api.get("API_GetGameHashes.php", credentials, {"i": game_id},
                                                 token, bulk=True), "Game hash lookup")
        return digest_list([row.get("MD5") for row in rows(response.get("Results", []), "Game hash lookup")],
                           "Game hash lookup")

    def _expanded(self, game_id: int, credentials: Credentials, token: Cancellation) -> bool:
        catalog = self._foundation.catalog
        response = object_response(self._api.get("API_GetGameExtended.php", credentials, {"i": game_id},
                                                 token, bulk=True), "Game details")
        achievements = definitions(response.get("Achievements"), game_id)
        token.check()
        if not achievements:
            return False
        if _id(response) != game_id:
            raise RequestError("Game details returned a different game ID.")
        console_id = _id(response, "ConsoleID")
        title = string(response.get("Title")) or ""
        try:
            seconds, samples = self._median(game_id, credentials, token)
        except RateLimitError:
            raise
        except RequestError:
            catalog.record_failure(game_id, MetadataKind.MEDIAN, self._clock())
            raise
        hashes = self._game_hashes(game_id, credentials, token)
        token.check()
        now = self._clock()
        game = Game(game_id, console_id, title, image_url(response.get("ImageIcon")), detail_sync=now)
        with self._foundation.database.transaction(write=True):
            catalog.save_games((game,))
            catalog.save_achievements(game_id, (item[0] for item in achievements))
            catalog.record_median(game_id, seconds, samples, now)
            catalog.replace_hashes(game_id, hashes, now)
        return bool(hashes)

    def _backfill(self, ctx: JobContext, kind: MetadataKind, *, force: bool,
                  expanded: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        credentials = self._foundation.accounts.credentials(account_id)
        catalog = self._foundation.catalog
        queue = catalog.backfill_queue(account_id, kind, self._clock(), force=force)
        phase = "Hashes" if kind == MetadataKind.HASHES else "Hardcore median time to beat"
        ctx.report(JobProgress(phase, 0, len(queue)))
        values = failures = 0
        for index, game_id in enumerate(queue, 1):
            self._owner(ctx, account_id)
            try:
                if expanded:
                    values += self._expanded(game_id, credentials, ctx.token)
                elif kind == MetadataKind.HASHES:
                    hashes = self._game_hashes(game_id, credentials, ctx.token)
                    ctx.token.check()
                    catalog.replace_hashes(game_id, hashes, self._clock())
                    values += bool(hashes)
                else:
                    seconds, samples = self._median(game_id, credentials, ctx.token)
                    ctx.token.check()
                    catalog.record_median(game_id, seconds, samples, self._clock())
                    values += seconds is not None
            except RateLimitError:
                raise
            except RequestError:
                ctx.token.check()
                catalog.record_failure(game_id, kind, self._clock())
                failures += 1
            ctx.report(JobProgress(phase, index, len(queue), f"Game {game_id}"))
        return SyncSummary(games=len(queue), values=values, failures=failures)

    def _rematch_result(self, ctx: JobContext, account_id: int, result: SyncSummary) -> SyncSummary:
        self._owner(ctx, account_id)
        ctx.report(JobProgress("Rechecking unmatched ROMs"))
        rematched = self._rematch(account_id, ctx.token)
        unmatched = sum(copy.game_id is None for copy in self._foundation.roms.copies(account_id))
        return replace(result, rematched=rematched, remaining_unmatched=unmatched)

    def _rematch_saved(self, account_id: int) -> None:
        try:
            self._rematch(account_id, Cancellation())
        except NotFoundError:
            # The originating account may have been removed during the request.
            pass

    def hashes(self, ctx: JobContext, *, expanded: bool = False, force: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        try:
            result = self._backfill(ctx, MetadataKind.HASHES, expanded=expanded, force=force)
        except RateLimitError:
            self._rematch_saved(account_id)
            raise
        return self._rematch_result(ctx, account_id, result)

    def medians(self, ctx: JobContext, *, force: bool = False) -> SyncSummary:
        return self._backfill(ctx, MetadataKind.MEDIAN, force=force)

    def console_hashes(self, ctx: JobContext, *, automatic: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        credentials = self._foundation.accounts.credentials(account_id)
        queue = self._foundation.catalog.missing_hash_consoles(account_id)
        if automatic:
            queue = self._lists_due(tuple(console for console in queue if console not in self._attempted_consoles))
        return self._fetch_consoles(ctx, credentials, queue, for_matching=True)

    def activity(self, account_id: int, token: Cancellation, *,
                 previous: ActivityResult | None = None,
                 publish: Callable[[ActivityCard], None] | None = None) -> ActivityResult:
        return activity(self._foundation, self._api, self._clock, account_id, token, previous, publish)

    def now_playing(self, account_id: int, token: Cancellation, *,
                    local: LocalSession | None = None,
                    previous: NowPlayingResult | None = None) -> NowPlayingResult:
        return now_playing(self._foundation, self._api, self._clock, account_id, token, local, previous)
