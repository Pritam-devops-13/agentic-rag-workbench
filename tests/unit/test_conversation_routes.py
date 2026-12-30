"""/conversations over HTTP: who may see, rename and delete what (the authorization seam decides, not the store)."""

from __future__ import annotations

import pytest
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import chat_store_dependency, tenant_id_dependency
from ai_engineer_lab.api.main import app
from chat_fakes import FakeStore
from fastapi.testclient import TestClient

from ai_engineer_lab.authz import AuthenticatedUser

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
    from types import SimpleNamespace

    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    store = FakeStore()
    app.dependency_overrides[chat_store_dependency] = lambda: store
    yield Caller(store)
    app.dependency_overrides.clear()


def make(api: Caller, owner: str = "alice", turns: int = 1, title: str = "") -> str:
    conversation = api.store.create_conversation(owner, title)
    for n in range(turns):
        api.store.append_turn(conversation.id, user_text=f"q{n}", assistant_text=f"a{n}")
    return conversation.id


def test_the_list_holds_only_the_callers_conversations_newest_first(api) -> None:
    mine = [make(api, "alice", title=f"chat {i}") for i in range(3)]
    make(api, "bob", title="bob's")
    api.store.append_turn(mine[0], user_text="again", assistant_text="yes")  # moves it to the top

    body = api.http.get("/conversations").json()

    assert [c["id"] for c in body] == [mine[0], mine[2], mine[1]]
    assert all("owner" not in c for c in body)
    assert api.as_user(BOB).http.get("/conversations").json()[0]["title"] == "bob's"
    assert len(api.as_user(ADMIN).http.get("/conversations").json()) == 0, (
        "an administrator lists their own too"
    )


def make_documents(api: Caller, owner: str = "alice", title: str = "") -> str:
    conversation = api.store.create_conversation(owner, title)
    api.store.append_turn(
        conversation.id, user_text="What is the return window?", assistant_text="30 days [1].",
        source="documents",
    )
    return conversation.id


def test_conversations_about_documents_are_listed_apart_from_chats_and_agent_runs(api) -> None:
    chat = make(api, title="a chat")
    agent = api.store.create_conversation("alice", "an agent run").id
    api.store.append_turn(agent, user_text="q", assistant_text="a", source="agent")
    documents = make_documents(api, title="about the handbook")

    default = api.http.get("/conversations").json()
    only_documents = api.http.get("/conversations", params={"kind": "documents"}).json()

    assert {c["id"] for c in default} == {chat, agent}
    assert [c["id"] for c in only_documents] == [documents]
    assert only_documents[0]["origin"] == "documents"


def test_the_paged_list_keeps_the_two_kinds_apart_too(api) -> None:
    chat = make(api, title="a chat")
    documents = make_documents(api, title="about the handbook")

    chats = api.http.get("/conversations/page").json()
    about_documents = api.http.get("/conversations/page", params={"kind": "documents"}).json()

    assert [c["id"] for c in chats["items"]] == [chat]
    assert [c["id"] for c in about_documents["items"]] == [documents]
    assert about_documents["has_more"] is False


def test_the_documents_list_searches_titles_and_pages(api) -> None:
    ids = [make_documents(api, title=f"handbook question {n}") for n in range(3)]
    make_documents(api, title="contract terms")

    first = api.http.get(
        "/conversations/page", params={"kind": "documents", "query": "handbook", "limit": 2}
    ).json()
    rest = api.http.get(
        "/conversations/page",
        params={"kind": "documents", "query": "handbook", "limit": 2, "cursor": first["next_cursor"]},
    ).json()

    assert first["has_more"] is True and len(first["items"]) == 2
    assert [c["id"] for c in first["items"] + rest["items"]] == ids[::-1]
    assert rest["has_more"] is False


def test_a_cursor_from_one_kind_is_not_accepted_for_the_other(api) -> None:
    for n in range(3):
        make(api, title=f"chat {n}")
    cursor = api.http.get("/conversations/page", params={"limit": 2}).json()["next_cursor"]

    wrong = api.http.get("/conversations/page", params={"kind": "documents", "cursor": cursor})

    assert wrong.status_code == 422


def test_nothing_about_documents_is_ever_shared_with_anyone(api) -> None:
    make_documents(api)

    page = api.http.get("/conversations/page", params={"scope": "shared", "kind": "documents"})
    listed = api.http.get("/conversations", params={"scope": "shared", "kind": "documents"})

    assert page.json() == {"items": [], "has_more": False, "next_cursor": None}
    assert listed.json() == []


def test_a_conversation_about_documents_is_read_deleted_and_private_like_any_other(api) -> None:
    cid = make_documents(api, title="about the handbook")

    body = api.http.get(f"/conversations/{cid}").json()

    assert body["conversation"]["origin"] == "documents" and body["can"]["write"] is True
    assert body["can"]["share"] is False
    assert [m["source"] for m in body["messages"]] == ["documents", "documents"]
    assert api.as_user(BOB).http.get(f"/conversations/{cid}").status_code == 404
    assert api.as_user(ALICE).http.delete(f"/conversations/{cid}").status_code == 204


def test_reading_returns_the_messages_oldest_first_and_says_when_earlier_ones_exist(api) -> None:
    conversation_id = make(api, turns=3)

    body = api.http.get(f"/conversations/{conversation_id}", params={"limit": 2}).json()

    assert [m["seq"] for m in body["messages"]] == [5, 6] and body["has_earlier"] is True
    older = api.http.get(
        f"/conversations/{conversation_id}", params={"limit": 10, "before_seq": 5}
    ).json()
    assert [m["seq"] for m in older["messages"]] == [1, 2, 3, 4] and older["has_earlier"] is False
    assert body["conversation"]["message_count"] == 6


def test_reading_shows_each_answers_model_tokens_latency_and_whether_it_was_cached(api) -> None:
    conversation = api.store.create_conversation("alice", "")
    api.store.append_turn(
        conversation.id,
        user_text="q",
        assistant_text="a",
        assistant_metadata={"model": "chat-fast", "total_tokens": 42, "latency_s": 1.25, "cached": False},
    )

    answer = api.http.get(f"/conversations/{conversation.id}").json()["messages"][1]

    assert {k: answer["metadata"][k] for k in ("model", "total_tokens", "latency_s", "cached")} == {
        "model": "chat-fast",
        "total_tokens": 42,
        "latency_s": 1.25,
        "cached": False,
    }


def test_a_conversation_is_private_even_from_an_administrator_and_looks_like_it_does_not_exist(
    api,
) -> None:
    """The seam answers 404, not 403, when the caller is not the owner: whether a conversation exists is itself
    something that belongs to its owner."""
    conversation_id = make(api, "alice")
    missing = "f" * 32

    for who in (BOB, ADMIN):
        caller = api.as_user(who)
        existing = caller.http.get(f"/conversations/{conversation_id}")
        assert existing.status_code == 404, who.role
        assert existing.json() == caller.http.get(f"/conversations/{missing}").json(), (
            "the same answer as for an id that never existed"
        )
        patched = caller.http.patch(f"/conversations/{conversation_id}", json={"title": "x"})
        assert patched.status_code == 404
    assert api.store.conversations[conversation_id].title == "q0"


def test_an_administrator_may_delete_a_conversation_but_a_member_may_not_delete_anothers(
    api, monkeypatch
) -> None:
    from types import SimpleNamespace

    from ai_engineer_lab.api import conversation_routes

    logged: list[dict] = []
    fake_review = SimpleNamespace(record=lambda **kwargs: logged.append(kwargs))
    monkeypatch.setattr(
        conversation_routes.ChatReview, "ready", classmethod(lambda cls, *a, **k: fake_review)
    )
    api.store.connection = None
    api.store.tenant_id = ORG
    conversation_id = make(api, "alice")

    assert api.as_user(BOB).http.delete(f"/conversations/{conversation_id}").status_code == 404
    assert conversation_id in api.store.conversations
    assert api.as_user(ADMIN).http.delete(f"/conversations/{conversation_id}").status_code == 204
    assert (
        conversation_id not in api.store.conversations and conversation_id not in api.store.messages
    )
    # The administrator's deletion of someone else's chat left a log entry first; the member's refused attempt did not.
    assert [(e["action"], e["reviewer_id"], e["member_id"]) for e in logged] == [
        ("deleted", "root", "alice")
    ]


def test_the_owner_can_rename_and_delete(api) -> None:
    conversation_id = make(api)

    renamed = api.http.patch(
        f"/conversations/{conversation_id}", json={"title": "  Refund\nrules "}
    )
    assert renamed.status_code == 200 and renamed.json()["title"] == "Refund rules"
    assert api.http.delete(f"/conversations/{conversation_id}").status_code == 204
    assert api.http.get(f"/conversations/{conversation_id}").status_code == 404


def test_another_organizations_conversation_does_not_exist(api) -> None:
    conversation_id = make(api, "alice")
    other_org = FakeStore(
        "org_01OTHER"
    )  # tenant-bound: it holds none of this organization's conversations
    app.dependency_overrides[chat_store_dependency] = lambda: other_org

    caller = api.as_user(OUTSIDER)
    assert caller.http.get(f"/conversations/{conversation_id}").status_code == 404
    assert caller.http.delete(f"/conversations/{conversation_id}").status_code == 404
    assert caller.http.get("/conversations").json() == []


@pytest.mark.parametrize("bad", ["not-an-id", "A" * 32, "../../etc/passwd", "0" * 31])
def test_a_malformed_id_is_simply_not_found(api, bad) -> None:
    assert api.http.get(f"/conversations/{bad}").status_code in (404, 422)
    assert api.http.delete(f"/conversations/{bad}").status_code in (404, 422)


def test_create_is_empty_and_owned_by_the_caller(api) -> None:
    created = api.http.post("/conversations", json={"title": "Fees"})

    assert created.status_code == 201
    assert api.store.conversations[created.json()["id"]].owner_id == "alice"
    assert created.json()["message_count"] == 0 and created.json()["title"] == "Fees"


def test_erasing_mine_deletes_only_the_callers_own(api) -> None:
    mine = [make(api, "alice") for _ in range(3)]
    theirs = make(api, "bob")

    body = api.http.delete("/conversations").json()

    assert body == {"deleted": 3}
    assert not any(c in api.store.conversations for c in mine) and theirs in api.store.conversations


def test_a_title_must_not_be_empty(api) -> None:
    conversation_id = make(api)
    assert (
        api.http.patch(f"/conversations/{conversation_id}", json={"title": ""}).status_code == 422
    )
