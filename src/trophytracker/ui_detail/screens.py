"""Game achievement list and single-achievement presentation."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QHBoxLayout, QProgressBar, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..artwork import ArtRequest
from ..domain import DetailAchievement, ModeUnlock
from ..ui_home.widgets import image_slot, scroll_area
from ..ui_shell.components import Button, Panel, status_pill
from ..ui_shell.console_labels import console_abbreviation
from ..ui_shell.ports import AchievementRoute, Display, Services, ShellPort
from .badges import BadgeTable, badge_request
from .page import DetailPage, date_text, external, plain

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
        header = Panel()
        header_layout = QHBoxLayout(header)
        self.cover = image_slot(112, "")
        self.cover.setAccessibleName("Game cover")
        header_layout.addWidget(self.cover)
        metadata = QVBoxLayout()
        self.title = plain("Game details", "title")
        self.console = plain()
        metadata.addWidget(self.title)
        metadata.addWidget(self.console)
        metadata.addWidget(self.installation)
        actions = QHBoxLayout()
        self.add = Button("Add to list", compact=True)
        self.add.setEnabled(False)
        self.add.clicked.connect(lambda: self.add_to_list(self.add))
        self.community = Button("Discussion", variant="ghost", compact=True)
        self.community.clicked.connect(self._discussion)
        self.community.hide()
        for button in (self.play, self.configure, self.add, self.ra, self.community):
            actions.addWidget(button)
        actions.addStretch()
        metadata.addLayout(actions)
        header_layout.addLayout(metadata, 1)
        self.layout_main.addWidget(header)

        summary = Panel()
        summary_layout = QVBoxLayout(summary)
        selectors = QHBoxLayout()
        self.account = plain("", "heading")
        selectors.addWidget(self.account, 1)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Achievement mode")
        self.mode.addItems(("Hardcore", "Softcore"))
        self.mode.currentIndexChanged.connect(self._render_rows)
        selectors.addWidget(self.mode)
        summary_layout.addLayout(selectors)
        self.metrics = plain("Progress unavailable")
        summary_layout.addWidget(self.metrics)
        self.bar = QProgressBar()
        self.bar.setAccessibleName("Mode progress")
        self.bar.setFixedHeight(10)
        self.bar.setTextVisible(False)
        self.bar.hide()
        summary_layout.addWidget(self.bar)
        self.layout_main.addWidget(summary)

        controls = QHBoxLayout()
        controls.addWidget(plain("Achievements", "heading"), 1)
        self.filter = QComboBox()
        self.filter.setAccessibleName("Achievement filter")
        self.filter.addItems(("All", "Unlocked", "Missing"))
        widest = self.filter.fontMetrics().horizontalAdvance("Unlocked (999)")
        self.filter.setMinimumWidth(widest + 56)
        self.filter.currentIndexChanged.connect(self._render_rows)
        controls.addWidget(self.filter)
        self.sort = QComboBox()
        self.sort.setAccessibleName("Sort achievements")
        self.sort.addItems(("Set order", "Points (high to low)", "Title (A–Z)"))
        self.sort.currentIndexChanged.connect(self._render_rows)
        controls.addWidget(self.sort)
        self.layout_main.addLayout(controls)
        self.table = BadgeTable(services, shell)
        self.table.setAccessibleName("Achievements")
        self.table.setIconSize(QSize(36, 36))
        self.table.setHorizontalHeaderLabels(("Achievement", "Description", "Points", "State"))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 80)
        self.table.setColumnWidth(3, 178)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(58)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.activated.connect(lambda index: self._open(index.row()))
        self.layout_main.addWidget(self.table, 1)
        self.empty = plain("Loading achievement list…")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.layout_main.addWidget(self.empty, 1)
        self.table.hide()
        footer = QHBoxLayout()
        footer.addWidget(self.fresh, 1)
        self.view = Button("View achievement", compact=True)
        self.view.setEnabled(False)
        self.view.clicked.connect(lambda: self._open(self.table.currentRow()))
        self.table.itemSelectionChanged.connect(lambda: self.view.setEnabled(bool(self.table.selectedItems())))
        footer.addWidget(self.view)
        self.layout_main.addLayout(footer)
        self.layout_main.addWidget(self.status)

    @property
    def hardcore(self) -> bool:
        return self.mode.currentIndex() == 0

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
        request = ArtRequest("rom", 112, game=local.game, rom=local.copy,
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
        has_points = loaded and all(row.points is not None for row in rows)
        total = len(rows) if loaded else None
        earned = len(unlocked) if known else None
        earned_points = sum(row.points for row in unlocked) if known and has_points else None
        total_points = sum(row.points for row in rows) if has_points else None
        summary = summary_text(earned, total, earned_points, total_points)
        if event:
            event_summary = "Event progress unknown"
            if completion and completion.unlocked is not None and completion.total is not None:
                event_summary = (f"Event progress · {completion.unlocked}/{completion.total} achievements"
                                 f" · {completion.percentage:.1f}%")
            summary = f"{event_summary}\n{summary}" if rows else event_summary
        self.metrics.setText(summary)
        self.bar.setVisible(known and bool(rows))
        if known and rows:
            self.bar.setValue(round(100 * len(unlocked) / len(rows)))
            self.bar.setAccessibleName(f"{self.mode.currentText()} progress, {len(unlocked)} of {len(rows)}")
        filter_names = ("All", "Unlocked", "Missing")
        counts = (total, earned, len(missing) if known else None)
        for index, (name, count) in enumerate(zip(filter_names, counts)):
            self.filter.setItemText(index, f"{name} ({count})" if count is not None else name)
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
        self.empty.setVisible(not selected)
        if rows:
            self.empty.setText("No achievements match.")
        elif loaded:
            self.empty.setText("This game has no achievements.")
        else:
            self.empty.setText("Achievement list unavailable.")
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
                                            state_text(row.mode(hard), self.mode.currentText(),
                                                       via_hardcore=via_hardcore))):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 0:
                    item.setIcon(self.table.fallback)
                self.table.setItem(index, column, item)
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
            tuple(badge_request(row.badge, 36) for row in selected),
            tuple(row.mode(hard).unlocked is not True for row in selected),
        )


class AchievementPage(DetailPage):
    def __init__(self, services: Services, shell: ShellPort, route: AchievementRoute,
                 game_title: str = "game", hardcore: bool | None = None) -> None:
        super().__init__(services, shell, route.game_id, f"‹ Back to {game_title} achievements", route.achievement_id)
        self._mode_known = hardcore is not None
        self.hardcore = True if hardcore is None else hardcore
        content = QWidget()
        self.sections = QVBoxLayout(content)
        self.sections.setContentsMargins(0, 0, 0, 0)
        self.sections.setSpacing(12)
        self.layout_main.addWidget(scroll_area(content), 1)
        header = Panel()
        row = QHBoxLayout(header)
        self.badge = image_slot(96, "No badge")
        self.badge.setAccessibleName("Achievement badge")
        row.addWidget(self.badge)
        metadata = QVBoxLayout()
        self.pill = status_pill("Progress unavailable")
        metadata.addWidget(self.pill, alignment=Qt.AlignmentFlag.AlignLeft)
        self.title = plain("Achievement details", "title")
        self.description = plain()
        metadata.addWidget(self.title)
        metadata.addWidget(self.description)
        self.points = plain()
        metadata.addWidget(self.points)
        row.addLayout(metadata, 1)
        self.sections.addWidget(header)

        self.account_progress = plain()
        self.hard_state = status_pill("Hardcore · Progress unavailable")
        self.soft_state = status_pill("Softcore · Progress unavailable")
        chips = QHBoxLayout()
        for chip in (self.hard_state, self.soft_state):
            chip.setWordWrap(True)
            chips.addWidget(chip, 1)
        chips.addStretch()
        progress = self._section("Account progress", self.account_progress)
        progress.addLayout(chips)
        progress.addWidget(plain("Progress is refreshed from RetroAchievements. TrophyTracker does not detect unlocks itself."))

        self.game_info = plain()
        details = self._section("Details", self.game_info, self.installation)
        actions = QHBoxLayout()
        for button in (self.play, self.configure, self.ra):
            actions.addWidget(button)
        actions.addStretch()
        details.addLayout(actions)

        sync = self._section("Synchronization", self.fresh,
                             plain("Cached information remains available offline."), self.status)
        sync.addWidget(self.refresh_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.sections.addStretch()

    def _section(self, heading: str, *widgets) -> QVBoxLayout:
        panel = Panel()
        layout = QVBoxLayout(panel)
        layout.addWidget(plain(heading, "heading"))
        for widget in widgets:
            layout.addWidget(widget)
        self.sections.addWidget(panel)
        return layout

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
        self.pill.setText(state_text(mode, name,
                                     via_hardcore=not self.hardcore and soft_via_hardcore))
        set_tone(self.pill, "gold" if mode.unlocked else "")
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
            set_tone(chip, "gold" if state.unlocked else "")
        details_line = ("Softcore · Unlocked with hardcore"
                        if not self.hardcore and soft_via_hardcore
                        else f"{name} · {date_text(mode.date)}")
        self.game_info.setText(f"{self.local.game.title} · {points_text(row.points)}\n{details_line}")
        self._load_art(self.badge, badge_request(row.badge, 96), "No badge", grey=not badge_unlocked)
