"""Local detail presentation data, assembled on a worker."""
from dataclasses import dataclass

from ..domain import DetailAchievement, EmulatorConfig, Game, GameDetail, ModeUnlock, RomCopy
from ..errors import NotFoundError
from ..jobs import Cancellation
from ..ui_shell.ports import Services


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
        console = next((item.name for item in f.catalog.consoles() if item.id == game.console_id),
                       "Unknown console")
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
                        hard = ModeUnlock(True, unlock.hardcore_at or unlock.earned_at)
                    if unlock.softcore_at or not unlock.hardcore:
                        soft = ModeUnlock(True, unlock.softcore_at or unlock.earned_at)
                achievements.append(DetailAchievement(
                    definition.id, definition.title or None, definition.description or None,
                    definition.points or None, definition.badge, hard, soft,
                ))
            progress = GameDetail(tuple(achievements))
    token.check()
    copy, installed = (services.launch.game_copy(account_id, game_id) if account_id is not None
                       else (None, False))
    emulator = f.emulators.get(copy.console_id) if copy else None
    return LocalDetail(game, console, progress, copy, installed, emulator)
