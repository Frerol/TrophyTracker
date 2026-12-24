"""Normalize the per-game progress endpoint without conflating modes."""
from datetime import datetime, timedelta

from ..domain import DetailAchievement, GameDetail, ModeUnlock
from ..errors import RequestError
from ..jobs import Cancellation
from .normalize import api_time, image_url, integer, object_response, string


def detail_due(detail: GameDetail, now: datetime) -> bool:
    return (detail.checked_at is None or (detail.checked_at.utcoffset() is None) != (now.utcoffset() is None)
            or now - detail.checked_at >= timedelta(minutes=10))


def decode_detail(value: object, game_id: int, checked_at: datetime,
                  token: Cancellation) -> GameDetail:
    response = object_response(value, "Game progress")
    if integer(response.get("ID")) != game_id:
        raise RequestError("RetroAchievements did not return progress for this game and account.")
    entries = response.get("Achievements")
    total = integer(response.get("NumAchievements"))
    if entries == [] and total == 0:
        entries = {}
    rows = object_response(entries, "Achievement lookup")
    if total is not None and len(rows) != total:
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
        # The general date can be populated by the hardcore unlock itself.
        if hard_state and (hardcore is None or earned is None or earned >= hardcore):
            soft = ModeUnlock()
        elif earned is not None:
            soft = ModeUnlock(True, earned)
        else:
            soft = ModeUnlock(False if row.get("DateEarned") in (None, "") else None)
        achievements.append(DetailAchievement(
            identifier, string(row.get("Title")), string(row.get("Description")),
            integer(row.get("Points")), string(row.get("BadgeName")),
            ModeUnlock(hard_state, hardcore), soft, integer(row.get("DisplayOrder")),
        ))
    return GameDetail(tuple(achievements), checked_at, image_url(response.get("ImageBoxArt")),
                      integer(response.get("ForumTopicID")) or None)
