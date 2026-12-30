"""Managing the people of one's organization over HTTP: who may, what is refused, and what a failure looks like."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from chat_fakes import FakeStore
from fastapi.testclient import TestClient

from ai_engineer_lab.api.access_model import RoleInfo
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import (
    access_model_dependency,
    chat_store_dependency,
    org_directory_dependency,
    tenant_id_dependency,
)
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.org_directory import Member
from ai_engineer_lab.authz import AuthenticatedUser

pytestmark = pytest.mark.unit

ORG = "org_01ABC"


def person(user_id: str, role: str = "member") -> AuthenticatedUser:
    return AuthenticatedUser(user_id, ORG, role, membership_id=f"om_{user_id}")


ROOT = person("root", "admin")
ALICE = person("alice")


class FakeDirectory:
    """Keeps a stale cached list apart from the fresh one, as the real directory does."""

    def __init__(self) -> None:
        self.fresh = {
            "root": Member("root", "om_root", "Root Admin", "root@example.com", "admin"),
            "alice": Member("alice", "om_alice", "Alice Ng", "alice@example.com", "member"),
            "bob": Member("bob", "om_bob", "Bob Roy", "bob@example.com", "member"),
        }
        self.cached: dict[str, Member] | None = None  # what a cache hit would show
        self.fail: Exception | None = None
        self.calls: list[tuple] = []

    async def members(self, organization_id: str, *, refresh: bool = False) -> list[Member]:
        self.calls.append(("members", organization_id, refresh))
        if self.fail:
            raise self.fail
        source = self.fresh if refresh or self.cached is None else self.cached
        return list(source.values())

    async def membership_id_for(self, organization_id: str, user_id: str) -> str | None:
        found = self.fresh.get(user_id)
        return found.membership_id if found else None

    async def set_role(self, organization_id: str, user_id: str, role_slug: str) -> bool:
        self.calls.append(("set_role", organization_id, user_id, role_slug))
        if self.fail:
            raise self.fail
        found = self.fresh.get(user_id)
        if found is None:
            return False
        self.fresh[user_id] = Member(
            found.user_id, found.membership_id, found.name, found.email, role_slug
        )
        return True

    async def remove(self, organization_id: str, user_id: str) -> bool:
        self.calls.append(("remove", organization_id, user_id))
        if self.fail:
            raise self.fail
        return self.fresh.pop(user_id, None) is not None

    def changed(self) -> list[tuple]:
        return [c for c in self.calls if c[0] in {"set_role", "remove"}]


class FakeModel:
    def __init__(self) -> None:
        self.fail: Exception | None = None
        self.listed = [
            RoleInfo("member", "Member", "organization", ("documents:view",)),
            RoleInfo("admin", "Admin", "organization", ("documents:view", "observability:view")),
            RoleInfo("student", "Student", "organization", ()),
            RoleInfo("conversation-viewer", "Viewer", "conversation", ("conversation:read",)),
            RoleInfo(
                "conversation-editor",
                "Editor",
                "conversation",
                ("conversation:read", "conversation:write"),
            ),
        ]

    async def roles(self) -> list[RoleInfo]:
        if self.fail:
            raise self.fail
        return self.listed


class Harness:
    def __init__(self) -> None:
        self.directory = FakeDirectory()
        self.model = FakeModel()
        self.store = FakeStore(ORG)
        self.who = ROOT
        app.dependency_overrides[current_user] = lambda: self.who
        app.dependency_overrides[tenant_id_dependency] = lambda: self.who.tenant_id
        app.dependency_overrides[org_directory_dependency] = lambda: self.directory
        app.dependency_overrides[access_model_dependency] = lambda: self.model
        app.dependency_overrides[chat_store_dependency] = lambda: self.store
        self.http = TestClient(app)

    def as_(self, who: AuthenticatedUser) -> TestClient:
        self.who = who
        return self.http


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


# ── who may manage ───────────────────────────────────────────────────────────


def test_a_member_cannot_change_roles_remove_people_or_read_the_model(h) -> None:
    alice = h.as_(ALICE)
    assert alice.patch("/org/members/bob", json={"role": "admin"}).status_code == 403
    assert alice.delete("/org/members/bob").status_code == 403
    assert alice.get("/org/model").status_code == 403
    assert h.directory.changed() == []


def test_a_member_still_sees_the_picker_list_without_roles(h) -> None:
    body = h.as_(ALICE).get("/org/members").json()
    assert {m["user_id"] for m in body} == {"root", "alice", "bob"}
    assert all(m["role"] is None for m in body)


# ── changing a role ──────────────────────────────────────────────────────────


def test_an_admin_changes_a_role_and_it_is_logged(h, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.org_routes"):
        answer = h.as_(ROOT).patch("/org/members/bob", json={"role": "admin"})

    assert answer.status_code == 200
    assert answer.json() == {
        "user_id": "bob",
        "name": "Bob Roy",
        "email": "bob@example.com",
        "role": "admin",
    }
    assert h.directory.changed() == [("set_role", ORG, "bob", "admin")]
    [record] = [r for r in caplog.records if r.getMessage() == "org_member_role_changed"]
    assert record.fields == {
        "event": "org_member_role_changed",
        "tenant_id": ORG,
        "actor_id": "root",
        "target_user_id": "bob",
        "role_before": "member",
        "role_after": "admin",
    }


def test_giving_the_role_someone_already_has_changes_nothing(h) -> None:
    assert h.as_(ROOT).patch("/org/members/bob", json={"role": "member"}).status_code == 200
    assert h.directory.changed() == []


def test_you_cannot_change_your_own_role(h) -> None:
    answer = h.as_(ROOT).patch("/org/members/root", json={"role": "member"})
    assert answer.status_code == 422
    assert h.directory.changed() == []


@pytest.mark.parametrize("role", ["student", "owner", "", "conversation-viewer"])
def test_only_roles_the_api_has_rules_for_can_be_given(h, role) -> None:
    answer = h.as_(ROOT).patch("/org/members/bob", json={"role": role})
    assert answer.status_code == 422
    assert h.directory.changed() == []


def test_a_person_outside_the_organization_cannot_be_touched(h) -> None:
    assert h.as_(ROOT).patch("/org/members/eve", json={"role": "admin"}).status_code == 404
    assert h.as_(ROOT).delete("/org/members/eve").status_code == 404
    assert h.directory.changed() == []


def test_the_last_administrator_cannot_be_demoted_even_for_an_admin_with_a_stale_token(h) -> None:
    # The caller's token still says admin, but the directory already lists them as a member.
    stale_admin = person("boss", "admin")
    h.directory.fresh["boss"] = Member("boss", "om_boss", "Boss", "boss@example.com", "member")

    answer = h.as_(stale_admin).patch("/org/members/root", json={"role": "member"})

    assert answer.status_code == 409
    assert h.directory.changed() == []


def test_a_decision_about_a_person_reads_the_fresh_list_not_the_cache(h) -> None:
    # The cache still shows two admins; WorkOS now has one. Trusting the cache would remove the last one.
    h.directory.cached = {
        **h.directory.fresh,
        "ghost": Member("ghost", "om_ghost", "Ghost", "ghost@example.com", "admin"),
    }
    stale_admin = person("boss", "admin")
    h.directory.fresh["boss"] = Member("boss", "om_boss", "Boss", "boss@example.com", "member")

    answer = h.as_(stale_admin).patch("/org/members/root", json={"role": "member"})

    assert answer.status_code == 409
    assert ("members", ORG, True) in h.directory.calls


def test_an_admin_can_demote_another_admin_while_one_remains(h) -> None:
    h.directory.fresh["bob"] = Member("bob", "om_bob", "Bob Roy", "bob@example.com", "admin")
    assert h.as_(ROOT).patch("/org/members/bob", json={"role": "member"}).status_code == 200
    assert h.directory.fresh["bob"].role == "member"


# ── removing ─────────────────────────────────────────────────────────────────


def test_an_admin_removes_a_member_and_it_is_logged(h, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="ai_engineer_lab.api.org_routes"):
        answer = h.as_(ROOT).delete("/org/members/bob")

    assert answer.status_code == 204 and answer.content == b""
    assert h.directory.changed() == [("remove", ORG, "bob")]
    assert "bob" not in {m["user_id"] for m in h.as_(ROOT).get("/org/members").json()}
    [record] = [r for r in caplog.records if r.getMessage() == "org_member_removed"]
    assert record.fields["actor_id"] == "root"
    assert record.fields["target_user_id"] == "bob"
    assert record.fields["role_before"] == "member" and record.fields["role_after"] is None


def test_you_cannot_remove_yourself(h) -> None:
    assert h.as_(ROOT).delete("/org/members/root").status_code == 422
    assert h.directory.changed() == []


def test_the_last_administrator_cannot_be_removed(h) -> None:
    stale_admin = person("boss", "admin")
    h.directory.fresh["boss"] = Member("boss", "om_boss", "Boss", "boss@example.com", "member")
    assert h.as_(stale_admin).delete("/org/members/root").status_code == 409
    assert h.directory.changed() == []


def test_removing_reads_the_fresh_list_not_the_cache(h) -> None:
    h.directory.cached = {
        **h.directory.fresh,
        "ghost": Member("ghost", "om_ghost", "Ghost", "ghost@example.com", "admin"),
    }
    stale_admin = person("boss", "admin")
    h.directory.fresh["boss"] = Member("boss", "om_boss", "Boss", "boss@example.com", "member")

    assert h.as_(stale_admin).delete("/org/members/root").status_code == 409
    assert h.directory.changed() == []


def test_a_member_removed_between_the_list_and_the_call_is_a_404(h) -> None:
    original = h.directory.remove

    async def gone(organization_id: str, user_id: str) -> bool:
        h.directory.fresh.pop(user_id, None)
        return await original(organization_id, user_id)

    h.directory.remove = gone
    assert h.as_(ROOT).delete("/org/members/bob").status_code == 404


# ── a WorkOS failure ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("patch", "/org/members/bob", {"role": "admin"}),
        ("delete", "/org/members/bob", None),
        ("get", "/org/members", None),
    ],
)
def test_a_workos_failure_is_a_503_with_a_retry_hint_and_no_detail(h, method, path, body) -> None:
    h.directory.fail = RuntimeError("secret detail: wos_key_123")
    request = getattr(h.as_(ROOT), method)
    answer = request(path, json=body) if body is not None else request(path)
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "5"
    assert "wos_key_123" not in answer.text and "secret" not in answer.text


# ── the model the canvas draws ───────────────────────────────────────────────


def test_the_model_lists_roles_with_what_may_be_assigned_and_a_count_only(h) -> None:
    for owner in ("alice", "bob"):
        c = h.store.create_conversation(owner, "Private plans")
        h.store.mark_shared(c.id)
    h.store.create_conversation("alice", "not shared")

    body = h.as_(ROOT).get("/org/model").json()

    assert body["resource_types"] == [
        {"slug": "organization", "parent": None},
        {"slug": "conversation", "parent": "organization"},
    ]
    assert (
        {r["slug"]: r["assignable"] for r in body["roles"]}
        == {
            "member": True,
            "admin": True,
            "student": False,  # an organization role the API has no rules for
            "conversation-viewer": False,  # a resource role is given by the owner, never as an organization role
            "conversation-editor": False,
        }
    )
    editor = next(r for r in body["roles"] if r["slug"] == "conversation-editor")
    assert editor["permissions"] == ["conversation:read", "conversation:write"]
    assert body["shared_conversations"] == 2
    assert "Private plans" not in str(body) and "alice" not in str(body)


def test_a_workos_failure_reading_the_model_is_a_503(h) -> None:
    h.model.fail = RuntimeError("down")
    answer = h.as_(ROOT).get("/org/model")
    assert answer.status_code == 503 and answer.headers["Retry-After"] == "5"
