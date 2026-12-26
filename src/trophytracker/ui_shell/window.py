"""Main window, page routing and UI-thread delivery of background results."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import re
from pathlib import Path
from time import monotonic
from typing import TypeVar

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QCloseEvent, QDesktopServices, QIcon, QImage, QKeySequence, QResizeEvent, QShortcut,
)
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QMenu,
    QMessageBox, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import __version__
from ..diagnostics import redactor
from ..domain import Account
from ..errors import Cancelled, TrackerError
from ..jobs import Cancellation, JobContext, JobHandle, JobSnapshot, JobState
from .components import Button, ElidedLabel, Panel, avatar_pixmap, label
from .dispatch import Dispatcher
from .ports import AchievementRoute, Destination, Display, GameRoute, Page, Services
from .theme import SIDEBAR_WIDTH

T = TypeVar("T")
_DESTINATIONS: tuple[Destination, ...] = ("home", "library", "lists", "settings")
_ALL_AREAS = frozenset({"accounts", "catalog", "progress", "lists", "roms", "emulators", "events", "artwork"})
_retained_workers: list[tuple] = []
_MINIMUM_SIZE = QSize(1024, 720)


@dataclass(frozen=True, slots=True)
class WindowState:
    width: int = 1200
    height: int = 800
    maximized: bool = False
    fullscreen: bool = False

    @classmethod
    def read(cls, preferences) -> WindowState:
        return cls(preferences.integer("window.width", 1200),
                   preferences.integer("window.height", 800),
                   preferences.boolean("window.maximized", False),
                   preferences.boolean("window.fullscreen", False))

    def write(self, foundation) -> None:
        with foundation.database.transaction(write=True):
            for key in ("width", "height", "maximized", "fullscreen"):
                foundation.preferences.set(f"window.{key}", getattr(self, key))


class MainWindow(QMainWindow):
    def __init__(self, services: Services, accounts: tuple[Account, ...], window_state: WindowState,
                 dismissed_version: str, icon: QIcon, page_factory: Callable,
                 *, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        self.services = services
        self._accounts = accounts
        self._display = Display(next((a for a in accounts if a.active), None), 0)
        self._clock = clock
        self._dispatcher = Dispatcher()
        self._storage = Dispatcher(1)
        self._jobs = services.foundation.jobs
        self._jobs_pending: dict[int, tuple[Display, JobHandle, Callable, Callable]] = {}
        self._destination: Destination = "home"
        self._details: list[QWidget] = []
        self._retired: list[QWidget] = []
        self._closing: float | None = None
        self._allow_close = False
        self._root_focus: dict[QWidget, QWidget] = {}
        self._covered_changes: dict[QWidget, frozenset[str]] = {}
        self._normal_size = QSize(window_state.width, window_state.height).expandedTo(_MINIMUM_SIZE)
        self._loaded_state = window_state
        self._account_revision = 0
        self._account_action_pending = False
        self._avatar_token: Cancellation | None = None
        self._dismissed_version = dismissed_version
        self._release: tuple[str, QUrl] | None = None
        self.restore_source: Path | None = None
        self.restore_timed_out = False

        self.setWindowTitle("TrophyTracker")
        self.setWindowIcon(icon)
        self.setMinimumSize(_MINIMUM_SIZE)
        central = QWidget()
        central.setProperty("role", "page")
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._make_sidebar())
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        root.addLayout(column, 1)
        self._notice = self._make_notice()
        column.addWidget(self._notice)
        self._stack = QStackedWidget()
        column.addWidget(self._stack, 1)
        self.setCentralWidget(central)

        self._pages = page_factory(services, self)
        for destination in _DESTINATIONS:
            self._stack.addWidget(self._pages[destination])
        self._geometry_timer = QTimer(self, singleShot=True, interval=200)
        self._geometry_timer.timeout.connect(self._save_geometry)
        self._timer = QTimer(self, interval=20)
        self._timer.timeout.connect(self._pump)
        self._timer.start()
        self._account_changed()
        self._show_root(refresh=True)
        self._shortcut("Alt+Left", self.back)
        self._nav[self._destination].setFocus()

    def _make_sidebar(self) -> Panel:
        sidebar = Panel()
        sidebar.setProperty("role", "sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 24, 16, 18)
        layout.setSpacing(6)
        layout.addWidget(label("TrophyTracker", "brand"))
        layout.addSpacing(12)
        self._search_button = Button("Search", variant="search")
        self._search_button.setAccessibleDescription("Open catalog search. Shortcut Ctrl+K.")
        self._search_button.clicked.connect(lambda: self.request_explorer())
        search_layout = QHBoxLayout(self._search_button)
        search_layout.setContentsMargins(0, 0, 14, 0)
        search_layout.addStretch()
        hint = label("Ctrl+K", "caption")
        hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        search_layout.addWidget(hint)
        layout.addWidget(self._search_button)
        self._shortcut("Ctrl+K", self.request_explorer)
        layout.addSpacing(8)
        self._navigation = QButtonGroup(self)
        self._navigation.setExclusive(True)
        self._nav: dict[Destination, Button] = {}
        for index, destination in enumerate(_DESTINATIONS, 1):
            text = destination.capitalize()
            shortcut = f"Ctrl+{index}"
            button = Button(text, variant="nav")
            button.setToolTip(f"{text} ({shortcut})")
            button.setAccessibleDescription(f"Primary destination. Shortcut {shortcut}.")
            button.clicked.connect(lambda checked=False, target=destination: self.navigate(target))
            self._navigation.addButton(button)
            self._nav[destination] = button
            layout.addWidget(button)
            self._shortcut(shortcut, lambda target=destination: self.navigate(target))
        layout.addStretch()
        self._account_button = Button("", variant="account")
        self._account_button.setFixedHeight(60)
        self._account_button.clicked.connect(self._open_accounts)
        self._account_button.setAccessibleDescription("Open the displayed account menu")
        account_layout = QHBoxLayout(self._account_button)
        account_layout.setContentsMargins(0, 4, 4, 4)
        account_layout.setSpacing(10)
        self._avatar = QLabel()
        self._avatar.setFixedSize(40, 40)
        self._avatar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        account_layout.addWidget(self._avatar)
        names = QVBoxLayout()
        names.setSpacing(0)
        self._account_name = ElidedLabel("", "strong")
        self._account_caption = label("", "caption")
        self._account_name.setMinimumWidth(0)
        self._account_caption.setMinimumWidth(0)
        self._account_name.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._account_name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._account_caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        names.addWidget(self._account_name)
        names.addWidget(self._account_caption)
        account_layout.addLayout(names, 1)
        layout.addWidget(self._account_button)
        return sidebar

    def _shortcut(self, keys: str, callback: Callable) -> None:
        shortcut = QShortcut(QKeySequence(keys), self)
        shortcut.activated.connect(callback)

    def _make_notice(self) -> Panel:
        notice = Panel()
        layout = QHBoxLayout(notice)
        self._release_label = label("")
        layout.addWidget(self._release_label, 1)
        details = Button("Open release page", variant="ghost", compact=True)
        details.clicked.connect(self._open_release)
        layout.addWidget(details)
        dismiss = Button("Dismiss", compact=True)
        dismiss.clicked.connect(self._dismiss_release)
        layout.addWidget(dismiss)
        notice.hide()
        return notice

    def show_release(self, version: str, url: QUrl) -> None:
        """Publish the result of a release check when a source is configured."""
        candidate = _release_key(version)
        running = _release_key(__version__)
        newer = candidate is not None and running is not None and candidate > running
        if newer and version != self._dismissed_version and url.scheme() in {"http", "https"}:
            self._release = version, url
            self._release_label.setText(f"TrophyTracker {version} is available.")
            self._notice.show()

    def _open_release(self) -> None:
        if self._release:
            QDesktopServices.openUrl(self._release[1])

    def _dismiss_release(self) -> None:
        if self._release is None:
            return
        version, _ = self._release
        self._dismissed_version = version
        self._notice.hide()
        preferences = self.services.foundation.preferences
        self._storage.submit(lambda token: preferences.set("update.dismissed_version", version),
                             _ignore, _log_storage_error)

    def display(self) -> Display:
        return self._display

    def _current(self, display: Display) -> bool:
        return display.matches(self._display)

    def _active_page(self) -> QWidget:
        return self._details[-1] if self._details else self._pages[self._destination]

    def navigate(self, destination: Destination) -> None:
        if self._closing is not None:
            return
        if destination == self._destination and not self._details:
            self._pages[destination].reset_root()
            return
        self._set_visible(self._active_page(), False)
        self._drop_details()
        self._destination = destination
        self._show_root(refresh=True)

    def _show_root(self, *, refresh: bool) -> None:
        self._nav[self._destination].setChecked(True)
        page = self._pages[self._destination]
        self._stack.setCurrentWidget(page)
        page.set_display(self._display)
        page.set_visible(True)
        if refresh:
            page.refresh()

    @staticmethod
    def _set_visible(widget: QWidget, visible: bool) -> None:
        if isinstance(widget, Page):
            widget.set_visible(visible)

    def configure_emulator(self, console_id: int) -> None:
        self.navigate("settings")
        self._pages["settings"].configure_emulator(console_id)

    def manage_rom_folders(self) -> None:
        self.navigate("library")
        self._pages["library"].open_folders()

    def scan_rom_folders(self, folder_ids: tuple[int, ...], display: Display) -> None:
        if not self._current(display):
            return
        self.navigate("library")
        self._pages["library"].scan_folders(folder_ids, display)

    def manage_accounts(self) -> None:
        self.navigate("settings")
        self._pages["settings"].show_section("Accounts")

    def manage_sync(self) -> None:
        self.navigate("settings")
        self._pages["settings"].show_section("Sync")

    def open_detail(self, widget: QWidget) -> None:
        if self._closing is not None:
            widget.deleteLater()
            return
        origin = self._active_page()
        focused = self.focusWidget()
        if focused is not None and (focused is origin or origin.isAncestorOf(focused)):
            self._root_focus[origin] = focused
        self._set_visible(origin, False)
        self._details.append(widget)
        self._stack.addWidget(widget)
        self._stack.setCurrentWidget(widget)
        if isinstance(widget, Page):
            widget.set_display(self._display)
            widget.set_visible(True)
            widget.refresh()

    def open_game(self, route: GameRoute) -> None:
        from ..ui_detail import GamePage

        origin = self._destination.capitalize()
        active = self._active_page()
        if self._destination == "home" and active.property("catalogExpanded"):
            origin = "Catalog"
        self.open_detail(GamePage(self.services, self, route.game_id, origin))

    def open_achievement(self, route: AchievementRoute) -> None:
        from ..ui_detail import AchievementPage, GamePage

        active = self._active_page()
        if isinstance(active, GamePage) and active.game_id == route.game_id:
            self.open_detail(AchievementPage(self.services, self, route, active.title.text(), active.hardcore))
        else:
            self.open_detail(AchievementPage(self.services, self, route))

    def back(self) -> None:
        if not self._details or self._closing is not None:
            return
        detail = self._details.pop()
        self._retire(detail)
        previous = self._active_page()
        self._stack.setCurrentWidget(previous)
        self._set_visible(previous, True)
        areas = self._covered_changes.pop(previous, frozenset())
        if areas and isinstance(previous, Page):
            previous.data_changed(areas)
        focused = self._root_focus.pop(previous, None)
        if focused is not None and focused.isVisible():
            focused.setFocus(Qt.FocusReason.BacktabFocusReason)

    def _retire(self, widget: QWidget) -> None:
        self._root_focus.pop(widget, None)
        self._covered_changes.pop(widget, None)
        self._set_visible(widget, False)
        self._stack.removeWidget(widget)
        widget.hide()
        self._retired.append(widget)

    def _drop_details(self) -> None:
        while self._details:
            self._retire(self._details.pop())
        self._root_focus.clear()
        self._covered_changes.clear()

    def request_explorer(self, text: str = "") -> None:
        if self._closing is not None:
            return
        if self._destination != "home" or self._details:
            self.navigate("home")
        self._pages["home"].open_explorer(text)

    def notify_changes(self, areas: frozenset[str]) -> None:
        if self._closing is not None:
            return
        if "accounts" in areas:
            self._reload_accounts(areas)
        else:
            self._publish_changes(areas)

    def _publish_changes(self, areas: frozenset[str]) -> None:
        page = self._active_page()
        if isinstance(page, Page):
            page.data_changed(areas)
        if self._details:
            for covered in (self._pages[self._destination], *self._details[:-1]):
                previous = self._covered_changes.get(covered, frozenset())
                self._covered_changes[covered] = previous | areas
        if areas.intersection({"progress", "artwork"}):
            self._load_avatar()

    def _reload_accounts(self, areas: frozenset[str], *, home_on_change: bool = False) -> None:
        self._account_revision += 1
        revision = self._account_revision
        query = self.services.foundation.accounts.all

        def apply(accounts: tuple[Account, ...]) -> None:
            if revision != self._account_revision:
                return
            self._accounts = accounts
            active = next((account for account in accounts if account.active), None)
            changed = _account_id(active) != _account_id(self._display.account)
            if changed:
                self._change_display(active, home=home_on_change)
            else:
                self._display = Display(active, self._display.generation)
                self._publish_changes(areas)
            self._set_account_pending(False)

        def failure(error: TrackerError) -> None:
            self._set_account_pending(False)
            self._warn_account(error)

        self.submit(lambda token: query(), apply, failure)

    def _change_display(self, account: Account | None, *, home: bool) -> None:
        self._set_visible(self._active_page(), False)
        self._drop_details()
        self._display = Display(account, self._display.generation + 1)
        self._dispatcher.cancel_display(self._current)
        if home:
            self._destination = "home"
        self._account_changed()
        self._show_root(refresh=True)

    def _account_changed(self) -> None:
        for page in self._pages.values():
            page.set_display(self._display)
        self._pages["home"].reset_root()
        account = self._display.account
        name = account.username if account else "No account"
        caption = "RetroAchievements" if account else "Choose an account"
        self._account_name.set_full_text(name)
        self._account_caption.setText(caption)
        self._account_button.setAccessibleName(f"{name}. {caption}")
        self._draw_avatar()
        self._load_avatar()

    def _draw_avatar(self, image: QImage | None = None) -> None:
        account = self._display.account
        self._avatar.setPixmap(avatar_pixmap(account.username if account else "",
                                            self._avatar.devicePixelRatioF(), image=image))
        show = getattr(self._pages["settings"], "set_avatar", None)
        if show is not None:
            show(image)

    def _load_avatar(self) -> None:
        account = self._display.account
        if self._closing is not None or not account or self.services.artwork is None:
            return
        from ..artwork import ArtRequest

        if self._avatar_token is not None:
            self._avatar_token.cancel()
        profile = self.services.foundation.progress.profile
        artwork = self.services.artwork
        size = round(64 * self.devicePixelRatioF())

        def load(token: Cancellation):
            stats = profile(account.id)
            token.check()
            if stats and stats.avatar:
                return artwork.load(ArtRequest("avatar", size, fragment=stats.avatar,
                                              username=account.username), token)
            return None

        def complete(result) -> None:
            if result is not None and self._avatar_token is token and not token.cancelled:
                image = QImage(result.rgba, result.width, result.height, result.width * 4,
                               QImage.Format.Format_RGBA8888)
                self._draw_avatar(image)

        token = self.submit(load, complete, _ignore, display=self._display)
        self._avatar_token = token

    def _open_accounts(self) -> None:
        if self._account_action_pending:
            return
        menu = QMenu(self._account_button)
        menu.setAccessibleName("Displayed account menu")
        menu.setToolTipsVisible(True)
        account = self._display.account
        choices = menu
        if account:
            title = menu.fontMetrics().elidedText(account.username, Qt.TextElideMode.ElideRight, 260)
            choices = QMenu(title, menu)
            choices.setToolTipsVisible(True)
            menu.addMenu(choices).setToolTip(account.username)
        for saved in self._accounts:
            name = choices.fontMetrics().elidedText(saved.username, Qt.TextElideMode.ElideRight, 260)
            action = choices.addAction(name)
            action.setToolTip(saved.username)
            if account:
                action.setCheckable(True)
                action.setChecked(saved.id == account.id)
            action.triggered.connect(lambda checked=False, aid=saved.id: self._select_account(aid))
        if self._accounts or account:
            menu.addSeparator()
        menu.addAction("Manage accounts" if account else "Add an account",
                       self.manage_accounts)
        if account:
            menu.addAction("Sign out", lambda: self._select_account(None))
        menu.aboutToHide.connect(self._account_button.setFocus)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self._account_button.mapToGlobal(
            QPoint(0, -menu.sizeHint().height())))

    def _select_account(self, account_id: int | None) -> None:
        accounts = self.services.foundation.accounts
        self._set_account_pending(True)

        def change(token: Cancellation) -> None:
            token.check()
            if account_id is None:
                accounts.sign_out()
            else:
                accounts.activate(account_id)

        def done(_: None) -> None:
            self._reload_accounts(frozenset({"accounts"}), home_on_change=True)
            if account_id == _account_id(self._display.account):
                self.navigate("home")

        def failed(error: TrackerError) -> None:
            self._set_account_pending(False)
            self._warn_account(error)

        self.submit(change, done, failed)

    def _set_account_pending(self, pending: bool) -> None:
        self._account_action_pending = pending
        self._account_button.setEnabled(not pending)

    def _warn_account(self, error: TrackerError) -> None:
        QMessageBox.warning(self, "Displayed account", redactor.redact(str(error)))

    def submit(self, work: Callable[[Cancellation], T], success: Callable[[T], None],
               failure: Callable[[TrackerError], None], *,
               display: Display | None = None) -> Cancellation:
        if self._closing is not None:
            raise Cancelled("The application is shutting down.")
        return self._dispatcher.submit(work, success, failure, display=display)

    def coordinate(self, name: str, work: Callable[[JobContext], T], success: Callable[[T], None],
                   failure: Callable[[TrackerError], None], *, display: Display) -> JobHandle[T]:
        if self._closing is not None or not self._current(display):
            raise Cancelled("The original displayed account is no longer available.")
        handle = self._jobs.start(name, _account_id(display.account), work)
        self._jobs_pending[handle.id] = display, handle, success, failure
        return handle

    def _job_update(self, snapshot: JobSnapshot) -> None:
        if self._closing is None:
            for widget in (*self._pages.values(), *self._details):
                if isinstance(widget, Page):
                    widget.job_changed(snapshot)
        if snapshot.state is JobState.RUNNING:
            return
        pending = self._jobs_pending.pop(snapshot.id, None)
        if pending is None or self._closing is not None:
            return
        display, handle, success, failure = pending
        if self._current(display):
            try:
                result = handle.result(timeout=0)
            except TrackerError as error:
                failure(error)
            else:
                success(result)
        elif snapshot.account_id is not None and snapshot.account_id == _account_id(self._display.account):
            self._publish_changes(_ALL_AREAS - {"accounts"})

    def _pump(self) -> None:
        self._dispatcher.drain(self._current)
        self._storage.drain(self._current)
        for snapshot in self._jobs.updates():
            self._job_update(snapshot)
        drained = self._dispatcher.idle and self._storage.idle and self._jobs.wait_idle(0)
        if drained and self._retired:
            for widget in self._retired:
                widget.deleteLater()
            self._retired.clear()
        if self._closing is not None and (drained or self._clock() - self._closing >= 5):
            if not drained:
                _retained_workers.append((self.services, self._dispatcher, self._storage))
                self.restore_timed_out = self.restore_source is not None
            self._timer.stop()
            self._allow_close = True
            self.close()

    def apply_window_state(self) -> None:
        mode = Qt.WindowState.WindowNoState
        if self._loaded_state.fullscreen:
            mode = Qt.WindowState.WindowFullScreen
        elif self._loaded_state.maximized:
            mode = Qt.WindowState.WindowMaximized
        self.setWindowState(Qt.WindowState.WindowNoState)
        size = self._normal_size
        self.winId()  # The frame size is known only once the native window exists.
        area = self.screen().availableGeometry()
        fitting = area.marginsRemoved(self.windowHandle().frameMargins()).size()
        # High display scaling can leave less room than the usual minimum.
        self.setMinimumSize(_MINIMUM_SIZE.boundedTo(fitting))
        # Also when maximized or fullscreen: this is the size it is restored down to.
        size = size.boundedTo(fitting)
        if size != self._normal_size:
            # The system may place a window this large partly behind the taskbar.
            self.move(area.left() + max(0, (fitting.width() - size.width()) // 2), area.top())
        self.resize(size)
        self.setWindowState(mode)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_geometry_timer") and self._closing is None:
            if not self.isMaximized() and not self.isFullScreen() and not self.isMinimized():
                self._normal_size = event.size()
            self._geometry_timer.start()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_geometry_timer")
                and self._closing is None):
            self._geometry_timer.start()

    def _save_geometry(self) -> None:
        geometry = self.normalGeometry()
        size = geometry.size().expandedTo(self.minimumSize()) if geometry.isValid() else self._normal_size
        prior = self._loaded_state
        maximized = prior.maximized if self.isMinimized() else self.isMaximized()
        fullscreen = prior.fullscreen if self.isMinimized() else self.isFullScreen()
        state = WindowState(size.width(), size.height(), maximized, fullscreen)
        self._loaded_state = state
        foundation = self.services.foundation
        self._storage.submit(lambda token: state.write(foundation), _ignore, _log_storage_error,
                             essential=True)

    def request_restore(self, source: Path) -> None:
        self.restore_source = source
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            event.accept()
            return
        event.ignore()
        if self._closing is not None:
            return
        self._geometry_timer.stop()
        self._save_geometry()
        self._closing = self._clock()
        self.setEnabled(False)
        self._set_visible(self._active_page(), False)
        self._dispatcher.shutdown()
        self._storage.shutdown()
        self._jobs.shutdown()
        self._jobs_pending.clear()


def _account_id(account: Account | None) -> int | None:
    return account.id if account else None


def _ignore(_: object) -> None:
    pass


def _log_storage_error(_: TrackerError) -> None:
    logging.getLogger(__name__).warning("Could not save application preferences")


def _release_key(version: str) -> tuple[int, int, int, int] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)([.-][A-Za-z0-9.]+)?", version)
    if match is None:
        return None
    major, minor, patch, prerelease = match.groups()
    return int(major), int(minor), int(patch), int(prerelease is None)
