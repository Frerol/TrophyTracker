"""Desktop composition, exclusive data-root ownership and offline restore."""
from collections.abc import Callable, Sequence
import ctypes
import logging
from pathlib import Path
import sys
from typing import TypeVar

from PySide6.QtCore import QEventLoop, QLockFile, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from .. import __version__
from ..accounts import KeyringVault
from ..diagnostics import configure_logging, enable_native_crash_log, redactor
from ..domain import Account
from ..errors import DatabaseDamageError, StorageError, TrackerError
from ..foundation import open_foundation
from ..jobs import Cancellation
from ..paths import AppPaths, resolve_paths
from .dispatch import Dispatcher
from .ports import Services
from .settings import choose_restore_source, create_settings
from .theme import apply_theme
from .window import MainWindow, WindowState, _retained_workers

T = TypeVar("T")
_log = logging.getLogger(__name__)
_late_owner: QLockFile | None = None


def _asset_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3])) / "assets"


def _icon(assets: Path) -> QIcon:
    directory = assets / "branding"

    def read(token: Cancellation) -> tuple[QImage, ...]:
        fallback = QImage(str(directory / "icon.png"))
        images = []
        for size in (16, 24, 32, 48, 64, 128, 256):
            token.check()
            path = directory / f"trophytracker-{size}.png"
            image = QImage(str(path))
            if image.isNull() or image.size() != QSize(size, size):
                _log.warning("Could not load icon variant %s", path.name)
                if not fallback.isNull():
                    image = fallback.scaled(size, size, mode=Qt.TransformationMode.SmoothTransformation)
            if not image.isNull():
                images.append(image)
        return tuple(images)

    icon = QIcon()
    for image in _background(read):
        icon.addPixmap(QPixmap.fromImage(image))
    _log.info("Application icon source %s, dimensions %s, packaged %s", directory,
              ", ".join(str(size.width()) for size in icon.availableSizes()),
              bool(getattr(sys, "frozen", False)))
    return icon


def _background(work: Callable[[Cancellation], T]) -> T:
    loop = QEventLoop()
    dispatcher = Dispatcher(1)
    result: list[T] = []
    errors: list[TrackerError] = []

    def success(value: T) -> None:
        result.append(value)
        loop.quit()

    def failure(error: TrackerError) -> None:
        errors.append(error)
        loop.quit()

    dispatcher.submit(work, success, failure)
    timer = QTimer(interval=15)
    timer.timeout.connect(lambda: dispatcher.drain(lambda _: True))
    timer.start()
    loop.exec()
    timer.stop()
    dispatcher.shutdown()
    if errors:
        raise errors[0]
    return result[0]


def _prepare(
    paths: AppPaths, *, preserve_backup: Path | None = None,
) -> tuple[Services, tuple[Account, ...], WindowState, str]:
    from ..artwork import Artwork
    from ..launch import Launch, child_environment
    from ..library import Library, RomHasher, suggest_title
    from ..sync import Sync, WebApi
    from ..transfer import Transfer

    foundation = open_foundation(paths, preserve_backup=preserve_backup)

    def dolphin_folders() -> tuple[Path, ...]:
        configs = (foundation.emulators.get(console_id) for console_id in (16, 19))
        return tuple(config.executable.parent for config in configs if config is not None)

    library = Library(foundation, RomHasher(foundation.paths, child_environment, dolphin_folders))
    api = WebApi(cooldown_path=paths.root / "ra-cooldown", check_account=foundation.accounts.get)
    services = Services(foundation, library, Sync(foundation, api, library.rematch_unmatched),
                        Artwork(foundation, suggest_title, api=api), Launch(foundation),
                        Transfer(foundation, KeyringVault()))
    with foundation.database.transaction():
        return (services, foundation.accounts.all(), WindowState.read(foundation.preferences),
                foundation.preferences.text("update.dismissed_version", ""))


def _pages(services: Services, shell: MainWindow) -> dict:
    from ..ui_catalog import create_explorer, create_lists
    from ..ui_home import create_home
    from ..ui_library import create_library

    settings = create_settings(services, shell)
    settings.set_restore_handler(shell.request_restore)
    return {
        "home": create_home(services, shell, create_explorer(services, shell)),
        "library": create_library(services, shell),
        "lists": create_lists(services, shell),
        "settings": settings,
    }


def _acquire(paths: AppPaths, lock: QLockFile) -> None:
    try:
        paths.root.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("Could not prepare the TrophyTracker data directory.") from None
    if not lock.tryLock(0):
        raise StorageError("Could not acquire the TrophyTracker data directory. "
                           "Close any other instance and check directory permissions.")
    configure_logging(paths)
    enable_native_crash_log(paths)


def _windows_identity() -> None:
    if sys.platform == "win32":
        identity = "TrophyTracker.App.v2"
        if ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(identity) != 0:
            _log.warning("Could not set the Windows application identity %s", identity)
        else:
            _log.info("Windows application identity %s", identity)


def _message(parent: QWidget | None, title: str, text: str, icon: QMessageBox.Icon, *,
             action: str = "", cancel: str = "Cancel") -> QMessageBox.StandardButton:
    buttons = QMessageBox.StandardButton
    box = QMessageBox(icon, title, "", buttons.Yes | buttons.Cancel if action else buttons.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(redactor.redact(text))
    if action:
        box.button(buttons.Yes).setText(action)
        box.button(buttons.Cancel).setText(cancel)
        box.setDefaultButton(buttons.Cancel)
        box.setEscapeButton(buttons.Cancel)
    return QMessageBox.StandardButton(box.exec())


def _restore(source: Path, target: Path, *, allow_damaged: bool = False) -> str:
    from ..transfer import restore_offline
    from ..transfer.restore import damaged_files_notice

    def restore(token: Cancellation) -> str:
        saved = (restore_offline(source, target, allow_damaged=True) if allow_damaged
                 else restore_offline(source, target))
        if saved is None:
            return ""
        if saved.is_dir():
            return damaged_files_notice(saved)
        return f"Safety copy saved to:\n{saved}\n\nKeep this file private."

    return _background(restore)


def _recover(paths: AppPaths, owner: QLockFile, damage: DatabaseDamageError,
             source: Path | None = None) -> tuple[Path, str] | None:
    from ..transfer.restore import validate_restore_source

    if not owner.isLocked():
        raise damage
    while True:
        if source is None:
            if _message(None, "Database recovery", f"{damage}\n\nChoose a backup to restore, or quit.",
                        QMessageBox.Icon.Warning, action="Choose Backup…",
                        cancel="Quit") != QMessageBox.StandardButton.Yes:
                return None
            source = choose_restore_source(None)
            if source is None:
                return None
            try:
                _background(lambda token: validate_restore_source(source, paths.database))
            except TrackerError as error:
                _message(None, "Restore backup", str(error), QMessageBox.Icon.Warning)
                source = None
                continue

        if _message(None, "Restore damaged database",
                    f"{damage}\n\nReplace the current database, including account and library records, "
                    "with the selected backup? TrophyTracker will save the damaged database files "
                    "in a private folder. Covers you chose are not included in the backup.",
                    QMessageBox.Icon.Warning, action="Restore Backup") != QMessageBox.StandardButton.Yes:
            return None
        try:
            return source, _restore(source, paths.database, allow_damaged=True)
        except TrackerError as error:
            _message(None, "Restore backup", str(error), QMessageBox.Icon.Warning)
            source = None


def run(argv: Sequence[str] | None = None) -> int:
    """Run the GUI with storage startup and restore completed off the Qt thread."""
    app = QApplication(list(sys.argv if argv is None else argv))
    app.setApplicationName("TrophyTracker")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("TrophyTracker")
    app.setQuitOnLastWindowClosed(False)
    paths = resolve_paths()
    owner = QLockFile(str(paths.root / ".trophytracker.lock"))
    owner.setStaleLockTime(0)
    restore_error = ""
    restore_notice = ""
    restored_source = None
    try:
        _background(lambda token: _acquire(paths, owner))
        _windows_identity()
        icon = None
        while True:
            try:
                services, accounts, state, dismissed = _background(
                    lambda token: _prepare(paths, preserve_backup=restored_source))
            except DatabaseDamageError as damage:
                if restore_notice:
                    _message(None, "TrophyTracker startup failed", f"{damage}\n\n{restore_notice}",
                             QMessageBox.Icon.Critical)
                    restore_notice = ""
                recovery = _recover(paths, owner, damage)
                if recovery is None:
                    return 1
                restored_source, restore_notice = recovery
                restore_error = ""
                continue
            if icon is None:
                assets = _asset_root()
                apply_theme(app, assets)
                icon = _icon(assets)
                app.setWindowIcon(icon)
            window = MainWindow(services, accounts, state, dismissed, icon, _pages)
            window.apply_window_state()
            app.setQuitOnLastWindowClosed(True)
            window.show()
            if restore_error:
                _message(window, "Restore backup", restore_error, QMessageBox.Icon.Warning)
            elif restore_notice:
                _message(window, "Backup restored", restore_notice, QMessageBox.Icon.Information)
                restore_notice = ""
            code = app.exec()
            if window.restore_source is None:
                return code
            if window.restore_timed_out:
                QMessageBox.warning(None, "Restore backup",
                                    "Background work is still stopping. Restart TrophyTracker and try again.")
                return 1
            source, target = window.restore_source, services.foundation.paths.database
            window.deleteLater()
            app.setQuitOnLastWindowClosed(False)
            restore_error = ""
            restore_notice = ""
            restored_source = None
            try:
                restore_notice = _restore(source, target)
                restored_source = source
            except DatabaseDamageError as damage:
                recovery = _recover(paths, owner, damage, source)
                if recovery is None:
                    continue
                restored_source, restore_notice = recovery
            except TrackerError as error:
                restore_error = redactor.redact(str(error))
    except Exception as error:
        if isinstance(error, TrackerError):
            message = str(error)
        elif isinstance(error, ImportError):
            message = "A required TrophyTracker component could not be loaded."
        elif restore_notice:
            message = "TrophyTracker could not start."
        else:
            raise
        _log.error("Application startup failed: %s", redactor.redact(message))
        if restore_notice:
            message += f"\n\n{restore_notice}"
        elif restore_error:
            message += f"\n\n{restore_error}"
        _message(None, "TrophyTracker startup failed", message, QMessageBox.Icon.Critical)
        return 1
    finally:
        if _retained_workers:
            global _late_owner
            _late_owner = owner
        else:
            _background(lambda token: owner.unlock())
