"""Reusable semantic controls for pages, cards and dialogs."""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFrame, QLabel, QLayout, QLayoutItem, QLineEdit, QProgressBar,
    QPushButton, QVBoxLayout, QWidget,
)


def label(text: str, role: str = "secondary", parent: QWidget | None = None) -> QLabel:
    widget = QLabel(text, parent)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty("role", role)
    if role in {"title", "heading"}:
        widget.setAccessibleDescription("Heading")
    return widget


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


def search_field(name: str, parent: QWidget | None = None) -> QLineEdit:
    field = QLineEdit(parent)
    field.setAccessibleName(name)
    field.setPlaceholderText(name)
    field.setClearButtonEnabled(True)
    return field


def status_pill(text: str, tone: str = "", parent: QWidget | None = None) -> QLabel:
    widget = label(text, "pill", parent)
    widget.setProperty("tone", tone)
    return widget


class Panel(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "panel")


class MetricCard(Panel):
    def __init__(self, name: str, value: str | int | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(label(name, "caption"))
        self._name = name
        self._value = label("", "metric")
        self._caption = label("Not yet synced")
        layout.addWidget(self._value)
        layout.addWidget(self._caption)
        self.set_value(value)

    def set_value(self, value: str | int | None) -> None:
        self._value.setText("—" if value is None else str(value))
        self._caption.setVisible(value is None)
        description = "Unavailable, not yet synced" if value is None else str(value)
        self.setAccessibleName(f"{self._name}, {description}")


class ModeProgress(QWidget):
    def __init__(self, mode: str, completed: int | None, total: int | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode = mode
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._caption = label("")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setProperty("mode", mode.lower())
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
