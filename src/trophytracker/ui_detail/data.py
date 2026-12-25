"""Local detail presentation data, assembled on a worker."""
from dataclasses import dataclass
from datetime import datetime

from ..domain import DetailAchievement, EmulatorConfig, Game, GameDetail, ModeUnlock, RomCopy
from ..errors import NotFoundError
from ..jobs import Cancellation
from ..ui_shell.ports import Services


def _earlier(candidate: datetime | None, hardcore: datetime | None) -> datetime | None:
    if candidate is None or hardcore is None:
        return None
    if (candidate.utcoffset() is None) != (hardcore.utcoffset() is None):
        return None
    return candidate if candidate < hardcore else None


@dataclass(frozen=True, slots=True)
class LocalDetail:
    game: Game
    console: str
    progress: GameDetail
    copy: RomCopy | None
    installed: bool
    emulator: EmulatorConfig | None


def read_local(services: Services, account_id: int | None, game_id: int,
               token: Cancellation) -> LocalDetail:
    token.check()
    f = services.foundation
    with f.database.transaction():
        game = f.catalog.game(game_id)
        if game is None:
            raise NotFoundError("This game is no longer in the catalog.")
        console = f.catalog.console_name(game.console_id)
        progress = f.progress.game_detail(account_id, game_id) if account_id is not None else None
        if progress is None:
            unlocks = {row.achievement_id: row for row in f.progress.unlocks(account_id, game_id)
                       } if account_id is not None else {}
            achievements = []
            for definition in f.catalog.achievements(game_id):
                token.check()
                unlock = unlocks.get(definition.id)
                hard = ModeUnlock()
                soft = ModeUnlock()
                if unlock:
                    if unlock.hardcore or unlock.hardcore_at:
                        hard_date = unlock.hardcore_at or unlock.earned_at
                        hard = ModeUnlock(True, hard_date)
                        soft = ModeUnlock(True, _earlier(unlock.softcore_at, hard_date))
                    else:
                        soft = ModeUnlock(True, unlock.softcore_at or unlock.earned_at)
                achievements.append(DetailAchievement(
                    definition.id, definition.title or None, definition.description or None,
                    definition.points or None, definition.badge, hard, soft,
                ))
            completion = (f.progress.completion(account_id, game_id)
                          if account_id is not None and game.console_id == 101 else None)
            # Pre-PLAN-NET-4 snapshots used zero for events the account had not played.
            progress = GameDetail(tuple(achievements), completion=completion if completion and completion.unlocked else None)
    token.check()
    copy, installed = (services.launch.game_copy(account_id, game_id) if account_id is not None
                       else (None, False))
    emulator = f.emulators.get(copy.console_id) if copy else None
    return LocalDetail(game, console, progress, copy, installed, emulator)
