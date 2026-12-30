"""Channels over HTTP: the real routes and the real PostgreSQL store, with the fake WorkOS that models inheritance.

What these pin down: everyone with a role on a workspace is in its channels and nobody else is (an administrator
without a role on the workspace included: ``project:read`` is not ``channel:read``); that a channel answers from its
workspace's own collections only; that the transcript shows who asked; that personal-conversation routes cannot reach a
channel; and the store rules (erasure, retention) that keep a workspace's channels from being swept away with a person.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_collections import upload
from test_workspace_routes import ALICE, BOB, CARA, DAN, EVE, ORG, h  # noqa: F401  (h is a fixture)

from ai_engineer_lab.api import channel_routes
from ai_engineer_lab.api.collection_access import workspace_store
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency,
    llm_client_dependency,
    settings_dependency,
)
from ai_engineer_lab.api.document_routes import RagCitation, RagQueryResponse
from ai_engineer_lab.api.main import app
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.resource_access import ORG_ROLE_PERMISSIONS

pytestmark = pytest.mark.integration


def named(user: AuthenticatedUser) -> AuthenticatedUser:
    """The same person with an address, so a transcript can say who asked."""
    return AuthenticatedUser(
        user.user_id,
        user.tenant_id,
        user.role,
        email=f"{user.user_id}@x.io",
        membership_id=user.membership_id,
    )


ALICE, BOB, CARA, DAN, EVE = (named(u) for u in (ALICE, BOB, CARA, DAN, EVE))
# An administrator with no role on any workspace: holds project:read and project:manage organization-wide, nothing more.
ROOT = named(AuthenticatedUser("root", ORG, "admin", membership_id="om_root"))
ADMIN_PERMISSIONS = set(ORG_ROLE_PERMISSIONS["admin"])


def settings(max_messages: int = 400) -> SimpleNamespace:
    return SimpleNamespace(
        conversation_max_shares=20,
        chat_history_max_messages=max_messages,
        chat_history_redact_stored=False,
        chat_history_retention_days=90,
    )


@pytest.fixture
def c(h, monkeypatch):  # noqa: F811
    """The workspace harness plus a stand-in for the answering pipeline that reports what it was allowed to search."""
    h.w.org_permissions["om_root"] = set(ADMIN_PERMISSIONS)
    app.dependency_overrides[settings_dependency] = lambda: settings()
    app.dependency_overrides[llm_client_dependency] = lambda: None
    app.dependency_overrides[budget_tracker_dependency] = lambda: None

    def fake(asked, request, tenant, docs, config, llm, tracker, user, scope):
        view = scope(docs)
        seen = sorted({d.filename for d in view.list_documents()})
        return RagQueryResponse(
            answer=f"{user.user_id} asked {asked.question!r}; sources {seen}",
            model="test-model",
            citations=[
                RagCitation(chunk_id=name, filename=name, location="page=1", excerpt="x", score=1.0)
                for name in seen
            ],
            mlflow_workspace="w",
            run_id="run",
            trace_id="trace",
            corpus_seq=1,
            collections_searched=len(view.list_collections()),
        )

    monkeypatch.setattr(channel_routes, "answer_question", fake)
    return h


def team(c) -> tuple[str, str]:
    """Finance (bob edits, eve views, alice owns) and a channel in it; HR (cara edits) is another workspace."""
    fin = c.project("Finance", editor=(BOB,))
    assert (
        c.as_(ALICE)
        .post(f"/projects/{fin}/members", json={"user_id": "eve", "role": "member"})
        .status_code
        == 200
    )
    c.project("HR", editor=(CARA,))
    made = c.as_(BOB).post(f"/projects/{fin}/channels", json={"title": "Budget questions"})
    assert made.status_code == 201, made.text
    return fin, made.json()["id"]


# ── who is in a channel ──────────────────────────────────────────────────────


def test_a_member_starts_a_channel_and_so_does_an_administrator_but_an_outsider_cannot(
    c,
) -> None:
    fin = c.project("Finance", editor=(BOB,))
    c.as_(ALICE).post(f"/projects/{fin}/members", json={"user_id": "eve", "role": "member"})
    body = {"title": "Budget questions"}

    made = c.as_(BOB).post(f"/projects/{fin}/channels", json=body)
    assert made.status_code == 201
    channel = made.json()
    assert channel["project_id"] == fin and channel["can"]["ask"] is True
    # It is a WorkOS resource under its workspace, so the workspace's roles reach it.
    assert c.w.parent[("channel", channel["id"])] == ("project", fin)

    # Every member of the workspace may start one.
    assert c.as_(EVE).post(f"/projects/{fin}/channels", json={"title": "Eve's"}).status_code == 201
    assert (
        c.as_(DAN).post(f"/projects/{fin}/channels", json=body).status_code == 404
    )  # cannot even see it
    # An administrator sees and edits everything, with no role on the workspace.
    assert (
        c.as_(ROOT).post(f"/projects/{fin}/channels", json={"title": "Root's"}).status_code == 201
    )
    assert c.as_(BOB).post("/projects/nope/channels", json=body).status_code == 404


def test_the_workspaces_people_are_in_its_channels_and_nobody_else_is(c) -> None:
    fin, channel = team(c)

    for member in (ALICE, BOB, EVE):
        listed = c.as_(member).get(f"/projects/{fin}/channels").json()
        assert [x["id"] for x in listed] == [channel], member.user_id
        assert c.as_(member).get(f"/channels/{channel}").status_code == 200

    # Another workspace's member and someone with no role are not in the channel, and cannot tell it exists.
    for outsider in (CARA, DAN):
        assert c.as_(outsider).get(f"/projects/{fin}/channels").json() == [], outsider.user_id
        assert c.as_(outsider).get(f"/channels/{channel}").status_code == 404, outsider.user_id
        assert (
            c.as_(outsider).post(f"/channels/{channel}/ask", json={"question": "x"}).status_code
            == 404
        )


def test_removing_a_person_from_the_workspace_takes_them_out_of_its_channels_at_once(c) -> None:
    fin, channel = team(c)
    assert c.as_(EVE).get(f"/channels/{channel}").status_code == 200
    assert c.as_(ALICE).delete(f"/projects/{fin}/members/eve").status_code == 204
    assert c.as_(EVE).get(f"/channels/{channel}").status_code == 404
    assert c.as_(EVE).get(f"/projects/{fin}/channels").json() == []


# ── asking ───────────────────────────────────────────────────────────────────


def test_every_member_asks_and_the_transcript_says_who_asked_and_what_it_stood_on(c) -> None:
    fin, channel = team(c)
    c.collection("Payroll", project=fin)
    upload(c.store, "payroll.pdf", "salary bands", collection=_collection(c, "Payroll"))

    first = c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "What is the band?"})
    assert first.status_code == 200, first.text
    assert first.json()["history_saved"] is True
    # Every member asks: asking is for everyone in the workspace.
    second = c.as_(EVE).post(f"/channels/{channel}/ask", json={"question": "And for juniors?"})
    assert second.status_code == 200

    transcript = c.as_(ALICE).get(f"/channels/{channel}").json()
    assert [(m["seq"], m["role"], m["author_email"]) for m in transcript["messages"]] == [
        (1, "user", "bob@x.io"),
        (2, "assistant", None),
        (3, "user", "eve@x.io"),
        (4, "assistant", None),
    ]
    answer = transcript["messages"][1]
    assert answer["model"] == "test-model"
    assert [x["filename"] for x in answer["citations"]] == ["payroll.pdf"]
    assert transcript["channel"]["message_count"] == 4
    assert transcript["channel"]["can"] == {"ask": True, "manage": True}  # alice owns the workspace

    # A screen that is already open asks only for what is new.
    newer = c.as_(EVE).get(f"/channels/{channel}", params={"after_seq": 2}).json()
    assert [m["seq"] for m in newer["messages"]] == [3, 4]
    assert newer["channel"]["can"] == {"ask": True, "manage": False}


def _collection(c, name: str) -> str:
    return next(k.collection_id for k in c.store.list_collections() if k.name == name)


def test_a_channel_answers_from_its_workspaces_own_collections_and_nothing_else(c) -> None:
    fin, channel = team(c)
    hr = next(p.project_id for p in c.store.list_projects() if p.name == "HR")
    payroll = c.collection("Payroll", project=fin)
    policies = c.collection("Policies", project=fin)
    reviews = c.collection("Reviews", project=hr)
    # Collections made before documents had to sit in a workspace: one open and one restricted, both directly under the
    # organization. They are still readable, but a channel never reaches them.
    handbook = c.legacy_collection("Handbook", visibility="org")
    secrets = c.legacy_collection("Board")
    upload(c.store, "payroll.pdf", "salary", collection=payroll)
    upload(c.store, "policies.pdf", "travel policy", collection=policies)
    upload(c.store, "reviews.pdf", "ratings", collection=reviews)
    upload(c.store, "handbook.pdf", "holidays", collection=handbook)
    upload(c.store, "board.pdf", "minutes", collection=secrets)
    upload(c.store, "general.pdf", "welcome")  # the default collection

    reply = c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "anything"})
    assert reply.status_code == 200
    # The workspace's two collections (and its own, empty, watch collection). Not the default collection, not an open
    # one that belongs to the whole organization, not another workspace's, not a restricted one outside the workspace.
    assert sorted(x["filename"] for x in reply.json()["citations"]) == [
        "payroll.pdf",
        "policies.pdf",
    ]
    assert reply.json()["collections_searched"] == 3


def test_the_workspace_view_fails_closed_when_workos_is_down(c) -> None:
    fin, _ = team(c)
    c.collection("Payroll", project=fin)
    c.collection("Policies", project=fin)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(collection_access=c.collections))
    )

    healthy = workspace_store(request, BOB, c.store, fin)
    assert {k.name for k in healthy.list_collections()} == {
        "Payroll",
        "Policies",
        "Watched files - Finance",
    }

    c.w.fail = RuntimeError("WorkOS is down")
    degraded = workspace_store(request, BOB, c.store, fin)
    assert {
        k.name for k in degraded.list_collections()
    } == set()  # nothing of a workspace is shown unasked


def test_a_new_workspace_answers_from_its_empty_watch_collection_and_cites_nothing(c) -> None:
    _, channel = team(c)
    reply = c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "hello"})
    assert reply.status_code == 200
    assert reply.json()["citations"] == [] and reply.json()["collections_searched"] == 1


def test_a_channel_cannot_be_asked_while_workos_is_down(c) -> None:
    _, channel = team(c)
    c.w.fail = RuntimeError("WorkOS is down")
    reply = c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "hello"})
    assert reply.status_code == 404  # failing closed: what cannot be checked is not shown


def test_a_full_channel_refuses_the_next_question_before_anything_is_asked(c) -> None:
    fin, channel = team(c)
    upload(c.store, "a.pdf", "text", collection=c.collection("Docs", project=fin))
    app.dependency_overrides[settings_dependency] = lambda: settings(max_messages=2)
    assert c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "one"}).status_code == 200
    full = c.as_(EVE).post(f"/channels/{channel}/ask", json={"question": "two"})
    assert full.status_code == 409 and "limit" in full.json()["detail"]


# ── managing ─────────────────────────────────────────────────────────────────


def test_only_a_workspace_owner_renames_or_deletes_a_channel_and_its_workos_resource_goes(
    c,
) -> None:
    fin, channel = team(c)
    assert c.as_(BOB).patch(f"/channels/{channel}", json={"title": "x"}).status_code == 403
    assert c.as_(BOB).delete(f"/channels/{channel}").status_code == 403
    assert c.as_(DAN).delete(f"/channels/{channel}").status_code == 404

    renamed = c.as_(ALICE).patch(f"/channels/{channel}", json={"title": "Budget 2027"})
    assert renamed.status_code == 200 and renamed.json()["title"] == "Budget 2027"

    assert c.as_(ALICE).delete(f"/channels/{channel}").status_code == 204
    assert ("channel", channel) not in c.w.parent
    assert c.as_(ALICE).get(f"/channels/{channel}").status_code == 404
    assert c.chat.list_channels(fin) == []


def test_a_workspace_that_still_has_channels_cannot_be_deleted(c) -> None:
    fin, channel = team(c)
    assert c.as_(ALICE).delete(f"/projects/{fin}").status_code == 409
    assert c.as_(ALICE).delete(f"/channels/{channel}").status_code == 204
    assert c.as_(ALICE).delete(f"/projects/{fin}").status_code == 204


def test_a_channel_whose_workos_resource_cannot_be_made_is_taken_back(c) -> None:
    fin = c.project("Finance", editor=(BOB,))

    async def refuse(*args, **kwargs):
        raise RuntimeError("WorkOS refused")

    c.channels.ensure_resource = refuse
    made = c.as_(BOB).post(f"/projects/{fin}/channels", json={"title": "Lost"})
    assert made.status_code == 503
    assert c.chat.list_channels(fin) == []


# ── a channel is not a personal conversation ─────────────────────────────────


def test_personal_conversation_routes_cannot_reach_a_channel(c) -> None:
    _, channel = team(c)
    personal = c.chat.create_conversation("bob", "my own")

    assert c.as_(BOB).get(f"/conversations/{channel}").status_code == 404  # bob created the channel
    assert c.as_(BOB).patch(f"/conversations/{channel}", json={"title": "x"}).status_code == 404
    assert c.as_(BOB).delete(f"/conversations/{channel}").status_code == 404
    listed = c.as_(BOB).get("/conversations").json()
    assert [x["id"] for x in listed] == [personal.id]
    assert c.chat.get_conversation(personal.id).project_id is None
    with pytest.raises(KeyError):
        c.chat.get_conversation(channel)


def test_erasing_a_person_removes_their_conversations_but_not_a_workspaces_channels(c) -> None:
    fin, channel = team(c)
    upload(c.store, "a.pdf", "text", collection=c.collection("Docs", project=fin))
    c.as_(BOB).post(f"/channels/{channel}/ask", json={"question": "mine"})
    c.chat.create_conversation("bob", "private")

    assert c.chat.erase_owned_by("bob") == 1  # only the personal one is counted and deleted

    remaining = c.chat.get_channel(channel)
    assert remaining.owner_id == "erased"
    assert [m.author_email for m in c.chat.messages(channel)] == [None, None]
    assert (
        c.chat.messages(channel)[0].content == "mine"
    )  # what was asked stays: it is the workspace's record


def test_a_channel_does_not_expire_for_being_idle_but_a_personal_conversation_does(c) -> None:
    _, channel = team(c)
    personal = c.chat.create_conversation("bob", "old")
    c.chat.connection.execute(
        "UPDATE chat_conversations SET updated_at = now() - interval '400 days'"
    )
    assert c.chat.purge_expired(90) == 1
    assert c.chat.get_channel(channel).id == channel
    with pytest.raises(KeyError):
        c.chat.get_conversation(personal.id)


def test_an_administrator_with_no_role_on_the_workspace_reads_and_asks_in_its_channels(c) -> None:
    fin, channel = team(c)
    assert [x["id"] for x in c.as_(ROOT).get(f"/projects/{fin}/channels").json()] == [channel]
    assert c.as_(ROOT).get(f"/channels/{channel}").status_code == 200
    c.collection("Payroll", project=fin)
    upload(c.store, "payroll.pdf", "salary bands", collection=_collection(c, "Payroll"))
    asked = c.as_(ROOT).post(f"/channels/{channel}/ask", json={"question": "What is the band?"})
    assert asked.status_code == 200, asked.text
