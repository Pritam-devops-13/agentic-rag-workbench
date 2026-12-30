from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from ai_engineer_lab.api.pagination import decode_cursor, encode_cursor


def test_cursor_preserves_ties_and_scope():
    at = datetime.now(UTC)
    token = encode_cursor(at, "conversation-2", "mine")
    assert decode_cursor(token, "mine") == (at, "conversation-2")
    with pytest.raises(HTTPException):
        decode_cursor(token, "shared")


@pytest.mark.parametrize("token", ["invalid", "e30=", "bnVsbA==", "", "x" * 4097])
def test_invalid_cursor_is_validation_error(token):
    with pytest.raises(HTTPException) as error:
        decode_cursor(token, "mine")
    assert error.value.status_code == 422


def test_conversation_page_uses_last_returned_row_as_cursor(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ai_engineer_lab.api import conversation_routes as routes

    at = datetime.now(UTC)
    rows = [SimpleNamespace(id=str(n), updated_at=at) for n in (3, 2, 1)]
    store = Mock()
    store.list_conversations.return_value = rows
    monkeypatch.setattr(routes, "_response", lambda row: {"id": row.id})
    user = SimpleNamespace(user_id="alice")
    first = routes.conversation_page(
        user, store, None, scope="mine", limit=2, query="", cursor=None
    )
    assert first["items"] == [{"id": "3"}, {"id": "2"}]
    assert first["has_more"] is True
    store.list_conversations.return_value = rows[2:]
    last = routes.conversation_page(
        user, store, None, scope="mine", limit=2, query="", cursor=first["next_cursor"]
    )
    assert store.list_conversations.call_args.kwargs["before_id"] == "2"
    assert store.list_conversations.call_args.kwargs["before"] == at
    assert last["next_cursor"] is None
    assert last["has_more"] is False
