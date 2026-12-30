"""Groups over HTTP: who manages them, and what sharing a conversation with one does for its members."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from chat_fakes import FakeStore
from fastapi.testclient import TestClient
from sharing_fakes import FakeAccess, FakeGroups

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    chat_store_dependency,
    conversation_access_dependency,
    org_directory_dependency,
    org_groups_dependency,
    settings_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.authz import AuthenticatedUser, RoleBackend, set_backend
from ai_engineer_lab.authz.conversation_backend import ConversationBackend

pytestmark = pytest.mark.unit

ORG = "org_01ABC"
OTHER_ORG = "org_01OTHER"


def person(user_id: str, role: str = "member", org: str = ORG) -> AuthenticatedUser:
    return AuthenticatedUser(user_id, org, role, membership_id=f"om_{user_id}")


ALICE, BOB, CARA, DAN = person("alice"), person("bob"), person("cara"), person("dan")
ROOT = person("root", "admin")


class FakeDirectory:
    def __init__(self) -> None:
        self.people = {
            n: Member(
                n, f"om_{n}", n.title(), f"{n}@example.com", "admin" if n == "root" else "member"
            )
            for n in ("alice", "bob", "cara", "dan", "root")
        }
        self.fail: Exception | None = None

    async def members(self, organization_id: str, *, refresh: bool = False) -> list[Member]:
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
        self.groups = FakeGroups()
        self.access.group_members = self.groups.of
        self.access.users = {f"om_{n}": n for n in ("alice", "bob", "cara", "dan", "root")}
        self.directory = FakeDirectory()
        self.max_shares = 20
        self.who = ALICE
        app.dependency_overrides[current_user] = lambda: self.who
        app.dependency_overrides[tenant_id_dependency] = lambda: self.who.tenant_id
        app.dependency_overrides[chat_store_dependency] = lambda: self.store
        app.dependency_overrides[conversation_access_dependency] = lambda: self.access
        app.dependency_overrides[org_directory_dependency] = lambda: self.directory
        app.dependency_overrides[org_groups_dependency] = lambda: self.groups
        app.dependency_overrides[settings_dependency] = lambda: SimpleNamespace(
            conversation_max_shares=self.max_shares
        )
        app.state.conversation_access = self.access
        app.state.org_groups = self.groups  # read from the app state when a shared conversation is deleted
        set_backend(ConversationBackend(self.access))
        self.http = TestClient(app)

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.who = who
        return self.http

    def group(self, name: str, *members: str, org: str = ORG) -> str:
        group = self.groups.add_group(org, name)
        for user_id in members:
            self.groups.of[group.id][f"om_{user_id}"] = user_id
        return group.id

    def conversation(self, owner: str = "alice", source: str = "chat") -> str:
        c = self.store.create_conversation(owner, "Fees")
        self.store.append_turn(c.id, user_text="q", assistant_text="a", source=source)
        return c.id

    def share_group(self, cid: str, group_id: str, role: str = "viewer", by=ALICE):
        return self.as_(by).post(
            f"/conversations/{cid}/groups", json={"group_id": group_id, "role": role}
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
    app.state.org_groups = None
    set_backend(RoleBackend())


# ── managing groups ──────────────────────────────────────────────────────────


def test_a_member_may_list_groups_but_not_manage_them(h) -> None:
    gid = h.group("Finance", "bob")
    alice = h.as_(ALICE)

    listed = alice.get("/org/groups")
    assert listed.status_code == 200
    assert listed.json() == [{"id": gid, "name": "Finance", "description": ""}]

    assert alice.post("/org/groups", json={"name": "New"}).status_code == 403
    assert alice.patch(f"/org/groups/{gid}", json={"name": "X"}).status_code == 403
    assert alice.delete(f"/org/groups/{gid}").status_code == 403
    assert alice.put(f"/org/groups/{gid}/members/dan").status_code == 403
    assert alice.delete(f"/org/groups/{gid}/members/bob").status_code == 403
    assert alice.get("/org/groups/overview").status_code == 403
    assert [c for c in h.groups.calls if c[0] in {"create", "update", "delete", "add_member"}] == []


def test_the_member_list_of_groups_does_not_reveal_who_is_in_them(h) -> None:
    h.group("Finance", "bob", "cara")
    body = h.as_(ALICE).get("/org/groups").text
    assert "bob" not in body and "cara" not in body


def test_an_admin_creates_a_group_and_it_is_logged(h, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.org_routes"):
        made = h.as_(ROOT).post(
            "/org/groups", json={"name": "  Finance ", "description": " The team "}
        )
    assert made.status_code == 201
    assert made.json()["name"] == "Finance" and made.json()["description"] == "The team"
    [record] = [r for r in caplog.records if r.getMessage() == "org_group_created"]
    assert record.fields["actor_id"] == "root" and record.fields["group_id"] == made.json()["id"]
    assert [g["name"] for g in h.as_(ALICE).get("/org/groups").json()] == ["Finance"]


def test_group_names_are_unique_per_organization_ignoring_case(h) -> None:
    h.group("Finance")
    assert h.as_(ROOT).post("/org/groups", json={"name": "FINANCE"}).status_code == 409
    other = h.group("Legal")
    assert h.as_(ROOT).patch(f"/org/groups/{other}", json={"name": "finance"}).status_code == 409
    assert (
        h.as_(ROOT).patch(f"/org/groups/{other}", json={"name": "Legal"}).status_code == 200
    )  # itself is fine


@pytest.mark.parametrize(
    "body", [{"name": ""}, {"name": "x" * 81}, {"name": "ok", "description": "d" * 201}, {}]
)
def test_a_bad_group_body_is_refused(h, body) -> None:
    assert h.as_(ROOT).post("/org/groups", json=body).status_code == 422
    assert [c for c in h.groups.calls if c[0] == "create"] == []


def test_the_number_of_groups_is_capped(h) -> None:
    from ai_engineer_lab.api.org_routes import MAX_GROUPS

    for n in range(MAX_GROUPS):
        h.group(f"Team {n}")
    assert h.as_(ROOT).post("/org/groups", json={"name": "One more"}).status_code == 409


def test_an_admin_renames_and_deletes_a_group(h, caplog) -> None:
    gid = h.group("Finance")
    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.org_routes"):
        renamed = h.as_(ROOT).patch(f"/org/groups/{gid}", json={"name": "Accounts"})
        deleted = h.as_(ROOT).delete(f"/org/groups/{gid}")
    assert renamed.json()["name"] == "Accounts" and deleted.status_code == 204
    assert {r.getMessage() for r in caplog.records} >= {"org_group_updated", "org_group_deleted"}
    assert h.as_(ROOT).get("/org/groups").json() == []


def test_changing_nothing_is_refused_and_unknown_groups_are_404(h) -> None:
    gid = h.group("Finance")
    assert h.as_(ROOT).patch(f"/org/groups/{gid}", json={}).status_code == 422
    assert h.as_(ROOT).patch("/org/groups/group_missing", json={"name": "x"}).status_code == 404
    assert h.as_(ROOT).delete("/org/groups/group_missing").status_code == 404


@pytest.mark.parametrize("bad", ["not-a-group", "group_", "group_a/../b", "group_%2e%2e"])
def test_a_malformed_group_id_never_reaches_workos(h, bad) -> None:
    answer = h.as_(ROOT).delete(f"/org/groups/{bad}")
    assert answer.status_code in {404, 422}
    assert [c for c in h.groups.calls if c[0] == "delete"] == []


def test_another_organizations_group_cannot_be_touched(h) -> None:
    foreign = h.group("Theirs", org=OTHER_ORG)
    assert h.as_(ROOT).delete(f"/org/groups/{foreign}").status_code == 404
    assert h.as_(ROOT).patch(f"/org/groups/{foreign}", json={"name": "Mine"}).status_code == 404
    assert h.as_(ROOT).put(f"/org/groups/{foreign}/members/bob").status_code == 404
    assert h.groups.by_org[OTHER_ORG][foreign].name == "Theirs"
    assert h.as_(ROOT).get("/org/groups").json() == []


def test_an_admin_adds_and_removes_members_and_adding_twice_is_fine(h, caplog) -> None:
    gid = h.group("Finance")
    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.org_routes"):
        assert h.as_(ROOT).put(f"/org/groups/{gid}/members/bob").status_code == 204
        assert h.as_(ROOT).put(f"/org/groups/{gid}/members/bob").status_code == 204
        assert list(h.groups.of[gid]) == ["om_bob"]
        assert h.as_(ROOT).delete(f"/org/groups/{gid}/members/bob").status_code == 204
    assert h.groups.of[gid] == {}
    assert {"org_group_member_added", "org_group_member_removed"} <= {
        r.getMessage() for r in caplog.records
    }


def test_only_active_members_of_the_organization_can_be_added(h) -> None:
    gid = h.group("Finance")
    assert h.as_(ROOT).put(f"/org/groups/{gid}/members/eve").status_code == 422
    assert h.groups.of[gid] == {}


def test_removing_someone_who_is_not_in_the_group_is_a_404(h) -> None:
    gid = h.group("Finance", "bob")
    assert h.as_(ROOT).delete(f"/org/groups/{gid}/members/cara").status_code == 404
    assert h.as_(ROOT).delete("/org/groups/group_missing/members/bob").status_code == 404


def test_the_overview_lists_every_group_with_its_members(h) -> None:
    a = h.group("Finance", "bob", "cara")
    b = h.group("Legal")
    body = {g["id"]: g for g in h.as_(ROOT).get("/org/groups/overview").json()}
    assert sorted(body[a]["member_ids"]) == ["bob", "cara"]
    assert body[b]["member_ids"] == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/org/groups", None),
        ("get", "/org/groups/overview", None),
        ("post", "/org/groups", {"name": "x"}),
        ("delete", "/org/groups/group_one", None),
        ("put", "/org/groups/group_one/members/bob", None),
    ],
)
def test_a_workos_failure_is_a_503_with_a_retry_hint_and_no_detail(h, method, path, body) -> None:
    h.groups.fail = RuntimeError("secret: sk_live_123")
    request = getattr(h.as_(ROOT), method)
    answer = request(path, json=body) if body is not None else request(path)
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "5"
    assert "sk_live_123" not in answer.text


@pytest.mark.parametrize("status", [401, 403, 422, 500])
def test_the_log_says_which_status_workos_refused_a_group_with_but_never_its_body(
    h, caplog, status
) -> None:
    from ai_engineer_lab.authz.workos_http import WorkOSHttpError

    h.groups.fail = WorkOSHttpError(status)
    with caplog.at_level(logging.WARNING, logger="ai_engineer_lab.api.org_routes"):
        answer = h.as_(ROOT).post("/org/groups", json={"name": "Finance"})
    assert answer.status_code == 503
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert f"WorkOS status {status}" in logged


def test_a_failure_that_is_not_an_answer_from_workos_logs_only_its_type(h, caplog) -> None:
    h.groups.fail = RuntimeError("secret: sk_live_123")
    with caplog.at_level(logging.WARNING, logger="ai_engineer_lab.api.org_routes"):
        h.as_(ROOT).post("/org/groups", json={"name": "Finance"})
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert (
        "RuntimeError" in logged and "WorkOS status" not in logged and "sk_live_123" not in logged
    )


# ── sharing a conversation with a group ──────────────────────────────────────


def test_a_conversation_about_documents_cannot_be_shared_with_a_group(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation(source="documents")

    refused = h.share_group(cid, gid)

    assert refused.status_code == 422 and "private" in refused.json()["detail"]
    assert h.store.get_conversation(cid).shared is False
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_every_member_of_the_group_can_read_and_outsiders_cannot(h, caplog) -> None:
    gid = h.group("Finance", "bob", "cara")
    cid = h.conversation()
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404

    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.conversation_routes"):
        shared = h.share_group(cid, gid)

    assert shared.status_code == 200
    assert shared.json() == {"group_id": gid, "name": "Finance", "role": "viewer"}
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 200
    assert h.as_(CARA).get(f"/conversations/{cid}").status_code == 200
    assert h.as_(DAN).get(f"/conversations/{cid}").status_code == 404
    assert h.store.get_conversation(cid).shared is True
    [record] = [r for r in caplog.records if r.getMessage() == "conversation_shared_group"]
    assert record.fields["group_id"] == gid and record.fields["role"] == "viewer"


def test_a_group_viewer_cannot_continue_but_a_group_editor_can(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.share_group(cid, gid, "viewer")
    assert h.as_(BOB).get(f"/conversations/{cid}").json()["can"]["write"] is False
    h.share_group(cid, gid, "editor")
    assert h.as_(BOB).get(f"/conversations/{cid}").json()["can"]["write"] is True
    assert h.access.group_roles[cid] == {gid: "editor"}  # replaced, never both


def test_leaving_the_group_takes_the_access_away_on_the_next_request(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.share_group(cid, gid)
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 200

    assert h.as_(ROOT).delete(f"/org/groups/{gid}/members/bob").status_code == 204

    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_joining_the_group_later_gives_the_access_without_the_owner_doing_anything(h) -> None:
    gid = h.group("Finance")
    cid = h.conversation()
    h.share_group(cid, gid)
    assert h.as_(DAN).get(f"/conversations/{cid}").status_code == 404

    h.as_(ROOT).put(f"/org/groups/{gid}/members/dan")

    assert h.as_(DAN).get(f"/conversations/{cid}").status_code == 200


def test_deleting_the_group_takes_the_access_away(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.share_group(cid, gid)
    h.as_(ROOT).delete(f"/org/groups/{gid}")
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_deleting_a_conversation_shared_with_groups_clears_the_groups_role_too(h) -> None:
    # WorkOS leaves a group's role assignment behind when the resource is deleted (Staging, step 18), so the groups'
    # roles are removed first, and only for the groups that hold one.
    finance, ops = h.group("Finance", "bob"), h.group("Ops", "cara")
    cid = h.conversation()
    h.share_group(cid, finance, "editor")

    assert h.as_(ALICE).delete(f"/conversations/{cid}").status_code == 204

    assert h.access.group_roles.get(cid, {}) == {}
    assert ("unassign_group", finance, cid) in h.access.calls
    assert ("unassign_group", ops, cid) not in h.access.calls
    assert cid not in h.access.resources


def test_the_resource_is_kept_when_the_groups_roles_could_not_be_cleared(h) -> None:
    # Best effort for the user, but never a silent leftover: the resource stays, so reconcile can find it.
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.share_group(cid, gid)
    h.access.fail = RuntimeError("workos down")

    assert h.as_(ALICE).delete(f"/conversations/{cid}").status_code == 204  # the row is gone either way

    h.access.fail = None
    assert cid in h.access.resources
    assert ("delete_resource", ORG, cid) not in h.access.calls


def test_the_owner_unshares_a_group_and_members_with_their_own_role_keep_it(h) -> None:
    gid = h.group("Finance", "bob", "cara")
    cid = h.conversation()
    h.as_(ALICE).post(f"/conversations/{cid}/members", json={"user_id": "bob", "role": "viewer"})
    h.share_group(cid, gid)

    gone = h.as_(ALICE).delete(f"/conversations/{cid}/groups/{gid}")

    assert gone.status_code == 204
    assert h.as_(CARA).get(f"/conversations/{cid}").status_code == 404
    assert (
        h.as_(BOB).get(f"/conversations/{cid}").status_code == 200
    )  # Bob was also shared with directly


def test_unsharing_a_group_that_has_no_access_is_a_404(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    assert (
        h.as_(ALICE).delete(f"/conversations/{cid}/groups/{gid}").status_code == 404
    )  # never shared
    h.share_group(cid, h.group("Other"))
    assert (
        h.as_(ALICE).delete(f"/conversations/{cid}/groups/{gid}").status_code == 404
    )  # shared, not with it


def test_the_owner_lists_the_groups_with_their_roles_and_the_people_list_is_unchanged(h) -> None:
    fin = h.group("Finance", "bob")
    legal = h.group("Legal")
    cid = h.conversation()
    h.share_group(cid, fin, "editor")
    h.share_group(cid, legal, "viewer")
    h.as_(ALICE).post(f"/conversations/{cid}/members", json={"user_id": "cara", "role": "viewer"})

    groups = h.as_(ALICE).get(f"/conversations/{cid}/groups").json()
    people = h.as_(ALICE).get(f"/conversations/{cid}/members").json()

    assert {(g["group_id"], g["name"], g["role"]) for g in groups} == {
        (fin, "Finance", "editor"),
        (legal, "Legal", "viewer"),
    }
    assert [p["user_id"] for p in people] == ["cara"]


def test_a_conversation_never_shared_has_no_groups_and_nothing_is_asked_of_workos(h) -> None:
    cid = h.conversation()
    assert h.as_(ALICE).get(f"/conversations/{cid}/groups").json() == []
    assert [c for c in h.access.calls if c[0] == "group_grants"] == []


def test_a_group_of_another_organization_is_refused(h) -> None:
    foreign = h.group("Theirs", "bob", org=OTHER_ORG)
    cid = h.conversation()
    assert h.share_group(cid, foreign).status_code == 422
    assert h.as_(ALICE).delete(f"/conversations/{cid}/groups/{foreign}").status_code == 404
    assert [c for c in h.access.calls if c[0] == "assign_group"] == []
    assert h.store.get_conversation(cid).shared is False


def test_only_the_owner_can_share_with_or_list_groups(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.share_group(cid, gid, "editor")  # Bob is now an editor through the group
    assert h.share_group(cid, gid, "viewer", by=BOB).status_code == 404
    assert h.as_(BOB).get(f"/conversations/{cid}/groups").status_code == 404
    assert h.as_(BOB).delete(f"/conversations/{cid}/groups/{gid}").status_code == 404
    assert (
        h.as_(ROOT).get(f"/conversations/{cid}/groups").status_code == 404
    )  # not even an administrator
    assert h.access.group_roles[cid] == {gid: "editor"}


def test_the_share_cap_counts_people_and_groups_together(h) -> None:
    h.max_shares = 2
    cid = h.conversation()
    h.as_(ALICE).post(f"/conversations/{cid}/members", json={"user_id": "bob", "role": "viewer"})
    first = h.group("One")
    second = h.group("Two")
    assert h.share_group(cid, first).status_code == 200
    assert h.share_group(cid, second).status_code == 409
    assert (
        h.share_group(cid, first, "editor").status_code == 200
    )  # changing a role is not a new share


def test_a_conversation_shared_through_a_group_appears_once_in_shared_with_me(h) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.as_(ALICE).post(f"/conversations/{cid}/members", json={"user_id": "bob", "role": "viewer"})
    h.share_group(cid, gid)
    listed = h.as_(BOB).get("/conversations?scope=shared").json()
    assert [c["id"] for c in listed] == [cid]
    assert h.as_(DAN).get("/conversations?scope=shared").json() == []


def test_group_membership_alone_never_lets_someone_into_an_unshared_conversation(h) -> None:
    h.group("Finance", "bob")
    cid = h.conversation()
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_a_workos_failure_while_sharing_with_a_group_is_a_503_and_the_row_is_not_left_half_marked(
    h,
) -> None:
    gid = h.group("Finance", "bob")
    cid = h.conversation()
    h.access.fail = RuntimeError("down")
    assert h.share_group(cid, gid).status_code == 503
    assert h.as_(BOB).get(f"/conversations/{cid}").status_code == 404


def test_the_overview_leaves_out_a_group_deleted_while_it_was_being_read(h) -> None:
    kept = h.group("Finance", "bob")
    h.group("Legal")
    original = h.groups.members

    async def vanishing(org: str, group_id: str):
        return None if group_id != kept else await original(org, group_id)

    h.groups.members = vanishing
    body = h.as_(ROOT).get("/org/groups/overview").json()
    assert [g["id"] for g in body] == [kept]


def test_unsharing_checks_the_group_belongs_to_my_organization_before_touching_it(h) -> None:
    foreign = h.group("Theirs", "bob", org=OTHER_ORG)
    cid = h.conversation()
    h.group("Mine")
    h.share_group(cid, h.group("Mine too"))
    h.access.group_roles[cid][foreign] = "viewer"  # as if WorkOS had accepted it

    assert h.as_(ALICE).delete(f"/conversations/{cid}/groups/{foreign}").status_code == 404
    assert foreign in h.access.group_roles[cid]
    assert [c for c in h.access.calls if c[0] == "unassign_group"] == []
