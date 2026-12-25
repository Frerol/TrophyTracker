"""Persistence for profile snapshots, achievement progress and event notices."""
from collections.abc import Iterable
from datetime import datetime
import json

from .catalog import _completion
from .database import Database, read_time, timestamp
from .domain import (
    AchievementOfTheWeek, Award, Completion, DetailAchievement, GameDetail, ModeUnlock, Notification, ProfileStats, Unlock,
)
from .errors import NotFoundError

_WEEKLY = "events.achievement_of_the_week"


def _unlock_values(account_id: int, unlock: Unlock) -> tuple[object, ...]:
    softcore = unlock.softcore_at
    hardcore = unlock.hardcore_at
    if unlock.hardcore:
        hardcore = hardcore or unlock.earned_at
    else:
        softcore = softcore or unlock.earned_at
    return (account_id, unlock.achievement_id, timestamp(unlock.earned_at), unlock.hardcore,
            timestamp(softcore), timestamp(hardcore))


def _stored_mode(unlocked: int | None, date: str | None) -> ModeUnlock:
    return ModeUnlock(None if unlocked is None else bool(unlocked), read_time(date))


def _earlier(candidate: datetime | None, hardcore: datetime | None) -> datetime | None:
    if candidate is None or hardcore is None:
        return None
    if (candidate.utcoffset() is None) != (hardcore.utcoffset() is None):
        return None
    return candidate if candidate < hardcore else None


def _stored_modes(hardcore: int | None, hardcore_at: str | None,
                  softcore: int | None, softcore_at: str | None) -> tuple[ModeUnlock, ModeUnlock]:
    hard_date = read_time(hardcore_at)
    hard = ModeUnlock(None if hardcore is None else bool(hardcore), hard_date)
    soft_date = read_time(softcore_at)
    if hardcore is not None and bool(hardcore) and softcore is None:
        # Older snapshots stored a hardcore unlock without inferring softcore.
        return hard, ModeUnlock(True, _earlier(soft_date, hard_date))
    return hard, ModeUnlock(None if softcore is None else bool(softcore), soft_date)


class Progress:
    def __init__(self, db: Database) -> None:
        self._db = db

    def _owner(self, db, account_id: int) -> None:
        if not db.execute("SELECT 1 FROM account WHERE id=?", (account_id,)).fetchone():
            raise NotFoundError("The account no longer exists.")

    def profile(self, account_id: int) -> ProfileStats | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM profile WHERE account_id=?", (account_id,)).fetchone()
            if row is None:
                return None
            return ProfileStats(row["points"], row["hardcore_points"], row["true_points"],
                                row["games_beaten"], row["games_mastered"], row["average"],
                                read_time(row["synced_at"]), row["avatar"], row["revision"])

    def awards(self, account_id: int, *, event: bool | None = None) -> tuple[Award, ...]:
        with self._db.transaction() as db:
            return tuple(Award(row["name"], row["icon"], row["kind"], row["console_id"],
                               read_time(row["awarded_at"]), bool(row["event"]), bool(row["owned"]), row["progress"])
                         for row in db.execute(
                             "SELECT * FROM award WHERE account_id=? AND (? IS NULL OR event=?) ORDER BY id",
                             (account_id, event, event)))

    def completion(self, account_id: int, game_id: int) -> Completion | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT * FROM completion WHERE account_id=? AND game_id=?",
                             (account_id, game_id)).fetchone()
            return _completion(row) if row else None

    def save_completions(self, account_id: int, completions: Iterable[Completion]) -> None:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            db.executemany(
                """INSERT INTO completion
                SELECT ?,id,?,?,?,?,? FROM game WHERE id=?
                ON CONFLICT(account_id,game_id) DO UPDATE SET percentage=excluded.percentage,
                award=COALESCE(excluded.award,completion.award),
                unlocked=COALESCE(excluded.unlocked,completion.unlocked),
                total=COALESCE(excluded.total,completion.total),synced_at=excluded.synced_at""",
                ((account_id, item.percentage, item.award, item.unlocked, item.total,
                  timestamp(item.synced_at), item.game_id) for item in completions))

    def save_profile(self, account_id: int, stats: ProfileStats, completions: Iterable[Completion],
                     awards: Iterable[Award]) -> None:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            db.execute(
                """DELETE FROM completion AS c WHERE account_id=? AND game_id IN
                (SELECT id FROM game WHERE console_id=101) AND NOT EXISTS (
                    SELECT 1 FROM game_detail d WHERE d.account_id=c.account_id AND d.game_id=c.game_id
                )""", (account_id,))
            self.save_completions(account_id, completions)
            db.execute(
                """INSERT INTO profile VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id) DO UPDATE SET points=excluded.points,
                hardcore_points=excluded.hardcore_points,true_points=excluded.true_points,
                games_beaten=excluded.games_beaten,games_mastered=excluded.games_mastered,
                average=excluded.average,synced_at=excluded.synced_at,avatar=excluded.avatar,
                revision=excluded.revision""",
                (account_id, stats.points, stats.hardcore_points, stats.true_points, stats.games_beaten,
                 stats.games_mastered, stats.average, timestamp(stats.synced_at), stats.avatar, stats.revision))
            db.execute("DELETE FROM award WHERE account_id=?", (account_id,))
            db.executemany(
                """INSERT INTO award(account_id,name,icon,kind,console_id,awarded_at,event,owned,progress)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                ((account_id, a.name, a.icon, a.kind, a.console_id,
                  timestamp(a.awarded_at), a.event, a.owned, a.progress) for a in awards))
            db.execute("UPDATE account SET last_sync=? WHERE id=?", (timestamp(stats.synced_at), account_id))

    def unlocks(self, account_id: int, game_id: int) -> tuple[Unlock, ...]:
        with self._db.transaction() as db:
            return tuple(Unlock(row[0], read_time(row[1]), bool(row[2]), read_time(row[3]), read_time(row[4]))
                         for row in db.execute(
                """SELECT u.achievement_id,u.earned_at,u.hardcore,u.softcore_at,u.hardcore_at
                FROM unlock u JOIN achievement a
                ON a.id=u.achievement_id WHERE u.account_id=? AND a.game_id=? ORDER BY u.achievement_id""",
                (account_id, game_id)))

    def save_unlocks(self, account_id: int, unlocks: Iterable[Unlock]) -> None:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            db.executemany(
                """INSERT INTO unlock VALUES (?,?,?,?,?,?) ON CONFLICT(account_id,achievement_id)
                DO UPDATE SET earned_at=CASE WHEN excluded.hardcore>=unlock.hardcore
                    THEN COALESCE(excluded.earned_at,unlock.earned_at) ELSE unlock.earned_at END,
                hardcore=max(excluded.hardcore,unlock.hardcore),
                softcore_at=COALESCE(excluded.softcore_at,unlock.softcore_at),
                hardcore_at=COALESCE(excluded.hardcore_at,unlock.hardcore_at)""",
                (_unlock_values(account_id, unlock) for unlock in unlocks))

    def game_detail(self, account_id: int, game_id: int) -> GameDetail | None:
        with self._db.transaction() as db:
            self._owner(db, account_id)
            key = (account_id, game_id)
            snapshot = db.execute(
                "SELECT checked_at, cover, forum_topic FROM game_detail WHERE account_id=? AND game_id=?", key
            ).fetchone()
            if snapshot is None:
                return None
            rows = db.execute(
                """SELECT * FROM game_detail_achievement WHERE account_id=? AND game_id=?
                   ORDER BY display_order IS NULL, display_order, achievement_id""", key
            )
            achievements = []
            for row in rows:
                hard, soft = _stored_modes(row["hardcore"], row["hardcore_at"],
                                           row["softcore"], row["softcore_at"])
                achievements.append(DetailAchievement(
                    row["achievement_id"], row["title"], row["description"], row["points"], row["badge"],
                    hard, soft, row["display_order"],
                ))
            event = db.execute("SELECT 1 FROM game WHERE id=? AND console_id=101", (game_id,)).fetchone()
            return GameDetail(tuple(achievements), read_time(snapshot["checked_at"]), snapshot["cover"],
                              snapshot["forum_topic"], self.completion(account_id, game_id) if event else None)

    def save_game_detail(self, account_id: int, game_id: int, detail: GameDetail) -> None:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            key = (account_id, game_id)
            db.execute("DELETE FROM game_detail WHERE account_id=? AND game_id=?", key)
            db.execute("INSERT INTO game_detail VALUES (?,?,?,?,?)",
                       (*key, timestamp(detail.checked_at), detail.cover, detail.forum_topic))
            db.executemany(
                "INSERT INTO game_detail_achievement VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ((*key, row.id, row.title, row.description, row.points, row.badge,
                  row.hardcore.unlocked, row.softcore.unlocked, timestamp(row.hardcore.date),
                  timestamp(row.softcore.date), row.order) for row in detail.achievements),
            )
            if detail.completion is not None:
                self.save_completions(account_id, (detail.completion,))

    def achievement_of_the_week(self) -> AchievementOfTheWeek | None:
        with self._db.transaction() as db:
            row = db.execute("SELECT value FROM global_pref WHERE key=?", (_WEEKLY,)).fetchone()
        if row:
            achievement, game, console, starts = json.loads(row[0])
            return AchievementOfTheWeek(achievement, game, console, read_time(starts))
        return None

    def save_achievement_of_the_week(self, weekly: AchievementOfTheWeek) -> None:
        value = json.dumps((weekly.achievement, weekly.game, weekly.console, timestamp(weekly.starts_at)))
        with self._db.transaction(write=True) as db:
            if weekly == AchievementOfTheWeek():
                db.execute("DELETE FROM global_pref WHERE key=?", (_WEEKLY,))
            else:
                db.execute("INSERT OR REPLACE INTO global_pref VALUES (?,?)", (_WEEKLY, value))

    def finish_event_discovery(self, account_id: int, discovered: Iterable[int], now: datetime) -> int:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            baseline = db.execute("SELECT 1 FROM event_baseline").fetchone() is not None
            added = 0
            for game_id in set(discovered):
                row = db.execute("""SELECT g.title FROM event_discovery d JOIN game g ON g.id=d.game_id
                                    WHERE d.game_id=? AND d.announced=0 AND g.console_id=101""",
                                 (game_id,)).fetchone()
                if row is None:
                    continue
                if baseline:
                    added += db.execute(
                        """INSERT OR IGNORE INTO notification(account_id,kind,game_id,message,created_at,read)
                        VALUES (?,'event',?,?,?,0)""", (account_id, game_id, row[0], timestamp(now))).rowcount
                db.execute("UPDATE event_discovery SET announced=1 WHERE game_id=?", (game_id,))
            db.execute("INSERT OR IGNORE INTO event_baseline VALUES (1)")
            return added

    def save_notice(self, account_id: int, notice: Notification) -> None:
        with self._db.transaction(write=True) as db:
            self._owner(db, account_id)
            db.execute(
                """INSERT INTO notification(account_id,kind,game_id,message,created_at,read)
                VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (account_id, notice.kind, notice.game_id, notice.message, timestamp(notice.created_at), notice.read))

    def notices(self, account_id: int, *, kind: str | None = None,
                unread_only: bool = False) -> tuple[Notification, ...]:
        with self._db.transaction() as db:
            return tuple(Notification(row["kind"], row["game_id"], row["message"],
                                      read_time(row["created_at"]), bool(row["read"]), row["id"])
                         for row in db.execute(
                             """SELECT * FROM notification WHERE account_id=? AND (? IS NULL OR kind=?)
                             AND (?=0 OR read=0) ORDER BY id DESC""", (account_id, kind, kind, unread_only)))

    def mark_read(self, account_id: int, *, kind: str | None = None) -> None:
        with self._db.transaction(write=True) as db:
            db.execute("UPDATE notification SET read=1 WHERE account_id=? AND (? IS NULL OR kind=?)",
                       (account_id, kind, kind))
