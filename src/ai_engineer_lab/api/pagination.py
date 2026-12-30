"""Versioned continuation cursors for history lists."""

import base64
import json
from datetime import datetime

from fastapi import HTTPException


def encode_cursor(at: datetime, identifier: str, context: str) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([1, at.isoformat(), identifier, context]).encode()
    ).decode()


def decode_cursor(cursor: str | None, context: str) -> tuple[datetime | None, str | None]:
    if cursor is None:
        return None, None
    try:
        if len(cursor) > 4096:
            raise ValueError
        version, timestamp, identifier, scope = json.loads(
            base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        at = datetime.fromisoformat(timestamp)
        if (
            version != 1
            or scope != context
            or not isinstance(identifier, str)
            or not identifier
            or at.tzinfo is None
        ):
            raise ValueError
        return at, identifier
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid continuation cursor for this list.") from None
