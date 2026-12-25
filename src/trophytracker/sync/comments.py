"""Decode public comments; the application only reads them."""
from datetime import datetime

from ..errors import RequestError
from .models import Comment, Comments
from .normalize import api_time, integer, object_response, rows, string

COMMENT_LIMIT = 25
KINDS = {"game": 1, "achievement": 2}


def decode_comments(value: object, checked_at: datetime) -> Comments:
    response = object_response(value, "Comments")
    if "Results" not in response:
        raise RequestError("Comments returned an unexpected response.")
    items = tuple(Comment(string(row.get("User")) or "Unknown user", text, api_time(row.get("Submitted")))
                  for row in rows(response["Results"], "Comments")
                  if (text := string(row.get("CommentText"))))
    return Comments(items, max(integer(response.get("Total")) or 0, len(items)), checked_at)
