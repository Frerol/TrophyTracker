"""Read-only comments of one game or achievement."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..errors import AuthenticationError, TrackerError
from ..jobs import Cancellation
from ..sync import Comment, Comments
from ..ui_home.widgets import image_slot
from ..ui_shell.components import Button, Message, Panel, divider
from ..ui_shell.ports import Display, Services, ShellPort
from ..ui_shell.times import exact_time, relative_time
from .page import plain, user_error_text


class CommentRow(QWidget):
    def __init__(self, comment: Comment, now: datetime) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(12)
        layout.addWidget(image_slot(36, comment.author[:1].upper()), alignment=Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(4)
        line = QHBoxLayout()
        line.setSpacing(8)
        author = plain(comment.author, "strong")
        author.setWordWrap(False)
        line.addWidget(author)
        date = "Date unavailable"
        if comment.submitted is not None:
            date = relative_time(comment.submitted, now)
        when = plain(date)
        if comment.submitted is not None:
            when.setToolTip(exact_time(comment.submitted))
        line.addWidget(when, 1)
        column.addLayout(line)
        text = plain(comment.text, "")
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(text)
        layout.addLayout(column, 1)
        self.setAccessibleName(f"{comment.author}, {date}: {comment.text}")


class CommentsPanel(Panel):
    """Load comments by itself when its page opens, and again on request."""

    loaded = Signal(int)

    def __init__(self, services: Services, shell: ShellPort, kind: Literal["game", "achievement"],
                 identifier: int, website: Button) -> None:
        super().__init__()
        self._services, self._shell = services, shell
        self._kind, self._identifier = kind, identifier
        self._request: Cancellation | None = None
        self._display = Display(None, -1)
        self.comments: Comments | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        self.heading = plain("Comments", "heading")
        header.addWidget(self.heading, 1)
        header.addWidget(website)
        layout.addLayout(header)
        self.note = plain("Loading comments…")
        layout.addWidget(self.note)
        self.problem = Message(inset=True)
        retry = Button("Try again", compact=True)
        retry.clicked.connect(lambda: self.load(self._display, force=True))
        self.problem.add_action(retry)
        self.problem.hide()
        layout.addWidget(self.problem)
        self._list = QVBoxLayout()
        self._list.setSpacing(0)
        layout.addLayout(self._list)
        layout.addStretch(1)

    def load(self, display: Display, *, force: bool = False) -> None:
        self._display = display
        if display.account is None:
            self.note.setText("Choose a saved account in Settings to load comments.")
            return
        if self._request is not None or (self.comments is not None and not force):
            return
        self.problem.hide()
        if self.comments is None:
            self.note.setText("Loading comments…")
            self.note.show()
        sync, account_id = self._services.sync, display.account.id
        kind, identifier = self._kind, self._identifier

        def done(comments: Comments) -> None:
            if self._request is request:
                self._request = None
                self._show(comments)

        def failed(error: TrackerError) -> None:
            if self._request is not request:
                return
            self._request = None
            if self.comments is None:
                self.note.hide()
            body = ("Check the account's API key in Settings." if isinstance(error, AuthenticationError)
                    else user_error_text(error))
            self.problem.set_message("Could not load comments", body)

        request = self._shell.submit(
            lambda token: sync.comments(account_id, kind, identifier, token, force=force),
            done, failed, display=display)
        self._request = request

    def stop(self) -> None:
        if self._request is not None:
            self._request.cancel()
            self._request = None

    def _show(self, comments: Comments) -> None:
        self.comments = comments
        while item := self._list.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        now = datetime.now(UTC)
        for comment in comments.items:
            self._list.addWidget(divider())
            self._list.addWidget(CommentRow(comment, now))
        self.heading.setText(f"Comments ({comments.total:,})" if comments.total else "Comments")
        if not comments.items:
            self.note.setText("No comments yet.")
        elif comments.total > len(comments.items):
            self.note.setText(f"Showing the {len(comments.items)} most recent. The website has all of them.")
        self.note.setVisible(comments.total > len(comments.items) or not comments.items)
        self.loaded.emit(comments.total)
