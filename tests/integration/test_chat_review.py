"""Workspace owners reading their members' chats with the workspace's agents, and the log of every time they did.

The real routes and PostgreSQL chat store, with the fake WorkOS of the workspace tests and a fake agent catalog. What these
pin down: an owner sees only chats that had a turn answered by one of their workspace's agents, and only those turns; the
list carries no text; opening a conversation is logged first (and refused when it cannot be logged); a member sees who
opened their chats; administrators read the whole log; a member or a stranger reads nothing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_workspace_routes import ALICE, BOB, CARA, DAN, EVE, h  # noqa: F401

from ai_engineer_lab.api.agent_routes import agent_admin_dependency
from ai_engineer_lab.api.main import app
from ai_engineer_lab.persistence.chat_review import ChatReview

pytestmark = pytest.mark.integration


class FakeAgents:
    def __init__(self, project_id: str) -> None:
        self.catalog = [
            SimpleNamespace(name="ledger", project_id=project_id),
            SimpleNamespace(name="general-helper", project_id=None),
        ]

    def list(self, tenant_id):
        return list(self.catalog)


@pytest.fixture
def w(h):  # noqa: F811
    """A workspace Finance owned by Dan with Bob and Cara as members, and its agent `ledger`."""
    pid = h.project("Finance", editor=(BOB, CARA))
    h.as_(ALICE).post(f"/projects/{pid}/members", json={"user_id": "dan", "role": "owner"})
    app.dependency_overrides[agent_admin_dependency] = lambda: FakeAgents(pid)
    h.pid = pid
    return h


def talk(harness, who, agent: str, *questions: str) -> str:
    """A saved conversation of ``who`` with ``agent``: one turn per question."""
    conversation = harness.chat.create_conversation(who.user_id, f"{who.user_id} and {agent}")
    for q in questions:
        harness.chat.append_turn(
            conversation.id,
            user_text=q,
            assistant_text=f"{agent} answers: {q}",
            assistant_metadata={"agent": agent},
            source="agent",
            user_id=who.user_id,
            user_email=f"{who.user_id}@x.io",
        )
    return conversation.id


def test_an_owner_lists_who_used_the_workspaces_agents_without_any_text(w) -> None:
    mine = talk(w, BOB, "ledger", "What closes on Friday?", "And the accruals?")
    talk(
        w, CARA, "general-helper", "Plan my weekend"
    )  # an organization-wide agent: not the workspace's
    talk(w, CARA, "some-other-agent", "Whatever")
    listed = w.as_(DAN).get(f"/projects/{w.pid}/agent-chats")
    assert listed.status_code == 200, listed.text
    [chat] = listed.json()
    assert (chat["conversation_id"], chat["member_id"], chat["member_email"]) == (
        mine,
        "bob",
        "bob@x.io",
    )
    assert (chat["agents"], chat["turns"], chat["member_name"]) == (["ledger"], 2, "Bob")
    assert "Friday" not in listed.text and "answers" not in listed.text  # no question, no answer
    assert w.as_(DAN).get(f"/projects/{w.pid}/agent-chats?member=cara").json() == []
    assert len(w.as_(DAN).get(f"/projects/{w.pid}/agent-chats?member=bob").json()) == 1


def test_a_member_or_a_stranger_reads_nothing_of_other_peoples_chats(w) -> None:
    conversation = talk(w, BOB, "ledger", "A question")
    for path in (
        f"/projects/{w.pid}/agent-chats",
        f"/projects/{w.pid}/agent-chats/{conversation}",
        f"/projects/{w.pid}/agent-chat-reviews",
    ):
        assert w.as_(CARA).get(path).status_code == 403, (
            path
        )  # a member of the workspace, not an owner
        assert w.as_(EVE).get(path).status_code == 404, (
            path
        )  # no role: the workspace is not theirs to know


def test_opening_a_chat_shows_only_the_workspace_agents_turns_and_is_logged(w) -> None:
    conversation = talk(w, BOB, "ledger", "What closes on Friday?")
    # The same conversation continues with another agent: those turns are not the owner's to read.
    w.chat.append_turn(
        conversation,
        user_text="Unrelated: plan my weekend",
        assistant_text="Sure",
        assistant_metadata={"agent": "general-helper"},
        source="agent",
        user_id="bob",
        user_email="bob@x.io",
    )
    opened = w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{conversation}")
    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert [(t["agent"], t["question"]) for t in body["turns"]] == [
        ("ledger", "What closes on Friday?")
    ]
    assert "weekend" not in opened.text
    assert (body["member_id"], body["member_email"]) == ("bob", "bob@x.io")
    assert "work" in body["notice"].lower()

    # The owner's own accountability: the log says who opened what, when.
    [entry] = w.as_(DAN).get(f"/projects/{w.pid}/agent-chat-reviews").json()
    assert (entry["reviewer_id"], entry["member_id"], entry["conversation_id"]) == (
        "dan",
        "bob",
        conversation,
    )
    assert (entry["project_id"], entry["turns_shown"], entry["reviewer_name"]) == (w.pid, 1, "Dan")
    assert entry["viewed_at"]
    # Listing does not log (it shows no text); every opening does.
    w.as_(DAN).get(f"/projects/{w.pid}/agent-chats")
    w.as_(DAN).get(f"/projects/{w.pid}/agent-chat-reviews")
    assert len(w.as_(DAN).get(f"/projects/{w.pid}/agent-chat-reviews").json()) == 1
    w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{conversation}")
    assert len(w.as_(DAN).get(f"/projects/{w.pid}/agent-chat-reviews").json()) == 2


def test_a_member_sees_who_opened_their_chats_and_nobody_elses(w) -> None:
    conversation = talk(w, BOB, "ledger", "A question")
    w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{conversation}")
    [mine] = w.as_(BOB).get("/chat-reviews/mine").json()
    assert (mine["reviewer_id"], mine["reviewer_name"], mine["conversation_id"]) == (
        "dan",
        "Dan",
        conversation,
    )
    assert w.as_(CARA).get("/chat-reviews/mine").json() == []


def test_a_conversation_without_a_workspace_agent_turn_is_not_found_and_not_logged(w) -> None:
    other = talk(w, CARA, "general-helper", "Plan my weekend")
    assert w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{other}").status_code == 404
    assert w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/nope").status_code == 404
    assert w.as_(DAN).get(f"/projects/{w.pid}/agent-chat-reviews").json() == []


def test_another_workspaces_owner_sees_nothing_of_this_ones_agents(w) -> None:
    conversation = talk(w, BOB, "ledger", "A question")
    other = w.project("Legal", editor=(EVE,))
    w.as_(ALICE).post(f"/projects/{other}/members", json={"user_id": "cara", "role": "owner"})
    # Cara owns Legal (which has no agents), so her workspace shows nothing and cannot open Bob's chat.
    assert w.as_(CARA).get(f"/projects/{other}/agent-chats").json() == []
    assert w.as_(CARA).get(f"/projects/{other}/agent-chats/{conversation}").status_code == 404
    assert w.as_(CARA).get(f"/projects/{w.pid}/agent-chats").status_code == 403


def test_nothing_is_shown_when_the_view_cannot_be_logged(w, monkeypatch) -> None:
    conversation = talk(w, BOB, "ledger", "A question")

    def broken(self, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(ChatReview, "record", broken)
    refused = w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{conversation}")
    assert refused.status_code == 503
    assert "question" not in refused.text.lower().replace("a question", "")


def test_administrators_read_everything_and_the_whole_log(w) -> None:
    conversation = talk(w, BOB, "ledger", "A question")
    # An administrator passes the same check as an owner.
    assert w.as_(ALICE).get(f"/projects/{w.pid}/agent-chats/{conversation}").status_code == 200
    w.as_(DAN).get(f"/projects/{w.pid}/agent-chats/{conversation}")
    log = w.as_(ALICE).get("/org/chat-reviews").json()
    assert {e["reviewer_id"] for e in log} == {"alice", "dan"}
    assert len(w.as_(ALICE).get("/org/chat-reviews?member=bob").json()) == 2
    assert w.as_(ALICE).get("/org/chat-reviews?member=cara").json() == []
    assert w.as_(DAN).get("/org/chat-reviews").status_code == 403
    assert w.as_(BOB).get("/org/chat-reviews").status_code == 403


def test_every_member_can_read_the_notice(w) -> None:
    for who in (BOB, DAN, ALICE):
        got = w.as_(who).get("/chat-review/notice")
        assert got.status_code == 200 and got.json()["enabled"] is True
        assert "work" in got.json()["text"].lower()


# ── an administrator monitors everything ─────────────────────────────────────


def test_an_administrator_lists_every_personal_conversation_and_reads_any_of_them(w) -> None:
    bobs = talk(w, BOB, "ledger", "What closes on Friday?")
    caras = talk(w, CARA, "general-helper", "Plan my weekend")
    listed = w.as_(ALICE).get("/org/chats")
    assert listed.status_code == 200, listed.text
    assert {c["conversation_id"]: (c["member_id"], c["messages"]) for c in listed.json()} == {
        bobs: ("bob", 2),
        caras: ("cara", 2),
    }
    assert {c["title"] for c in listed.json()} == {"bob and ledger", "cara and general-helper"}
    assert [c["conversation_id"] for c in w.as_(ALICE).get("/org/chats?member=cara").json()] == [
        caras
    ]

    opened = w.as_(ALICE).get(f"/org/chats/{caras}")
    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert [(m["role"], m["content"]) for m in body["messages"]] == [
        ("user", "Plan my weekend"),
        ("assistant", "general-helper answers: Plan my weekend"),
    ]
    assert (body["member_id"], body["member_email"], body["title"]) == (
        "cara",
        "cara@x.io",
        "cara and general-helper",
    )
    assert w.as_(ALICE).get("/org/chats/nope").status_code == 404


def test_an_administrators_reading_is_logged_and_the_member_can_see_it(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")
    w.as_(ALICE).get(f"/org/chats/{caras}")
    [mine] = w.as_(CARA).get("/chat-reviews/mine").json()
    assert (mine["reviewer_id"], mine["project_id"], mine["conversation_id"]) == (
        "alice",
        None,
        caras,
    )
    assert mine["turns_shown"] == 1
    # Listing shows titles, not the conversation, and is not an opening.
    w.as_(ALICE).get("/org/chats")
    assert len(w.as_(CARA).get("/chat-reviews/mine").json()) == 1
    assert len(w.as_(ALICE).get("/org/chat-reviews").json()) == 1


def test_only_an_administrator_monitors_all_chats(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")
    for who in (DAN, BOB, CARA, EVE):  # an owner and members: no
        assert w.as_(who).get("/org/chats").status_code == 403, who.user_id
        assert w.as_(who).get(f"/org/chats/{caras}").status_code == 403, who.user_id


def test_a_channel_is_not_a_personal_conversation_to_monitor(w) -> None:
    channel = w.chat.create_conversation("bob", "Budget", project_id=w.pid)
    w.chat.append_turn(
        channel.id,
        user_text="q",
        assistant_text="a",
        assistant_metadata={"agent": "ledger"},
        source="chat",
        user_id="bob",
        user_email="bob@x.io",
    )
    assert w.as_(ALICE).get("/org/chats").json() == []
    assert w.as_(ALICE).get(f"/org/chats/{channel.id}").status_code == 404


def test_nothing_is_shown_to_an_administrator_when_the_view_cannot_be_logged(
    w, monkeypatch
) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")

    def broken(self, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(ChatReview, "record", broken)
    refused = w.as_(ALICE).get(f"/org/chats/{caras}")
    assert refused.status_code == 503 and "weekend" not in refused.text


def test_an_administrator_deletes_a_chat_and_the_deletion_is_logged_for_the_owner(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend", "And Sunday?")

    deleted = w.as_(ALICE).delete(f"/org/chats/{caras}")

    assert deleted.status_code == 204, deleted.text
    assert w.as_(CARA).get(f"/conversations/{caras}").status_code == 404
    assert w.as_(ALICE).get(f"/org/chats/{caras}").status_code == 404
    [entry] = w.as_(CARA).get("/chat-reviews/mine").json()
    assert (entry["action"], entry["reviewer_id"], entry["conversation_id"]) == ("deleted", "alice", caras)
    assert (entry["project_id"], entry["turns_shown"]) == (None, 2)
    assert [e["action"] for e in w.as_(ALICE).get("/org/chat-reviews").json()] == ["deleted"]


def test_opening_a_chat_is_still_logged_as_opened(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")
    w.as_(ALICE).get(f"/org/chats/{caras}")

    assert [e["action"] for e in w.as_(CARA).get("/chat-reviews/mine").json()] == ["opened"]


def test_only_an_administrator_deletes_through_the_monitoring_route(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")
    for who in (DAN, BOB, CARA, EVE):
        assert w.as_(who).delete(f"/org/chats/{caras}").status_code == 403, who.user_id

    assert w.as_(CARA).get(f"/conversations/{caras}").status_code == 200


def test_a_channel_or_a_missing_chat_cannot_be_deleted_here(w) -> None:
    channel = w.chat.create_conversation("bob", "Budget", project_id=w.pid)

    assert w.as_(ALICE).delete(f"/org/chats/{channel.id}").status_code == 404
    assert w.as_(ALICE).delete("/org/chats/nope").status_code == 404


def test_nothing_is_deleted_when_the_deletion_cannot_be_logged(w, monkeypatch) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")

    def broken(self, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(ChatReview, "record", broken)

    assert w.as_(ALICE).delete(f"/org/chats/{caras}").status_code == 503
    monkeypatch.undo()
    assert w.as_(CARA).get(f"/conversations/{caras}").status_code == 200


def test_an_administrator_deleting_through_the_conversation_route_is_logged_too(w) -> None:
    caras = talk(w, CARA, "general-helper", "Plan my weekend")

    assert w.as_(ALICE).delete(f"/conversations/{caras}").status_code == 204

    [entry] = w.as_(CARA).get("/chat-reviews/mine").json()
    assert (entry["action"], entry["reviewer_id"]) == ("deleted", "alice")


def test_deleting_your_own_chat_leaves_no_review_entry(w) -> None:
    mine = talk(w, CARA, "general-helper", "Plan my weekend")

    assert w.as_(CARA).delete(f"/conversations/{mine}").status_code == 204

    assert w.as_(CARA).get("/chat-reviews/mine").json() == []


def test_a_saved_answer_shows_its_model_tokens_latency_and_cached_flag_to_its_owner(w) -> None:
    conversation = w.chat.create_conversation("cara", "stats")
    w.chat.append_turn(
        conversation.id,
        user_text="q",
        assistant_text="a",
        assistant_metadata={
            "model": "chat-fast",
            "total_tokens": 42,
            "latency_s": 1.25,
            "cached": False,
        },
        source="agent",
        user_id="cara",
        user_email="cara@x.io",
    )

    messages = w.as_(CARA).get(f"/conversations/{conversation.id}").json()["messages"]

    meta = messages[1]["metadata"]
    assert (meta["model"], meta["total_tokens"], meta["latency_s"], meta["cached"]) == (
        "chat-fast",
        42,
        1.25,
        False,
    )
    assert w.as_(DAN).get(f"/conversations/{conversation.id}").status_code == 404  # still owner-only
