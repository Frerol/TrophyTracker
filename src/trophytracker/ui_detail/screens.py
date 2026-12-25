"""Game achievement list and single-achievement presentation."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QHeaderView, QHBoxLayout, QSizePolicy, QStackedWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..artwork import ArtRequest
from ..domain import DetailAchievement, ModeUnlock
from ..ui_home.widgets import image_slot, scroll_area
from ..ui_shell.components import (
    Button, ChipGroup, FlowLayout, Message, Panel, Switch, pill_combo, progress_bar,
    status_pill, tab_bar,
)
from ..ui_shell.console_labels import console_abbreviation
from ..ui_shell.ports import AchievementRoute, Display, Services, ShellPort
from .badges import BADGE_SIZE, BadgeTable, badge_request
from .comments import CommentsPanel
from .page import DetailPage, date_text, external, plain
from .rows import ROW_HEIGHT, UNLOCKED_ROLE, AchievementDelegate

_UNAVAILABLE = "Unavailable"


def state_text(mode: ModeUnlock, name: str, *, via_hardcore: bool = False) -> str:
    if via_hardcore:
        return "Unlocked with hardcore"
    if mode.unlocked is None:
        return "Progress unavailable"
    return f"Unlocked in {name.lower()}" if mode.unlocked else "Locked"


def _softcore_via_hardcore(row: DetailAchievement) -> bool:
    return (row.softcore.unlocked is True and row.softcore.date is None
            and row.hardcore.unlocked is True)


def points_text(points: int | None) -> str:
    return f"{points} points" if points is not None else "Points unavailable"


def summary_text(earned: int | None, total: int | None,
                 earned_points: int | None, total_points: int | None) -> str:
    """Describe known progress without presenting unknown counts as zero."""
    if earned is None and total is None and earned_points is None and total_points is None:
        return "Progress not loaded yet"
    parts = []
    if earned is not None and total is not None:
        parts.append(f"{earned}/{total} achievements")
    else:
        parts.append("Achievements unavailable")
    if earned_points is not None and total_points is not None:
        parts.append(f"{earned_points}/{total_points} points")
    else:
        parts.append("Points unavailable")
    return " · ".join(parts)


class ModeSummary(QWidget):
    """Unlocked achievements and points of one mode, with its own bar."""

    def __init__(self, mode: str) -> None:
        super().__init__()
        self._mode = mode
        self.summary = "Progress not loaded yet"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(plain(mode, ""))
        self.value = plain()
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
        row.addWidget(self.value, 1)
        layout.addLayout(row)
        self.bar = progress_bar(f"{mode} progress", mode=mode)
        layout.addWidget(self.bar)
        self.set_progress(None, None, None, None)

    def set_progress(self, earned: int | None, total: int | None,
                     earned_points: int | None, total_points: int | None) -> None:
        self.summary = summary_text(earned, total, earned_points, total_points)
        text = self.summary.replace(" achievements", "").replace(" points", " pts")
        self.value.setText("Not loaded yet" if self.summary == "Progress not loaded yet" else text)
        self.setAccessibleName(f"{self._mode}: {self.summary}")
        known = earned is not None and bool(total)
        self.bar.setVisible(known)
        if known:
            self.bar.setRange(0, total)
            self.bar.setValue(earned)


def set_tone(widget, tone: str) -> None:
    widget.setProperty("tone", tone)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class GamePage(DetailPage):
    def __init__(self, services: Services, shell: ShellPort, game_id: int, origin: str) -> None:
        super().__init__(services, shell, game_id, f"‹ Back to {origin}")
        self._rows: tuple[DetailAchievement, ...] = ()
        self._shown_mode = True
        self._rendered = False
        columns = QHBoxLayout()
        columns.setSpacing(20)
        self.layout_main.addLayout(columns, 1)
        self.side = scroll_area(self._build_side())
        self.side.setFixedWidth(300)
        columns.addWidget(self.side)
        right = QVBoxLayout()
        right.setSpacing(14)
        columns.addLayout(right, 1)
        self.tabs = tab_bar("Game sections")
        self.tabs.addTab("Achievements")
        self.tabs.addTab("Comments")
        right.addWidget(self.tabs)
        self.sections = QStackedWidget()
        self.tabs.currentChanged.connect(self.sections.setCurrentIndex)
        right.addWidget(self.sections, 1)
        achievements = QWidget()
        content = QVBoxLayout(achievements)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(14)
        self.sections.addWidget(achievements)
        self.comments_panel = CommentsPanel(services, shell, "game", game_id, self.comments)
        self.comments_panel.loaded.connect(
            lambda total: self.tabs.setTabText(1, f"Comments {total:,}" if total else "Comments"))
        self.sections.addWidget(scroll_area(self.comments_panel))

        self.filter = ChipGroup("Achievement filter", ("All", "Unlocked", "Missing"))
        self.filter.currentIndexChanged.connect(self._render_rows)
        self.mode = Switch("Hardcore")
        self.mode.setToolTip("On shows hardcore unlocks; off shows softcore unlocks")
        self.mode.setChecked(True)
        self.mode.toggled.connect(self._render_rows)
        self.sort = pill_combo("Sort achievements", ("Set order", "Points (high to low)", "Title (A–Z)"))
        self.sort.currentIndexChanged.connect(self._render_rows)
        self.controls = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.controls.setSpacing(10)
        self.controls.addWidget(self.filter, 1)
        selectors = QHBoxLayout()
        selectors.setSpacing(8)
        selectors.addWidget(self.mode)
        selectors.addWidget(self.sort)
        selectors.addStretch()
        self.controls.addLayout(selectors)
        content.addLayout(self.controls)
        content.addWidget(self.problem)
        self.table = BadgeTable(services, shell)
        self.table.setProperty("role", "cards")
        self.table.setAccessibleName("Achievements")
        self.table.setIconSize(QSize(BADGE_SIZE, BADGE_SIZE))
        self.table.setHorizontalHeaderLabels(("Achievement", "Description", "Points", "State"))
        self.table.setItemDelegate(AchievementDelegate(self.table))
        # The delegate paints the whole row in the first column.
        for column in (1, 2, 3):
            self.table.setColumnHidden(column, True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setMouseTracking(True)
        self.table.viewport().setAutoFillBackground(False)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalScrollBar().setSingleStep(ROW_HEIGHT // 2)
        self.table.opened.connect(self._open)
        content.addWidget(self.table, 1)
        self.empty = Message("Loading achievement list…", icon="i")
        self.show_all = Button("Show all achievements", compact=True)
        self.show_all.clicked.connect(lambda: self.filter.setCurrentIndex(0))
        self.show_all.hide()
        self.empty.add_action(self.show_all)
        content.addWidget(self.empty)
        content.addStretch()
        self.table.hide()

    def _build_side(self) -> Panel:
        panel = Panel()
        side = QVBoxLayout(panel)
        side.setContentsMargins(16, 12, 16, 16)
        side.setSpacing(12)
        side.addWidget(self.back_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.cover = image_slot(160)
        self.cover.setAccessibleName("Game cover")
        side.addWidget(self.cover, alignment=Qt.AlignmentFlag.AlignHCenter)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        self.title = plain("Game details", "dialogTitle")
        self.console = plain()
        heading.addWidget(self.title)
        heading.addWidget(self.console)
        side.addLayout(heading)
        self.account = plain("", "caption")
        side.addWidget(self.account)
        self.event_progress = plain()
        self.event_progress.hide()
        side.addWidget(self.event_progress)
        self.summaries = {True: ModeSummary("Hardcore"), False: ModeSummary("Softcore")}
        for summary in self.summaries.values():
            side.addWidget(summary)
        side.addWidget(self.play)
        side.addWidget(self.configure)
        side.addWidget(self.installation)
        side.addWidget(self.rom_path)
        self.add = Button("Add to list", compact=True)
        self.add.setEnabled(False)
        self.add.clicked.connect(lambda: self.add_to_list(self.add))
        self.community = Button("Discussion", compact=True)
        self.community.setToolTip("Open the game's forum topic in the browser")
        self.community.clicked.connect(self._discussion)
        self.community.hide()
        actions = FlowLayout()
        for button in (self.add, self.ra, self.community):
            button.setProperty("compact", True)
            actions.addWidget(button)
        side.addLayout(actions)
        side.addWidget(self.fresh)
        side.addWidget(self.refresh_button)
        side.addWidget(self.status)
        side.addStretch()
        return panel

    def _show_problem(self, title: str, body: str, *, sign_in: bool = False) -> None:
        super()._show_problem(title, body, sign_in=sign_in)
        if not self.local.progress.achievements:
            # The problem already explains why there is no list.
            self.empty.hide()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        narrow = self.width() < 960
        self.side.setFixedWidth(272 if narrow else 300)
        self.controls.setDirection(QBoxLayout.Direction.TopToBottom if narrow
                                   else QBoxLayout.Direction.LeftToRight)

    @property
    def hardcore(self) -> bool:
        return self.mode.isChecked()

    def set_display(self, display: Display) -> None:
        super().set_display(display)
        self.table.display = display
        self.account.setText(display.account.username if display.account else "No account selected")
        self.add.setEnabled(display.account is not None)

    def set_visible(self, visible: bool) -> None:
        super().set_visible(visible)
        if not visible:
            self.table.stop()

    def _render(self) -> None:
        super()._render()
        local = self.local
        self.title.setText(local.game.title)
        self.console.setText(local.console)
        self.community.setVisible(local.progress.forum_topic is not None)
        abbreviation = console_abbreviation(local.game.console_id, local.console)
        request = ArtRequest("rom", 160, game=local.game, rom=local.copy,
                             console_name=local.console, title=local.game.title,
                             fragment=local.progress.cover)
        self._load_art(self.cover, request, abbreviation)
        self._render_rows()

    def _discussion(self) -> None:
        if self.local and self.local.progress.forum_topic:
            external("forums/topic", self.local.progress.forum_topic)

    def _open(self, index: int) -> None:
        if 0 <= index < len(self._rows):
            self.shell.open_achievement(AchievementRoute(self.game_id, self._rows[index].id))

    def _render_rows(self) -> None:
        if self.local is None:
            return
        progress = self.local.progress
        rows = progress.achievements
        event = self.local.game.console_id == 101
        completion = progress.completion
        loaded = progress.checked_at is not None and (
            bool(rows) or not event or (completion is not None and completion.total == 0))
        hard = self.hardcore
        unlocked = tuple(row for row in rows if row.mode(hard).unlocked is True)
        missing = tuple(row for row in rows if row.mode(hard).unlocked is False)
        known = loaded and len(unlocked) + len(missing) == len(rows)
        total = len(rows) if loaded else None
        earned = len(unlocked) if known else None
        for summary_mode, summary in self.summaries.items():
            summary.setVisible(bool(rows) or not event)
            summary.set_progress(*self._mode_counts(rows, summary_mode) if loaded else (None,) * 4)
        self.event_progress.setVisible(event)
        if event:
            text = "Event progress unknown"
            if completion and completion.unlocked is not None and completion.total is not None:
                text = (f"Event progress · {completion.unlocked}/{completion.total} achievements"
                        f" · {completion.percentage:.1f}%")
            self.event_progress.setText(text)
        filter_names = ("All", "Unlocked", "Missing")
        counts = (total, earned, len(missing) if known else None)
        for index, (name, count) in enumerate(zip(filter_names, counts)):
            self.filter.setItemText(index, f"{name} {count}" if count is not None else name)
        selected = (rows, unlocked, missing)[self.filter.currentIndex()]
        sort_index = self.sort.currentIndex()

        def arranged(group: tuple[DetailAchievement, ...]) -> tuple[DetailAchievement, ...]:
            if sort_index == 1:
                return tuple(sorted(group, key=lambda row: (row.points is None, -(row.points or 0))))
            if sort_index == 2:
                return tuple(sorted(group, key=lambda row: (row.title or "").casefold()))
            return tuple(group)

        unlocked_rows = tuple(row for row in selected if row.mode(hard).unlocked is True)
        other_rows = tuple(row for row in selected if row.mode(hard).unlocked is not True)
        selected = arranged(unlocked_rows) + arranged(other_rows)
        self.table.setVisible(bool(selected))
        self.show_all.setVisible(bool(rows))
        if rows:
            self.empty.set_message("No achievements match.", "No achievement of this game is in this filter.")
        elif loaded:
            self.empty.set_message("This game has no achievements.", "")
        else:
            self.empty.set_message("Achievement list unavailable.",
                                   "It has not been downloaded for this account yet.")
        self.empty.setVisible(not selected)
        if self._rendered and selected == self._rows and hard == self._shown_mode:
            return
        index = self.table.currentRow()
        previous = self._rows[index].id if 0 <= index < len(self._rows) else None
        bar = self.table.verticalScrollBar()
        scroll = bar.value()
        top_index = self.table.rowAt(0)
        top_id = self._rows[top_index].id if 0 <= top_index < len(self._rows) else None
        row_height = self.table.verticalHeader().defaultSectionSize()
        top_offset = max(0, scroll - top_index * row_height) if top_index >= 0 else 0
        self._rows, self._shown_mode = selected, hard
        self._rendered = True
        self.table.clearContents()
        self.table.setRowCount(len(selected))
        current = -1
        for index, row in enumerate(selected):
            via_hardcore = not hard and _softcore_via_hardcore(row)
            for column, value in enumerate((row.title or "Title unavailable", row.description or "Description unavailable",
                                            str(row.points) if row.points is not None else _UNAVAILABLE,
                                            state_text(row.mode(hard), "Hardcore" if hard else "Softcore",
                                                       via_hardcore=via_hardcore))):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setIcon(self.table.fallback)
                    item.setData(UNLOCKED_ROLE, row.mode(hard).unlocked is True)
                self.table.setItem(index, column, item)
            cells = [self.table.item(index, column).text() for column in range(4)]
            first = self.table.item(index, 0)
            first.setToolTip(f"{cells[0]}\n{cells[1]}")
            first.setData(Qt.ItemDataRole.AccessibleTextRole,
                          f"{cells[0]}. {cells[1]}. {points_text(row.points)}. {cells[3]}.")
            if row.id == previous:
                current = index
        self.table.clearSelection()
        if current >= 0:
            self.table.selectRow(current)
        else:
            self.table.setCurrentItem(None)
        if top_id is not None:
            new_top = next((index for index, row in enumerate(selected) if row.id == top_id), None)
            target = new_top * row_height + top_offset if new_top is not None else scroll
        else:
            target = scroll
        bar.setValue(max(0, min(target, bar.maximum())))
        self.table.replace_badges(
            tuple(badge_request(row.badge, BADGE_SIZE) for row in selected),
            tuple(row.mode(hard).unlocked is not True for row in selected),
        )

    @staticmethod
    def _mode_counts(rows: tuple[DetailAchievement, ...], hard: bool,
                     ) -> tuple[int | None, int, int | None, int | None]:
        unlocked = [row for row in rows if row.mode(hard).unlocked is True]
        known = all(row.mode(hard).unlocked is not None for row in rows)
        has_points = all(row.points is not None for row in rows)
        return (len(unlocked) if known else None, len(rows),
                sum(row.points for row in unlocked) if known and has_points else None,
                sum(row.points for row in rows) if has_points else None)


class AchievementPage(DetailPage):
    def __init__(self, services: Services, shell: ShellPort, route: AchievementRoute,
                 game_title: str = "game", hardcore: bool | None = None) -> None:
        super().__init__(services, shell, route.game_id, f"‹ Back to {game_title} achievements", route.achievement_id)
        self._mode_known = hardcore is not None
        self.hardcore = True if hardcore is None else hardcore
        self.layout_main.addWidget(self.back_button, alignment=Qt.AlignmentFlag.AlignLeft)
        content = QWidget()
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight, content)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(20)
        self.layout_main.addWidget(scroll_area(content), 1)
        main = QVBoxLayout()
        main.setSpacing(16)
        self.columns.addLayout(main, 1)

        header = Panel()
        header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(header)
        row.setContentsMargins(18, 18, 18, 18)
        row.setSpacing(20)
        self.badge = image_slot(96, "No badge")
        self.badge.setAccessibleName("Achievement badge")
        row.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignTop)
        metadata = QVBoxLayout()
        metadata.setSpacing(8)
        self.title = plain("Achievement details", "title")
        self.description = plain("", "")
        metadata.addWidget(self.title)
        metadata.addWidget(self.description)
        chips = FlowLayout()
        self.points = status_pill("Points unavailable")
        self.pill = status_pill("Progress unavailable")
        chips.addWidget(self.points)
        chips.addWidget(self.pill)
        metadata.addLayout(chips)
        metadata.addStretch()
        row.addLayout(metadata, 1)
        actions = QVBoxLayout()
        actions.setSpacing(8)
        for button in (self.play, self.configure, self.ra):
            actions.addWidget(button)
        actions.addStretch()
        row.addLayout(actions)
        main.addWidget(header)
        main.addWidget(self.problem)

        self.account_progress = plain("", "")
        self.hard_state = status_pill("Hardcore · Progress unavailable")
        self.soft_state = status_pill("Softcore · Progress unavailable")
        progress = self._section(main, "Account progress", self.account_progress)
        states = FlowLayout()
        states.addWidget(self.hard_state)
        states.addWidget(self.soft_state)
        progress.addLayout(states)
        progress.addWidget(plain("Progress is refreshed from RetroAchievements. "
                                 "TrophyTracker does not detect unlocks itself."))
        self.comments_panel = CommentsPanel(services, shell, "achievement", route.achievement_id, self.comments)
        self._main = main
        self._comments_at = main.count()
        main.addWidget(self.comments_panel)
        main.addStretch(1)

        self.aside = QWidget()
        aside = QVBoxLayout(self.aside)
        aside.setContentsMargins(0, 0, 0, 0)
        aside.setSpacing(16)
        self.columns.addWidget(self.aside)
        self.game_info = plain()
        self._section(aside, "Information", self.game_info, self.installation, self.rom_path)
        sync = self._section(aside, "Synchronization", self.fresh,
                             plain("Cached information remains available offline."), self.status)
        sync.addWidget(self.refresh_button, alignment=Qt.AlignmentFlag.AlignLeft)
        aside.addStretch(1)

    @staticmethod
    def _section(column: QVBoxLayout, heading: str, *widgets: QWidget) -> QVBoxLayout:
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(plain(heading, "heading"))
        for widget in widgets:
            layout.addWidget(widget)
        column.addWidget(panel)
        return layout

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        narrow = self.width() < 960
        self.columns.setDirection(QBoxLayout.Direction.TopToBottom if narrow
                                  else QBoxLayout.Direction.LeftToRight)
        # In one column, a long list of comments comes after everything else.
        if narrow and self.columns.indexOf(self.comments_panel) < 0:
            self.columns.addWidget(self.comments_panel)
        elif not narrow and self._main.indexOf(self.comments_panel) < 0:
            self._main.insertWidget(self._comments_at, self.comments_panel)
        self.aside.setMinimumWidth(0 if narrow else 290)
        self.aside.setMaximumWidth(16777215 if narrow else 290)

    def _render(self) -> None:
        super()._render()
        self._set_back_label(f"‹ Back to {self.local.game.title} achievements")
        row = next((row for row in self.local.progress.achievements if row.id == self.achievement_id), None)
        if row is None:
            row = DetailAchievement(self.achievement_id, None, None, None, None)
        mode = row.mode(self.hardcore)
        if self._mode_known:
            badge_unlocked = mode.unlocked is True
        else:
            badge_unlocked = row.hardcore.unlocked is True or row.softcore.unlocked is True
        name = "Hardcore" if self.hardcore else "Softcore"
        soft_via_hardcore = _softcore_via_hardcore(row)
        self.title.setText(row.title or "Achievement title unavailable")
        self.description.setText(row.description or "Description unavailable")
        self.points.setText(points_text(row.points))
        set_tone(self.points, "gold" if row.points is not None else "")
        self.pill.setText(state_text(mode, name,
                                     via_hardcore=not self.hardcore and soft_via_hardcore))
        set_tone(self.pill, "success" if mode.unlocked else "")
        account = self.display.account.username if self.display.account else "the displayed account"
        states = (row.hardcore.unlocked, row.softcore.unlocked)
        if True in states:
            self.account_progress.setText(f"Unlocked for {account}.")
        elif states == (False, False):
            self.account_progress.setText(f"This achievement is not unlocked for {account}.")
        else:
            self.account_progress.setText(f"Unlock status is unavailable for {account}.")
        for chip, state, mode_name in ((self.hard_state, row.hardcore, "Hardcore"),
                                        (self.soft_state, row.softcore, "Softcore")):
            if mode_name == "Softcore" and soft_via_hardcore:
                chip.setText("Softcore · Unlocked with hardcore")
            else:
                text = "Unlocked" if state.unlocked else "Locked" if state.unlocked is False else _UNAVAILABLE
                chip.setText(f"{mode_name} · {text} · {date_text(state.date)}")
            set_tone(chip, "success" if state.unlocked else "")
        details_line = ("Softcore · Unlocked with hardcore"
                        if not self.hardcore and soft_via_hardcore
                        else f"{name} · {date_text(mode.date)}")
        self.game_info.setText(f"{self.local.game.title} · {points_text(row.points)}\n{details_line}")
        self._load_art(self.badge, badge_request(row.badge, 96), "No badge", grey=not badge_unlocked)
