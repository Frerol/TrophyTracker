"""Coordinated catalog, profile, event, and metadata work."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from ..domain import Award, Completion, Console, Credentials, Game, GameDetail, MetadataKind, ProfileStats
from ..errors import Cancelled, RequestError, ValidationError
from ..foundation import Foundation
from ..jobs import Cancellation, JobContext, JobProgress
from .api import WebApi, utc_now
from .detail import decode_detail, detail_due
from .models import ActivityCard, ActivityResult, NowPlayingResult, SyncSummary
from .normalize import Row, api_time, definitions, digest_list, image_url, integer, object_response, rows, string
from .polling import activity, now_playing

if TYPE_CHECKING:
    from ..launch import LocalSession

_EVENTS = 101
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

    def _owner(self, ctx: JobContext, account_id: int) -> None:
        ctx.token.check()
        self._foundation.accounts.get(account_id)

    def _game_list(self, console_id: int, credentials: Credentials, token: Cancellation,
                   *, hashes: bool = False) -> tuple[Row, ...]:
        params = {"i": console_id, "f": 1}
        if hashes:
            params["h"] = 1
        return rows(self._api.get("API_GetGameList.php", credentials, params, token, bulk=True),
                    "Console game lookup")

    def combined(self, ctx: JobContext) -> SyncSummary:
        account_id = _account_id(ctx)
        credentials = self._foundation.accounts.credentials(account_id)
        catalog = self._foundation.catalog
        ctx.report(JobProgress("Catalog"))
        consoles = tuple(Console(_id(row), string(row.get("Name")) or "")
                         for row in rows(self._api.get("API_GetConsoleIDs.php", credentials, {},
                                                      ctx.token, bulk=True), "Console registry"))
        ctx.token.check()
        catalog.save_consoles(consoles)
        event_ids: set[int] = set()
        total_games = 0
        ctx.report(JobProgress("Catalog", 0, len(consoles)))
        for index, console in enumerate(consoles, 1):
            self._owner(ctx, account_id)
            game_rows = self._game_list(console.id, credentials, ctx.token)
            now = self._clock()
            games = tuple(_basic_game(row, console.id, now) for row in game_rows)
            ctx.token.check()
            catalog.save_games(games)
            total_games += len(games)
            if console.id == _EVENTS:
                event_ids.update(game.id for game in games)
            ctx.report(JobProgress("Catalog", index, len(consoles), console.name))
        self.profile(ctx)
        result = self._events(ctx, credentials, event_ids)
        return replace(result, consoles=len(consoles), games=total_games)

    def _completion_rows(self, credentials: Credentials, ctx: JobContext) -> Iterator[Row]:
        offset = 0
        account_id = credentials.account.id
        while True:
            self._owner(ctx, account_id)
            response = self._api.get("API_GetUserCompletionProgress.php", credentials,
                                     {"u": credentials.account.username, "c": 100, "o": offset},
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
        detail = decode_detail(response, game_id, self._clock(), token)
        token.check()
        progress.save_game_detail(account_id, game_id, detail)
        return detail

    def events(self, ctx: JobContext) -> SyncSummary:
        account_id = _account_id(ctx)
        return self._events(ctx, self._foundation.accounts.credentials(account_id), set())

    def _events(self, ctx: JobContext, credentials: Credentials, catalog_ids: set[int]) -> SyncSummary:
        account_id = credentials.account.id
        catalog = self._foundation.catalog
        progress = self._foundation.progress
        self._owner(ctx, account_id)
        ctx.report(JobProgress("Events"))
        event_rows = self._game_list(_EVENTS, credentials, ctx.token)
        now = self._clock()
        games = tuple(_basic_game(row, _EVENTS, now) for row in event_rows)
        self._owner(ctx, account_id)
        with self._foundation.database.transaction(write=True):
            if not any(console.id == _EVENTS for console in catalog.consoles()):
                catalog.save_consoles((Console(_EVENTS, "Events"),))
            catalog.save_games(games)
        failures = 0
        ctx.report(JobProgress("Events", 0, len(games)))
        for index, game in enumerate(games, 1):
            self._owner(ctx, account_id)
            try:
                response = object_response(self._api.get(
                    "API_GetGameInfoAndUserProgress.php", credentials,
                    {"u": credentials.account.username, "g": game.id}, ctx.token, bulk=True),
                    "Event progress")
            except RequestError:
                failures += 1
            else:
                self._owner(ctx, account_id)
                completion = Completion.from_counts(game.id, integer(response.get("NumAwardedToUser")) or 0,
                                                    integer(response.get("NumAchievements")) or 0,
                                                    synced_at=self._clock())
                progress.save_completions(account_id, (completion,))
            ctx.report(JobProgress("Events", index, len(games), game.title))
        self._owner(ctx, account_id)
        discovered = catalog_ids | {game.id for game in games}
        # A prior interrupted catalog run may already have stored undiscovered events.
        discovered.update(row.game.id for row in catalog.events(None))
        notices = progress.finish_event_discovery(account_id, discovered, self._clock())
        return SyncSummary(games=len(games), values=len(games) - failures,
                           failures=failures, new_events=notices)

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

    def hashes(self, ctx: JobContext, *, expanded: bool = False, force: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        result = self._backfill(ctx, MetadataKind.HASHES, expanded=expanded, force=force)
        return self._rematch_result(ctx, account_id, result)

    def medians(self, ctx: JobContext, *, force: bool = False) -> SyncSummary:
        return self._backfill(ctx, MetadataKind.MEDIAN, force=force)

    def console_hashes(self, ctx: JobContext, *, automatic: bool = False) -> SyncSummary:
        account_id = _account_id(ctx)
        credentials = self._foundation.accounts.credentials(account_id)
        catalog = self._foundation.catalog
        queue = tuple(console for console in catalog.missing_hash_consoles(account_id)
                      if not automatic or console not in self._attempted_consoles)
        completed = games = values = failures = 0
        ctx.report(JobProgress("Console hashes", 0, len(queue)))
        try:
            for index, console_id in enumerate(queue, 1):
                self._owner(ctx, account_id)
                self._attempted_consoles.add(console_id)
                try:
                    response = self._game_list(console_id, credentials, ctx.token, hashes=True)
                    now = self._clock()
                    entries = tuple((_basic_game(row, console_id, now),
                                     digest_list(row.get("Hashes"), "Console hash lookup")) for row in response)
                except RequestError:
                    failures += 1
                    break
                self._owner(ctx, account_id)
                with self._foundation.database.transaction(write=True):
                    if not any(console.id == console_id for console in catalog.consoles()):
                        catalog.save_consoles((Console(console_id, f"Console {console_id}"),))
                    catalog.save_games(game for game, _ in entries)
                    for game, hashes in entries:
                        if catalog.game(game.id) is not None:
                            catalog.replace_hashes(game.id, hashes, now)
                            values += bool(hashes)
                completed += 1
                games += len(entries)
                ctx.report(JobProgress("Console hashes", index, len(queue)))
            ctx.token.check()
        except Cancelled:
            if completed:
                # Finalize matching for the console results already committed.
                self._rematch(account_id, Cancellation())
            raise
        result = SyncSummary(consoles=completed, games=games, values=values, failures=failures)
        return self._rematch_result(ctx, account_id, result)

    def activity(self, account_id: int, token: Cancellation, *,
                 previous: ActivityResult | None = None,
                 publish: Callable[[ActivityCard], None] | None = None) -> ActivityResult:
        return activity(self._foundation, self._api, self._clock, account_id, token, previous, publish)

    def now_playing(self, account_id: int, token: Cancellation, *,
                    local: LocalSession | None = None,
                    previous: NowPlayingResult | None = None) -> NowPlayingResult:
        return now_playing(self._foundation, self._api, self._clock, account_id, token, local, previous)
