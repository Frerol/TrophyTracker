"""Reusable semantic controls for pages, cards and dialogs."""
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFocusEvent, QFont, QHideEvent, QImage, QKeyEvent, QKeySequence, QMouseEvent,
    QPainter, QPainterPath, QPaintEvent, QPen, QPixmap, QResizeEvent, QShortcut, QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLayout,
    QLayoutItem, QLineEdit, QProgressBar,
    QPushButton, QSizePolicy, QTabBar, QVBoxLayout, QWidget,
)


from .theme import COLORS


def label(text: str, role: str = "secondary", parent: QWidget | None = None) -> QLabel:
    widget = QLabel(text, parent)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty("role", role)
    if role in {"title", "heading", "dialogTitle"}:
        widget.setAccessibleDescription("Heading")
    return widget


def show_with_text(widget: QWidget, has_text: bool) -> None:
    """Show a message only when it says something, never as a window of its own."""
    if not has_text or widget.parentWidget() is not None:
        widget.setVisible(has_text)


def wrapped(text: str, role: str = "secondary") -> QLabel:
    widget = label(text, role)
    widget.setWordWrap(True)
    return widget


class StatusLabel(QLabel):
    """A wrapped line that takes no space while it has nothing to say."""

    def __init__(self, name: str, text: str = "") -> None:
        super().__init__()
        self.setProperty("role", "secondary")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setAccessibleName(name)
        self.setText(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        show_with_text(self, bool(text))

    def clear(self) -> None:
        self.setText("")


class ElidedLabel(QLabel):
    """Keep the full text available when the available width changes."""

    def __init__(self, text: str, role: str = "", *, middle: bool = False) -> None:
        super().__init__()
        self.setProperty("role", role)
        self._mode = Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self.setAccessibleName(text)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full, self._mode, self.contentsRect().width()))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()


def field_label(text: str, field: QWidget, key: str) -> QLabel:
    """Label a field above it; Alt+key focuses the field without underlining a letter."""
    item = label(text)
    item.setBuddy(field)
    shortcut = QShortcut(QKeySequence(f"Alt+{key}"), field)
    shortcut.activated.connect(lambda: field.setFocus(Qt.FocusReason.ShortcutFocusReason))
    return item


class TitleLink(QPushButton):
    """A title that opens its item and elides like a label."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setProperty("role", "titleLink")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._full = text
        self.setToolTip(text)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        text = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, self.width())
        self.setText(text.replace("&", "&&"))


class Button(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None, *,
                 variant: str = "secondary", compact: bool = False) -> None:
        super().__init__(text, parent)
        self.setProperty("variant", variant)
        self.setProperty("compact", compact)
        self.setCheckable(variant in {"chip", "nav"})

    def _set_keyboard_focus(self, enabled: bool) -> None:
        if self.property("variant") != "nav" or self.property("keyboardFocus") == enabled:
            return
        self.setProperty("keyboardFocus", enabled)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def focusInEvent(self, event: QFocusEvent) -> None:
        self._set_keyboard_focus(event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        ))
        super().focusInEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._set_keyboard_focus(False)
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self._set_keyboard_focus(True)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class Switch(QCheckBox):
    """An on/off switch with its label."""

    _TRACK = QSize(40, 22)

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(self._TRACK.width() + width + 18, max(36, self.fontMetrics().height() + 8))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, position: QPoint) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(QPoint(3, (self.height() - self._TRACK.height()) // 2), self._TRACK)
        on = self.isChecked()
        painter.setPen(QPen(QColor(COLORS["gold" if on else "outline"]), 1))
        painter.setBrush(QColor(COLORS["gold" if on else "raised"]))
        painter.drawRoundedRect(track, 11, 11)
        knob = QRectF(0, 0, 16, 16)
        knob.moveCenter(track.center())
        knob.moveLeft(track.right() - 19 if on else track.left() + 3)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["on_gold" if on else "secondary"]))
        painter.drawEllipse(knob)
        painter.setPen(QColor(COLORS["text"]))
        painter.drawText(self.rect().adjusted(self._TRACK.width() + 12, 0, 0, 0),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        if self.hasFocus():
            painter.setPen(QPen(QColor(COLORS["turquoise"]), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), 13, 13)


def search_field(name: str, parent: QWidget | None = None) -> QLineEdit:
    field = text_field(name, name, parent)
    field.setClearButtonEnabled(True)
    return field


def pill_combo(name: str, texts: tuple[str, ...] = ()) -> QComboBox:
    combo = QComboBox()
    combo.setAccessibleName(name)
    combo.setProperty("variant", "pill")
    combo.addItems(texts)
    return combo


def text_field(name: str, placeholder: str = "", parent: QWidget | None = None) -> QLineEdit:
    field = QLineEdit(parent)
    field.setAccessibleName(name)
    field.setPlaceholderText(placeholder)
    return field


def tab_bar(name: str) -> QTabBar:
    tabs = QTabBar()
    tabs.setAccessibleName(name)
    tabs.setExpanding(False)
    tabs.setUsesScrollButtons(False)
    tabs.setDrawBase(False)
    return tabs


def progress_bar(name: str, *, mode: str = "") -> QProgressBar:
    bar = QProgressBar()
    bar.setTextVisible(False)
    bar.setFixedHeight(6)
    bar.setAccessibleName(name)
    bar.setProperty("mode", mode.lower())
    return bar


def status_pill(text: str, tone: str = "", parent: QWidget | None = None) -> QLabel:
    widget = label(text, "pill", parent)
    widget.setProperty("tone", tone)
    return widget


class Panel(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "panel")


def divider() -> QFrame:
    line = QFrame()
    line.setProperty("role", "divider")
    line.setFixedHeight(1)
    return line


class EditorDialog(QDialog):
    """A rounded, frameless modal editor over its dimmed owner window."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "editor")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._shade: QWidget | None = None

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(COLORS["divider"]), 1))
        painter.setBrush(QColor(COLORS["panel"]))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # The window has no title bar, so its empty areas move it.
        handle = self.windowHandle()
        if event.button() == Qt.MouseButton.LeftButton and handle is not None:
            handle.startSystemMove()
        super().mousePressEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        owner = self.parentWidget()
        if owner is not None and self.isModal() and self._shade is None:
            window = owner.window()
            shade = QWidget(window)
            shade.setProperty("role", "scrim")
            shade.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            shade.setGeometry(window.rect())
            shade.show()
            shade.raise_()
            self._shade = shade
            window.installEventFilter(self)
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        if self._shade is not None:
            self._shade.parent().removeEventFilter(self)
            self._shade.hide()
            self._shade.deleteLater()
            self._shade = None
        super().hideEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._shade is not None and watched == self._shade.parent() and event.type() == QEvent.Type.Resize:
            self._shade.setGeometry(watched.rect())
        return super().eventFilter(watched, event)


def avatar_pixmap(name: str, scale: float, *, size: int = 40,
                  image: QImage | None = None) -> QPixmap:
    pixmap = QPixmap(round(size * scale), round(size * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    circle = QRectF(1, 1, size - 2, size - 2)
    painter = QPainter(pixmap)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(circle)
    painter.setClipPath(clip)
    painter.fillPath(clip, QColor(COLORS["turquoise"]))
    if image is None:
        font = QFont(QApplication.font())
        font.setPixelSize(size // 2)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["on_gold"]))
        painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, name[:1].upper() or "?")
    else:
        painter.drawImage(circle, image)
    painter.setClipping(False)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(COLORS["gold"]), 2))
    painter.drawEllipse(circle)
    painter.end()
    return pixmap


class IconTile(QLabel):
    def __init__(self, text: str, size: int = 40, *, tone: str = "") -> None:
        super().__init__()
        self.setProperty("role", "tile")
        self.setProperty("tone", tone)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tile_text = text

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.pixmap().isNull() and self._tile_text:
            painter = QPainter(self)
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._tile_text)


class Message(Panel):
    """Inline state with a heading, recovery context and optional actions."""

    def __init__(self, title: str = "", body: str = "", *, icon: str = "!",
                 tone: str = "", inset: bool = False) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        if inset:
            self.setProperty("role", "message")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*((0, 0, 0, 0) if inset else (16, 14, 16, 14)))
        layout.setSpacing(8)
        content = QHBoxLayout()
        content.setSpacing(10)
        self.icon = IconTile(icon, 32, tone=tone)
        content.addWidget(self.icon, alignment=Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(3)
        self.title = wrapped("", "heading")
        self.body = wrapped("")
        column.addWidget(self.title)
        column.addWidget(self.body)
        column.addStretch(1)
        content.addLayout(column, 1)
        layout.addLayout(content)
        self._actions = FlowLayout()
        layout.addLayout(self._actions)
        self.set_message(title, body)

    def set_message(self, title: str, body: str) -> None:
        self.title.setText(title)
        self.title.setVisible(bool(title))
        self.body.setText(body)
        self.body.setVisible(bool(body))
        show_with_text(self, bool(title or body))

    def add_action(self, button: Button) -> None:
        self._actions.addWidget(button)


class ChipGroup(QWidget):
    """One choice from a wrapping row of chips."""

    currentIndexChanged = Signal(int)

    def __init__(self, name: str, texts: tuple[str, ...]) -> None:
        super().__init__()
        self.setAccessibleName(name)
        layout = FlowLayout(self)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._group = QButtonGroup(self)
        for index, text in enumerate(texts):
            chip = Button(text, variant="chip")
            chip.setAccessibleDescription(name)
            self._group.addButton(chip, index)
            layout.addWidget(chip)
        self._group.button(0).setChecked(True)
        self._group.idToggled.connect(
            lambda index, checked: self.currentIndexChanged.emit(index) if checked else None)

    def currentIndex(self) -> int:
        return self._group.checkedId()

    def setCurrentIndex(self, index: int) -> None:
        self._group.button(index).setChecked(True)

    def itemText(self, index: int) -> str:
        return self._group.button(index).text()

    def setItemText(self, index: int, text: str) -> None:
        self._group.button(index).setText(text)

    def count(self) -> int:
        return len(self._group.buttons())


class MetricCard(Panel):
    def __init__(self, name: str, value: str | int | None,
                 parent: QWidget | None = None, *, action: Button | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(0)
        layout.addWidget(label(name))
        self._name = name
        self._value = label("", "metric")
        self._caption = wrapped("Not synced yet")
        layout.addWidget(self._value)
        layout.addWidget(self._caption)
        if action is not None:
            self._caption.hide()
            layout.addWidget(action, alignment=Qt.AlignmentFlag.AlignLeft)
        self._action = action
        layout.addStretch()
        self.set_value(value)

    def set_value(self, value: str | int | None, note: str = "") -> None:
        text = f"{value:,}" if isinstance(value, int) else value
        self._value.setText("—" if text is None else text)
        self._caption.setText("Not synced yet" if value is None else note)
        description = f"{self._name}, {text if text is not None else 'unavailable, not synced yet'}"
        if value is not None and note:
            description += f", {note}"
        self.setAccessibleName(description)
        self.setAccessibleDescription(description)


class ModeProgress(QWidget):
    def __init__(self, mode: str, completed: int | None, total: int | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode = mode
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._caption = label("")
        self.bar = progress_bar(f"{mode} progress", mode=mode)
        layout.addWidget(self._caption)
        layout.addWidget(self.bar)
        self.set_progress(completed, total)

    def set_progress(self, completed: int | None, total: int | None) -> None:
        known = completed is not None and total is not None
        self.bar.setVisible(known)
        text = f"{self._mode} · Progress unavailable"
        if completed is not None and total is not None:
            self.bar.setRange(0, max(1, total))
            self.bar.setValue(min(max(0, completed), max(0, total)))
            text = f"{self._mode} · {completed}/{total} achievements"
        self._caption.setText(text)
        self.setAccessibleName(text)
        self.bar.setAccessibleName(text)


class FlowLayout(QLayout):
    """Wrap controls without removing them from the keyboard focus order."""

    def __init__(self, parent: QWidget | None = None, *, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), False)

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect: QRect, apply: bool) -> int:
        area = rect.marginsRemoved(self.contentsMargins())
        x, y, row = area.x(), area.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            size.setWidth(max(item.minimumSize().width(), min(size.width(), area.width())))
            if row and x + size.width() > area.x() + area.width():
                x, y, row = area.x(), y + row + self.spacing(), 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + self.spacing()
            row = max(row, size.height())
        return y + row - rect.y() + self.contentsMargins().bottom()
