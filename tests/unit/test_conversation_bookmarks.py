"""Bookmarks on a conversation's questions: one person's markers, kept with the conversation (/conversations/{id}/bookmarks)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import chat_store_dependency, tenant_id_dependency
from ai_engineer_lab.api.main import app
from chat_fakes import FakeStore
from fastapi.testclient import TestClient

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.persistence.chat_store import MAX_BOOKMARKS

pytestmark = pytest.mark.unit

ORG = "org_01ABC"
ALICE = AuthenticatedUser("alice", ORG, "member")
BOB = AuthenticatedUser("bob", ORG, "member")
ADMIN = AuthenticatedUser("root", ORG, "admin")
OUTSIDER = AuthenticatedUser("eve", "org_01OTHER", "admin")


class Caller:
    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self.as_user(ALICE)
        self.http = TestClient(app)

    def as_user(self, user: AuthenticatedUser) -> Caller:
        app.dependency_overrides[current_user] = lambda: user
        app.dependency_overrides[tenant_id_dependency] = lambda: user.tenant_id
        return self


@pytest.fixture
def api(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    store = FakeStore()
    app.dependency_overrides[chat_store_dependency] = lambda: store
    yield Caller(store)
    app.dependency_overrides.clear()


def make(api: Caller, turns: int = 3, owner: str = "alice") -> str:
    """A conversation whose questions are at seq 1, 3, 5, ... and whose answers are at 2, 4, 6, ..."""
    conversation = api.store.create_conversation(owner, "a chat")
    for n in range(turns):
        api.store.append_turn(conversation.id, user_text=f"question {n}", assistant_text=f"answer {n}")
    return conversation.id


def url(conversation_id: str, seq: int | None = None) -> str:
    return f"/conversations/{conversation_id}/bookmarks" + ("" if seq is None else f"/{seq}")


def test_a_conversation_starts_with_no_bookmarks(api) -> None:
    response = api.http.get(url(make(api)))

    assert response.status_code == 200 and response.json() == []


def test_a_question_can_be_bookmarked_and_is_then_listed_with_its_place_and_start(api) -> None:
    conversation = make(api)

    added = api.http.put(url(conversation, 3))

    assert added.status_code == 200
    assert added.json()["seq"] == 3 and added.json()["excerpt"] == "question 1"
    assert api.http.get(url(conversation)).json() == [added.json()]


def test_bookmarking_the_same_question_again_changes_nothing(api) -> None:
    conversation = make(api)
    first = api.http.put(url(conversation, 1)).json()

    again = api.http.put(url(conversation, 1))

    assert again.status_code == 200 and again.json() == first
    assert len(api.http.get(url(conversation)).json()) == 1


def test_bookmarks_come_back_in_the_order_the_questions_were_asked(api) -> None:
    conversation = make(api)
    for seq in (5, 1, 3):
        api.http.put(url(conversation, seq))

    assert [b["seq"] for b in api.http.get(url(conversation)).json()] == [1, 3, 5]


def test_an_answer_cannot_be_bookmarked_and_neither_can_a_message_that_is_not_there(api) -> None:
    conversation = make(api)

    assert api.http.put(url(conversation, 2)).status_code == 404  # an answer
    assert api.http.put(url(conversation, 99)).status_code == 404  # no such message
    assert api.http.get(url(conversation)).json() == []


def test_a_bookmark_can_be_taken_off_and_taking_it_off_twice_is_not_an_error(api) -> None:
    conversation = make(api)
    api.http.put(url(conversation, 1))

    assert api.http.delete(url(conversation, 1)).status_code == 204
    assert api.http.get(url(conversation)).json() == []
    assert api.http.delete(url(conversation, 1)).status_code == 204


def test_a_long_question_is_cut_to_an_excerpt_on_one_line(api) -> None:
    conversation = api.store.create_conversation("alice", "long")
    api.store.append_turn(
        conversation.id, user_text="word   \n" * 200, assistant_text="ok"
    )

    excerpt = api.http.put(url(conversation.id, 1)).json()["excerpt"]

    assert "\n" not in excerpt and "  " not in excerpt
    assert len(excerpt) <= 240 and excerpt.endswith("…")


def test_a_conversation_holds_a_limited_number_of_bookmarks_per_person(api) -> None:
    conversation = make(api, turns=MAX_BOOKMARKS + 1)
    for n in range(MAX_BOOKMARKS):
        assert api.http.put(url(conversation, 2 * n + 1)).status_code == 200

    over = api.http.put(url(conversation, 2 * MAX_BOOKMARKS + 1))

    assert over.status_code == 409 and str(MAX_BOOKMARKS) in over.json()["detail"]
    assert api.http.put(url(conversation, 1)).status_code == 200  # one already held is still fine
    api.http.delete(url(conversation, 1))
    assert api.http.put(url(conversation, 2 * MAX_BOOKMARKS + 1)).status_code == 200  # room again


def test_a_sequence_number_below_one_is_refused(api) -> None:
    assert api.http.put(url(make(api), 0)).status_code == 422


# ── whose they are ───────────────────────────────────────────────────────────


def test_nobody_else_can_read_or_add_bookmarks_on_a_private_conversation(api) -> None:
    conversation = make(api)
    api.http.put(url(conversation, 1))

    for stranger in (BOB, ADMIN, OUTSIDER):  # administrators cannot read a private conversation either
        caller = api.as_user(stranger)
        assert caller.http.get(url(conversation)).status_code == 404
        assert caller.http.put(url(conversation, 3)).status_code == 404
        assert caller.http.delete(url(conversation, 1)).status_code == 404

    assert [b["seq"] for b in api.as_user(ALICE).http.get(url(conversation)).json()] == [1]


def test_bookmarks_are_kept_per_person_in_the_store(api) -> None:
    conversation = make(api)
    api.store.add_bookmark(conversation, 1, "alice")
    api.store.add_bookmark(conversation, 3, "bob")  # a colleague a conversation was shared with

    assert [b.seq for b in api.store.bookmarks(conversation, "alice")] == [1]
    assert [b.seq for b in api.store.bookmarks(conversation, "bob")] == [3]
    assert api.store.remove_bookmark(conversation, 1, "bob") is False  # not theirs to remove


def test_deleting_a_conversation_deletes_its_bookmarks(api) -> None:
    conversation = make(api)
    api.http.put(url(conversation, 1))

    assert api.http.delete(f"/conversations/{conversation}").status_code == 204

    assert api.store.marked == {}
