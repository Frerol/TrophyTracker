"""Normalize the per-game progress endpoint without conflating modes."""
from datetime import datetime, timedelta

from ..domain import Completion, DetailAchievement, GameDetail, ModeUnlock
from ..errors import RequestError
from ..jobs import Cancellation
from .normalize import api_time, image_url, integer, object_response, string


def detail_due(detail: GameDetail, now: datetime) -> bool:
    return (detail.checked_at is None or (detail.checked_at.utcoffset() is None) != (now.utcoffset() is None)
            or now - detail.checked_at >= timedelta(minutes=10))


def _earlier(candidate: datetime | None, hardcore: datetime | None) -> datetime | None:
    if candidate is None or hardcore is None:
        return None
    if (candidate.utcoffset() is None) != (hardcore.utcoffset() is None):
        return None
    return candidate if candidate < hardcore else None


def decode_detail(value: object, game_id: int, checked_at: datetime,
                  token: Cancellation, *, event: bool = False) -> GameDetail:
    response = object_response(value, "Game progress")
    if integer(response.get("ID")) != game_id:
        raise RequestError("RetroAchievements did not return progress for this game and account.")
    entries = response.get("Achievements")
    total = integer(response.get("NumAchievements"))
    counts_only = event and entries in (None, [])
    if counts_only or (entries == [] and total == 0):
        rows = {}
    else:
        rows = object_response(entries, "Achievement lookup")
    if total is not None and len(rows) != total and not counts_only:
        raise RequestError("RetroAchievements returned an incomplete achievement list.")
    achievements = []
    seen = set()
    for key, entry in rows.items():
        token.check()
        row = object_response(entry, "Achievement lookup")
        identifier = integer(row.get("ID", key))
        if not identifier or identifier != integer(key) or identifier in seen:
            raise RequestError("Achievement lookup returned an invalid achievement ID.")
        seen.add(identifier)
        earned = api_time(row.get("DateEarned"))
        hardcore = api_time(row.get("DateEarnedHardcore"))
        hard_state = row.get("DateEarnedHardcore") not in (None, "")
        # A hardcore unlock also unlocks the achievement in softcore. The general
        # date is a separate softcore unlock date only when it predates hardcore.
        if hard_state:
            soft = ModeUnlock(True, _earlier(earned, hardcore))
        elif earned is not None:
            soft = ModeUnlock(True, earned)
        else:
            soft = ModeUnlock(False if row.get("DateEarned") in (None, "") else None)
        achievements.append(DetailAchievement(
            identifier, string(row.get("Title")), string(row.get("Description")),
            integer(row.get("Points")), string(row.get("BadgeName")),
            ModeUnlock(hard_state, hardcore), soft, integer(row.get("DisplayOrder")),
        ))
    earned = integer(response.get("NumAwardedToUser")) if event else None
    completion = (Completion.from_counts(game_id, earned, total, synced_at=checked_at)
                  if earned is not None and total is not None else None)
    return GameDetail(tuple(achievements), checked_at, image_url(response.get("ImageBoxArt")),
                      integer(response.get("ForumTopicID")) or None, completion)
