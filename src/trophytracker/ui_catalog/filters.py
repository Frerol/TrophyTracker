"""Keyboard-operable filter popups that stay open during checklist edits."""
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QSpinBox, QVBoxLayout, QWidget,
)

from ..ui_shell.components import Button, label


def popup(anchor: Button, name: str) -> QDialog:
    dialog = QDialog(anchor, Qt.WindowType.Popup)
    dialog.setWindowTitle(name)
    dialog.setAccessibleName(name)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.finished.connect(lambda _: anchor.setFocus())
    return dialog


def show_popup(dialog: QDialog, anchor: Button, focus: QWidget) -> None:
    dialog.adjustSize()
    point = anchor.mapToGlobal(anchor.rect().bottomLeft())
    screen = anchor.screen().availableGeometry()
    point.setX(max(screen.left(), min(point.x(), screen.right() - dialog.width())))
    if point.y() + dialog.height() > screen.bottom():
        point.setY(max(screen.top(), anchor.mapToGlobal(anchor.rect().topLeft()).y() - dialog.height()))
    dialog.move(point)
    dialog.show()
    focus.setFocus()


def checklist[K](anchor: Button, name: str, options: tuple[tuple[K, str], ...],
                 selected: tuple[K, ...], changed: Callable[[tuple[K, ...]], None],
                 *, all_text: str = "") -> None:
    dialog = popup(anchor, name)
    layout = QVBoxLayout(dialog)
    view = QListWidget()
    view.setAccessibleName(name)
    if not options and not all_text:
        layout.addWidget(label("No lists yet."))
        done = Button("Close", compact=True)
        done.clicked.connect(dialog.accept)
        layout.addWidget(done)
        show_popup(dialog, anchor, done)
        return
    layout.addWidget(view)
    entries = []

    def add(text: str, checked: bool) -> QListWidgetItem:
        item = QListWidgetItem(text, view)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    all_item = add(all_text, not selected) if all_text else None
    for key, text in options:
        entries.append((key, add(text, key in selected)))

    def update(item: QListWidgetItem) -> None:
        view.blockSignals(True)
        if all_item is not None and item is all_item:
            for _, entry in entries:
                entry.setCheckState(Qt.CheckState.Unchecked)
        active = tuple(key for key, entry in entries if entry.checkState() == Qt.CheckState.Checked)
        if all_item is not None:
            all_item.setCheckState(Qt.CheckState.Unchecked if active else Qt.CheckState.Checked)
        view.blockSignals(False)
        changed(active)

    view.itemChanged.connect(update)
    view.setCurrentRow(0)
    view.setFixedHeight(min(240, 10 + view.count() * max(22, view.sizeHintForRow(0))))
    show_popup(dialog, anchor, view)


def median_popup(anchor: Button, minutes: int | None, changed: Callable[[int | None], None]) -> None:
    dialog = popup(anchor, "Median Time filter")
    layout = QVBoxLayout(dialog)
    caption = label("Beat in at most minutes", "body")
    field = QSpinBox()
    field.setAccessibleName("Beat in at most minutes")
    field.setRange(1, 600)
    field.setValue(minutes if minutes is not None else 30)
    caption.setBuddy(field)
    layout.addWidget(caption)
    layout.addWidget(field)
    buttons = QHBoxLayout()
    layout.addLayout(buttons)

    def finish(value: int | None) -> None:
        changed(value)
        dialog.accept()

    apply = Button("Apply", compact=True)
    apply.clicked.connect(lambda: finish(field.value()))
    clear = Button("Clear", compact=True)
    clear.clicked.connect(lambda: finish(None))
    buttons.addWidget(apply)
    buttons.addWidget(clear)
    show_popup(dialog, anchor, field)
