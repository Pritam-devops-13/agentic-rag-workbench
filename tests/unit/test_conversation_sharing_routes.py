"""Sharing a saved conversation over HTTP: who is let in, who is turned away, and what removal does."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from chat_fakes import FakeStore
from fastapi.testclient import TestClient
from sharing_fakes import FakeAccess

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    chat_store_dependency,
    conversation_access_dependency,
    org_directory_dependency,
    settings_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.authz import AuthenticatedUser, RoleBackend, set_backend
from ai_engineer_lab.authz.conversation_backend import ConversationBackend

pytestmark = pytest.mark.unit

ORG = "org_01ABC"


def person(user_id: str, role: str = "member", org: str = ORG) -> AuthenticatedUser:
    return AuthenticatedUser(user_id, org, role, membership_id=f"om_{user_id}")


ALICE, BOB, CARA = person("alice"), person("bob"), person("cara")
ROOT = person("root", "admin")
OUTSIDER = person("eve", org="org_01OTHER")


class FakeDirectory:
    def __init__(self) -> None:
        self.people = {
            "alice": Member("alice", "om_alice", "Alice Ng", "alice@example.com", "member"),
            "bob": Member("bob", "om_bob", "Bob Roy", "bob@example.com", "member"),
            "cara": Member("cara", "om_cara", "Cara Lee", "cara@example.com", "member"),
            "root": Member("root", "om_root", "Root Admin", "root@example.com", "admin"),
        }
        self.fail: Exception | None = None

    async def members(self, organization_id: str) -> list[Member]:
        if self.fail:
            raise self.fail
        return list(self.people.values())

    async def membership_id_for(self, organization_id: str, user_id: str) -> str | None:
        if self.fail:
            raise self.fail
        found = self.people.get(user_id)
        return found.membership_id if found else None


class Harness:
    def __init__(self) -> None:
        self.store = FakeStore(ORG)
        self.access = FakeAccess()
        self.directory = FakeDirectory()
        self.access.users = {f"om_{name}": name for name in ("alice", "bob", "cara", "dan", "root")}
        self.max_shares = 20
        self.who = ALICE
        app.dependency_overrides[current_user] = lambda: self.who
        app.dependency_overrides[tenant_id_dependency] = lambda: self.who.tenant_id
        app.dependency_overrides[chat_store_dependency] = lambda: self.store
        app.dependency_overrides[conversation_access_dependency] = lambda: self.access
        app.dependency_overrides[org_directory_dependency] = lambda: self.directory
        app.dependency_overrides[settings_dependency] = lambda: SimpleNamespace(
            conversation_max_shares=self.max_shares
        )
        app.state.conversation_access = self.access
        app.state.org_directory = self.directory
        set_backend(ConversationBackend(self.access))
        self.http = TestClient(app)

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.who = who
        return self.http

    def conversation(self, owner: str = "alice", title: str = "Fees", source: str = "chat") -> str:
        c = self.store.create_conversation(owner, title)
        self.store.append_turn(c.id, user_text="q", assistant_text="a", source=source)
        return c.id

    def share(self, conversation_id: str, user_id: str, role: str = "viewer", by=ALICE):
        return self.as_(by).post(
            f"/conversations/{conversation_id}/members", json={"user_id": user_id, "role": role}
        )


@pytest.fixture
def h(monkeypatch):
    import ai_engineer_lab.api.middleware as middleware
    import ai_engineer_lab.authentication.middleware as auth_middleware

    off = lambda: SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)  # noqa: E731
    monkeypatch.setattr(middleware, "get_settings", off)
    monkeypatch.setattr(auth_middleware, "get_settings", off)
    harness = Harness()
    yield harness
    app.dependency_overrides.clear()
    app.state.conversation_access = None
    app.state.org_directory = None
    set_backend(RoleBackend())


# ── sharing and reading ──────────────────────────────────────────────────────


def test_a_shared_viewer_can_read_what_was_private(h) -> None:
    cid = h.conversation()
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404

    shared = h.share(cid, "bob")

    assert shared.status_code == 200
    assert shared.json() == {
        "user_id": "bob",
        "name": "Bob Roy",
        "email": "bob@example.com",
        "role": "viewer",
    }
    read = h.as_(BOB).get(f"/conversations/{cid}")
    assert read.status_code == 200 and read.json()["conversation"]["shared"] is True
    assert h.store.get_conversation(cid).shared is True


def test_a_conversation_about_documents_cannot_be_shared_with_a_person(h) -> None:
    cid = h.conversation(source="documents")

    refused = h.share(cid, "bob")

    assert refused.status_code == 422 and "private" in refused.json()["detail"]
    assert h.access.calls == [] and h.store.get_conversation(cid).shared is False
    detail = h.as_(ALICE).get(f"/conversations/{cid}").json()
    assert detail["can"]["share"] is False and detail["can"]["write"] is True


def test_a_viewer_cannot_rename_delete_or_share_it_on(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob", "viewer")
    bob = h.as_(BOB)
    assert bob.patch(f"/conversations/{cid}", json={"title": "mine now"}).status_code == 404
    assert bob.delete(f"/conversations/{cid}").status_code == 404
    assert h.share(cid, "cara", by=BOB).status_code == 404
    assert h.store.get_conversation(cid).title == "Fees"


def test_an_editor_may_continue_it_but_not_rename_it(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob", "editor")
    assert h.as_(BOB).patch(f"/conversations/{cid}", json={"title": "x"}).status_code == 404

    from ai_engineer_lab.authz import Action, Resource, ResourceType
    from ai_engineer_lab.authz.sync import can_sync

    resource = Resource(ResourceType.CONVERSATION, cid, ORG, "alice", shared=True)
    assert can_sync(BOB, Action.CONVERSATION_WRITE, resource)
    h.share(cid, "cara", "viewer")
    assert not can_sync(CARA, Action.CONVERSATION_WRITE, resource)


def test_sharing_again_changes_the_role(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob", "viewer")
    again = h.share(cid, "bob", "editor")
    assert again.json()["role"] == "editor"
    listed = h.as_(ALICE).get(f"/conversations/{cid}/members").json()
    assert [(m["user_id"], m["role"]) for m in listed] == [("bob", "editor")]


def test_the_conversation_says_what_the_caller_may_do_with_it(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob", "viewer")
    h.share(cid, "cara", "editor")

    def can(who):
        return h.as_(who).get(f"/conversations/{cid}").json()["can"]

    assert can(ALICE) == {"write": True, "share": True, "rename": True}
    assert can(BOB) == {"write": False, "share": False, "rename": False}
    assert can(CARA) == {"write": True, "share": False, "rename": False}


# ── removal ──────────────────────────────────────────────────────────────────


def test_removing_a_person_ends_their_access_on_the_next_request(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 200

    gone = h.as_(ALICE).delete(f"/conversations/{cid}/members/bob")

    assert gone.status_code == 204
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404
    assert h.as_(ALICE).get(f"/conversations/{cid}/members").json() == []


def test_removing_someone_who_was_not_given_access_is_not_found(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    assert h.as_(ALICE).delete(f"/conversations/{cid}/members/cara").status_code == 404
    assert h.as_(ALICE).delete(f"/conversations/{h.conversation()}/members/bob").status_code == 404


def test_only_the_owner_can_list_share_or_remove(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob", "editor")
    for who in (BOB, ROOT, CARA):
        client = h.as_(who)
        assert client.get(f"/conversations/{cid}/members").status_code == 404
        assert (
            client.post(
                f"/conversations/{cid}/members", json={"user_id": "cara", "role": "viewer"}
            ).status_code
            == 404
        )
        assert client.delete(f"/conversations/{cid}/members/bob").status_code == 404
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 200  # nothing above changed it


# ── who can be named ─────────────────────────────────────────────────────────


def test_you_cannot_share_with_yourself(h) -> None:
    cid = h.conversation()
    refused = h.share(cid, "alice")
    assert refused.status_code == 422
    assert h.access.calls == []


def test_a_person_outside_the_organization_cannot_be_named(h) -> None:
    cid = h.conversation()
    refused = h.share(cid, "user_01STRANGER")
    assert refused.status_code == 422
    assert "not an active member" in refused.json()["detail"]
    assert h.store.get_conversation(cid).shared is False
    assert not h.access.resources


def test_a_malformed_user_id_is_refused_before_anything_happens(h) -> None:
    cid = h.conversation()
    assert h.share(cid, "bob/../x").status_code == 422
    assert h.access.calls == []


def test_another_organizations_conversation_does_not_exist_for_a_sharer(h) -> None:
    cid = h.conversation()
    assert h.share(cid, "bob", by=OUTSIDER).status_code == 404


def test_the_share_cap_blocks_a_new_person_but_not_a_role_change(h) -> None:
    h.max_shares = 2
    cid = h.conversation()
    assert h.share(cid, "bob").status_code == 200
    assert h.share(cid, "cara").status_code == 200
    h.directory.people["dan"] = Member("dan", "om_dan", "Dan", "dan@example.com", "member")
    full = h.share(cid, "dan")
    assert full.status_code == 409
    assert h.share(cid, "bob", "editor").status_code == 200


# ── the list of who has it, and of what was shared with me ───────────────────


def test_the_share_list_names_people_and_is_empty_before_sharing(h) -> None:
    cid = h.conversation()
    assert h.as_(ALICE).get(f"/conversations/{cid}/members").json() == []
    h.share(cid, "bob", "editor")
    h.share(cid, "cara", "viewer")
    listed = h.as_(ALICE).get(f"/conversations/{cid}/members").json()
    assert {(m["name"], m["role"]) for m in listed} == {
        ("Bob Roy", "editor"),
        ("Cara Lee", "viewer"),
    }


def test_the_shared_with_me_list_has_only_what_was_shared_and_follows_removal(h) -> None:
    shared = h.conversation(title="Shared")
    h.conversation(title="Private")
    own = h.conversation("bob", title="Bob's own")
    h.share(shared, "bob")

    mine = h.as_(BOB).get("/conversations", params={"scope": "shared"}).json()
    assert [c["id"] for c in mine] == [shared]
    assert mine[0]["owner_id"] == "alice"
    assert own not in [c["id"] for c in mine]
    assert [c["id"] for c in h.as_(BOB).get("/conversations").json()] == [own]

    h.as_(ALICE).delete(f"/conversations/{shared}/members/bob")
    assert h.as_(BOB).get("/conversations", params={"scope": "shared"}).json() == []


def test_a_shared_row_says_who_shared_it_and_what_the_guest_may_do(h) -> None:
    viewing = h.conversation(title="Read only")
    editing = h.conversation(title="Editable")
    own = h.conversation("bob", title="Bob's own")
    h.share(viewing, "bob", "viewer")
    h.share(editing, "bob", "editor")

    shared = {c["id"]: c for c in h.as_(BOB).get("/conversations", params={"scope": "shared"}).json()}

    assert shared[viewing]["owner_name"] == "Alice Ng" and shared[viewing]["owner_email"] == "alice@example.com"
    assert (shared[viewing]["my_role"], shared[editing]["my_role"]) == ("viewer", "editor")
    mine = {c["id"]: c for c in h.as_(BOB).get("/conversations").json()}
    assert (mine[own]["owner_name"], mine[own]["owner_email"], mine[own]["my_role"]) == (None, None, None)


def test_the_paged_shared_list_and_the_opened_conversation_say_it_too(h) -> None:
    shared = h.conversation(title="Shared")
    h.share(shared, "bob", "editor")

    page = h.as_(BOB).get("/conversations/page", params={"scope": "shared"}).json()
    assert (page["items"][0]["owner_name"], page["items"][0]["my_role"]) == ("Alice Ng", "editor")
    opened = h.as_(BOB).get(f"/conversations/{shared}").json()["conversation"]
    assert (opened["owner_name"], opened["owner_email"], opened["my_role"]) == ("Alice Ng", "alice@example.com", "editor")
    own = h.as_(ALICE).get(f"/conversations/{shared}").json()["conversation"]
    assert (own["owner_name"], own["my_role"]) == (None, None)


def test_a_directory_failure_leaves_the_shared_list_working_without_names(h) -> None:
    shared = h.conversation(title="Shared")
    h.share(shared, "bob", "viewer")
    h.directory.fail = RuntimeError("directory down")

    listed = h.as_(BOB).get("/conversations", params={"scope": "shared"})

    assert listed.status_code == 200
    [row] = listed.json()
    assert (row["id"], row["owner_name"], row["owner_email"], row["my_role"]) == (shared, None, None, "viewer")


def test_a_conversation_the_database_does_not_mark_as_shared_is_never_listed_or_opened(h) -> None:
    """If WorkOS and PostgreSQL ever disagree, the list and the check give the same answer: not shared."""
    cid = h.conversation()
    h.access.resources.add(cid)
    h.access.roles[cid] = {"om_bob": "editor"}  # a role WorkOS holds that the row never recorded
    assert h.as_(BOB).get("/conversations", params={"scope": "shared"}).json() == []
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


# ── failures are denials, never accidental access ────────────────────────────


def test_when_workos_is_down_the_owner_still_reads_and_a_guest_does_not(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    h.access.fail = TimeoutError("slow")
    assert h.as_(ALICE).get(f"/conversations/{cid}").status_code == 200
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_a_workos_failure_while_sharing_is_a_503_and_leaves_nothing_marked(h) -> None:
    cid = h.conversation()
    h.access.fail = TimeoutError("slow")
    failed = h.share(cid, "bob")
    assert failed.status_code == 503 and "Retry-After" in failed.headers
    assert h.store.get_conversation(cid).shared is False


def test_the_people_directory_failing_does_not_stop_a_share_from_being_listed(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    h.directory.fail = RuntimeError("down")
    listed = h.as_(ALICE).get(f"/conversations/{cid}/members")
    assert listed.status_code == 200
    assert listed.json()[0]["user_id"] == "bob" and listed.json()[0]["name"] is None


def test_sharing_is_unavailable_until_it_is_switched_on(h) -> None:
    del app.dependency_overrides[conversation_access_dependency]
    app.state.conversation_access = None
    cid = h.conversation()
    assert h.share(cid, "bob").status_code == 503
    assert h.as_(ALICE).get(f"/conversations/{cid}").status_code == 200


# ── cleanup ──────────────────────────────────────────────────────────────────


def test_deleting_a_shared_conversation_drops_its_workos_resource(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    assert h.as_(ALICE).delete(f"/conversations/{cid}").status_code == 204
    assert ("delete_resource", ORG, cid) in h.access.calls
    assert cid not in h.access.resources


def test_deleting_one_that_was_never_shared_does_not_call_workos(h) -> None:
    cid = h.conversation()
    assert h.as_(ALICE).delete(f"/conversations/{cid}").status_code == 204
    assert h.access.calls == []


def test_an_administrator_deleting_a_shared_conversation_cleans_up_too(h, monkeypatch) -> None:
    from ai_engineer_lab.api import conversation_routes

    # The administrator's deletion of someone else's chat is logged first (persistence/chat_review.py); the log is not
    # what this test is about, so it is faked here and covered in tests/unit/test_conversation_routes.py.
    fake_review = SimpleNamespace(record=lambda **kwargs: None)
    monkeypatch.setattr(
        conversation_routes.ChatReview, "ready", classmethod(lambda cls, *a, **k: fake_review)
    )
    h.store.connection = None
    h.store.tenant_id = ORG
    cid = h.conversation()
    h.share(cid, "bob")
    assert h.as_(ROOT).delete(f"/conversations/{cid}").status_code == 204
    assert cid not in h.access.resources


def test_erasing_mine_cleans_up_only_the_shared_ones(h) -> None:
    shared, private = h.conversation(), h.conversation()
    h.share(shared, "bob")
    assert h.as_(ALICE).delete("/conversations").json() == {"deleted": 2}
    assert [c for c in h.access.calls if c[0] == "delete_resource"] == [
        ("delete_resource", ORG, shared)
    ]
    assert private not in h.access.resources


def test_a_failed_cleanup_does_not_fail_the_deletion(h) -> None:
    cid = h.conversation()
    h.share(cid, "bob")
    h.access.fail = TimeoutError("slow")
    assert h.as_(ALICE).delete(f"/conversations/{cid}").status_code == 204
    assert h.store.conversations == {}


# ── the people list ──────────────────────────────────────────────────────────


def test_members_see_names_and_emails_and_administrators_also_roles(h) -> None:
    as_member = h.as_(ALICE).get("/org/members").json()
    assert {m["name"] for m in as_member} >= {"Alice Ng", "Bob Roy"}
    assert all(m["role"] is None for m in as_member)
    as_admin = h.as_(ROOT).get("/org/members").json()
    assert {m["user_id"]: m["role"] for m in as_admin}["root"] == "admin"


def test_the_people_list_failing_is_a_503(h) -> None:
    h.directory.fail = RuntimeError("down")
    assert h.as_(ALICE).get("/org/members").status_code == 503
