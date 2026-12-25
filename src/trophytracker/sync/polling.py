"""One-shot activity and Now Playing refreshes for the Home controller."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from ..domain import Completion, Credentials, Unlock
from ..errors import AuthenticationError, RateLimitError, RequestError
from ..foundation import Foundation
from ..jobs import Cancellation
from .api import WebApi
from .models import ActivityCard, ActivityResult, LiveAchievement, NowPlayingResult
from .normalize import Row, api_time, definitions, image_url, integer, object_response, rows, string

if TYPE_CHECKING:
    from ..launch import LocalSession

_OLDEST = datetime.min.replace(tzinfo=UTC)


def _summary(api: WebApi, credentials: Credentials, username: str, token: Cancellation) -> Row:
    return object_response(api.get("API_GetUserSummary.php", credentials, {"u": username, "g": 1, "a": 1},
                                   token), "User summary")


def _game_progress(api: WebApi, credentials: Credentials, username: str,
                   game_id: int, token: Cancellation) -> Row:
    return object_response(api.get("API_GetGameInfoAndUserProgress.php", credentials,
                                   {"u": username, "g": game_id}, token), "Game progress")


def _activity_card(summary: Row, username: str) -> ActivityCard:
    last_game = summary.get("LastGame")
    last_game = last_game if isinstance(last_game, dict) else {}
    return ActivityCard(username, image_url(summary.get("UserPic")), api_time(summary.get("RichPresenceMsgDate")),
                        string(summary.get("RichPresenceMsg")), integer(summary.get("LastGameID")) or None,
                        string(last_game.get("Title")), string(last_game.get("ConsoleName")),
                        image_url(last_game.get("ImageIcon")))


def activity(foundation: Foundation, api: WebApi, clock: Callable[[], datetime], account_id: int,
             token: Cancellation, previous: ActivityResult | None,
             publish: Callable[[ActivityCard], None] | None) -> ActivityResult:
    token.check()
    credentials = foundation.accounts.credentials(account_id)
    selected = credentials.account.username
    old = {card.username.casefold(): card for card in previous.cards} if previous else {}
    roster = {selected.casefold(): selected}
    refreshed = False
    cards = old.copy()
    error = None
    cooldown = 0
    rate_limited = False
    try:
        try:
            following = object_response(api.get("API_GetUsersIFollow.php", credentials,
                                                {"c": 30, "o": 0}, token), "Following list")
            for row in rows(following.get("Results"), "Following list")[:30]:
                if username := string(row.get("User")):
                    roster.setdefault(username.casefold(), username)
            cards = {key: card for key, card in old.items() if key in roster}
        except (AuthenticationError, RateLimitError):
            raise
        except RequestError as exc:
            error = str(exc)

        for key, username in roster.items():
            token.check()
            foundation.accounts.get(account_id)
            try:
                summary = _summary(api, credentials, username, token)
                card = _activity_card(summary, username)
                last_game = summary.get("LastGame")
                console_id = integer(last_game.get("ConsoleID")) if isinstance(last_game, dict) else None
            except (AuthenticationError, RateLimitError):
                raise
            except RequestError as exc:
                error = str(exc)
                continue
            stop = False
            if card.game_id is not None:
                token.check()
                foundation.accounts.get(account_id)
                try:
                    response = _game_progress(api, credentials, username, card.game_id, token)
                    console_id = integer(response.get("ConsoleID")) or console_id
                    completion = Completion.from_counts(card.game_id, integer(response.get("NumAwardedToUser")),
                                                        integer(response.get("NumAchievements")))
                    card = replace(card, earned=completion.unlocked, total=completion.total,
                                   played_seconds=integer(response.get("UserTotalPlaytime")),
                                   game_title=card.game_title or string(response.get("Title")),
                                   console_name=card.console_name or string(response.get("ConsoleName")))
                except RequestError as exc:
                    error = str(exc)
                    stop = isinstance(exc, (AuthenticationError, RateLimitError))
                    if isinstance(exc, RateLimitError):
                        rate_limited = True
                        cooldown = exc.retry_seconds
                    if ((cached := old.get(key)) and cached.game_id == card.game_id
                            and cached.console_name == card.console_name):
                        card = replace(card, earned=cached.earned, total=cached.total,
                                       played_seconds=cached.played_seconds)
            if console_id is None and card.game_id is not None:
                game = foundation.catalog.game(card.game_id)
                console_id = game.console_id if game else None
            if console_id is not None:
                card = replace(card, console_name=foundation.catalog.console_name(
                    console_id, card.console_name))
            token.check()
            foundation.accounts.get(account_id)
            refreshed = True
            cards[key] = card
            if publish is not None:
                publish(card)
            if stop:
                break
    except (AuthenticationError, RateLimitError) as exc:
        error = str(exc)
        if isinstance(exc, RateLimitError):
            rate_limited = True
            cooldown = exc.retry_seconds

    token.check()
    foundation.accounts.get(account_id)
    partial = error is not None and refreshed
    failed = error is not None and not refreshed
    if failed:
        cards = old
    ordered = tuple(sorted(cards.values(), key=lambda card: card.last_seen or _OLDEST, reverse=True))
    retry = min(1500, (previous.retry_seconds if previous else 180) * 2) if error is not None else 180
    return ActivityResult(ordered, clock(), partial, failed, max(retry, cooldown), error, rate_limited)


def now_playing(foundation: Foundation, api: WebApi, clock: Callable[[], datetime], account_id: int,
                token: Cancellation, local: LocalSession | None,
                previous: NowPlayingResult | None) -> NowPlayingResult:
    token.check()
    credentials = foundation.accounts.credentials(account_id)
    username = credentials.account.username
    if local is not None and local.account_id != account_id:
        local = None
    source: Literal["inactive", "local", "remote"] = "local" if local else "inactive"
    game_id = local.game_id if local else None
    title = local.title if local else None
    presence = None
    try:
        summary = _activity_card(_summary(api, credentials, username, token), username)
        token.check()
        foundation.accounts.get(account_id)
        checked = clock()
        recent = (summary.last_seen is not None and
                  checked - timedelta(minutes=10) <= summary.last_seen <= checked)
        if (summary.game_id is not None and recent and
                (local is None or summary.last_seen >= local.started_at)):
            # Keep the local source when the live summary confirms the tracked game.
            source = "local" if local is not None and local.game_id == summary.game_id else "remote"
            game_id = summary.game_id
            if summary.game_title is not None or source == "remote":
                title = summary.game_title
            presence = summary.presence
        if game_id is None:
            note = "Match this ROM to track achievements." if local else None
            return NowPlayingResult(source, None, title, presence, (), checked, notice=note)
        response = _game_progress(api, credentials, username, game_id, token)
        parsed = definitions(response.get("Achievements"), game_id, core_only=True)
    except RequestError as exc:
        token.check()
        foundation.accounts.get(account_id)
        now = clock()
        retry = min(900, (previous.retry_seconds if previous else 60) * 2)
        if isinstance(exc, RateLimitError):
            retry = max(retry, exc.retry_seconds)
            notice = str(exc)
        else:
            notice = f"{exc} Retrying in {retry // 60} minutes."
        if previous is not None:
            return replace(previous, checked_at=now, retry_seconds=retry, notice=notice, new_unlocks=())
        return NowPlayingResult(source, game_id, title, presence, (), now, retry, notice)

    token.check()
    now = clock()
    title = string(response.get("Title")) or f"Game {game_id}"
    achievements = tuple(sorted(
        (LiveAchievement(definition, hardcore or softcore, hardcore is not None)
         for definition, softcore, hardcore in parsed),
        key=lambda item: item.earned_at or _OLDEST, reverse=True))
    new_unlocks: tuple[str, ...] = ()
    if previous is not None and previous.game_id == game_id and (previous.achievements or previous.retry_seconds == 60):
        prior = {item.definition.id: item for item in previous.achievements}
        new_unlocks = tuple(item.definition.title for item in achievements if item.earned_at is not None
                            and ((old := prior.get(item.definition.id)) is None or old.earned_at is None
                                 or (item.hardcore and not old.hardcore)))[:3]
    with foundation.database.transaction(write=True):
        foundation.accounts.get(account_id)
        if foundation.catalog.game(game_id) is not None:
            foundation.catalog.save_achievements(game_id, (item.definition for item in achievements))
            foundation.progress.save_unlocks(account_id, (
                Unlock(definition.id, hardcore or softcore, hardcore is not None, softcore, hardcore)
                for definition, softcore, hardcore in parsed if hardcore or softcore))
            completion = Completion.from_counts(game_id, sum(item.earned_at is not None for item in achievements),
                                                len(achievements), synced_at=now)
            foundation.progress.save_completions(account_id, (completion,))
    notice = None if achievements else "Achievement tracking is unavailable for this game."
    return NowPlayingResult(source, game_id, title, presence, achievements, now,
                            notice=notice, new_unlocks=new_unlocks)
