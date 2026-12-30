"""What WorkOS decides about workspaces, collections and the documents in governed collections.

A fake access answers from a table of (membership, resource) -> permissions held, so each test says who holds what.
"""

from __future__ import annotations

import asyncio

import pytest

from ai_engineer_lab.authz import Action, AuthenticatedUser, Resource, ResourceType
from ai_engineer_lab.authz.models import AuthzContext, DenyReason
from ai_engineer_lab.authz.resource_backend import ResourceBackend

pytestmark = pytest.mark.unit

ORG = "org_1"


def run(coro):
    return asyncio.run(coro)


class Access:
    def __init__(self, held: dict[tuple[str, str], set[str]] | None = None) -> None:
        self.held = held or {}
        self.asked: list[tuple[str, str, str]] = []
        self.fail: Exception | None = None

    async def check(self, membership_id: str, resource_id: str, permission: str) -> bool:
        self.asked.append((membership_id, resource_id, permission))
        if self.fail:
            raise self.fail
        return permission in self.held.get((membership_id, resource_id), set())


def person(
    role: str = "member", user: str = "u1", membership: str | None = "om_1"
) -> AuthenticatedUser:
    return AuthenticatedUser(user, ORG, role, membership_id=membership)


def decide(backend, user, action, resource=None):
    return run(backend.check(user, action, resource, AuthzContext()))


def collection(cid: str = "c1", *, open: bool = False) -> Resource:
    return Resource(ResourceType.COLLECTION, cid, ORG, shared=True, collection_open=open)


def project(pid: str = "p1") -> Resource:
    return Resource(ResourceType.PROJECT, pid, ORG, shared=True)


def document(via: str | None = "c1", *, open: bool = False, owner: str = "u1") -> Resource:
    return Resource(
        ResourceType.DOCUMENT, "d1", ORG, owner, via_collection=via, collection_open=open
    )


def backend(access: Access) -> ResourceBackend:
    return ResourceBackend({ResourceType.COLLECTION: access, ResourceType.PROJECT: access})


# ── workspaces and collections ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("held", "action", "allowed"),
    [
        ({"project:read"}, Action.PROJECT_READ, True),
        ({"project:read"}, Action.PROJECT_EDIT, False),
        ({"project:read", "project:edit"}, Action.PROJECT_EDIT, True),
        ({"project:read", "project:edit"}, Action.PROJECT_MANAGE, False),
        ({"project:manage"}, Action.PROJECT_MANAGE, True),
    ],
)
def test_a_workspace_action_is_the_permission_held_on_it(held, action, allowed) -> None:
    access = Access({("om_1", "p1"): held})
    assert decide(backend(access), person(), action, project()).allowed is allowed


def test_a_denial_is_forbidden_for_someone_who_can_see_it_and_not_found_for_someone_who_cannot() -> (
    None
):
    can_see = Access({("om_1", "c1"): {"collection:read"}})
    d = decide(backend(can_see), person(), Action.COLLECTION_WRITE, collection())
    assert (d.allowed, d.reason) == (False, DenyReason.ROLE_NOT_PERMITTED)  # 403

    cannot = Access()
    d = decide(backend(cannot), person(), Action.COLLECTION_WRITE, collection())
    assert (d.allowed, d.reason) == (
        False,
        DenyReason.NOT_OWNER,
    )  # 404: it does not exist as far as they know
    d = decide(backend(cannot), person(), Action.COLLECTION_READ, collection())
    assert d.reason is DenyReason.NOT_OWNER


def test_the_role_table_is_not_consulted_for_an_existing_collection_even_for_an_administrator() -> (
    None
):
    nothing = Access()
    assert not decide(
        backend(nothing), person("admin"), Action.COLLECTION_READ, collection()
    ).allowed
    granted = Access({("om_1", "c1"): {"collection:manage"}})
    assert decide(backend(granted), person("admin"), Action.COLLECTION_MANAGE, collection()).allowed


def test_an_open_collection_is_readable_by_every_member_without_asking_workos() -> None:
    access = Access()
    d = decide(backend(access), person("member"), Action.COLLECTION_READ, collection(open=True))
    assert d.allowed and access.asked == []
    # ... but a person with a role the app does not know still gets nothing
    assert not decide(
        backend(access), person("student"), Action.COLLECTION_READ, collection(open=True)
    ).allowed


def test_changing_an_open_collection_still_needs_a_role_on_it() -> None:
    access = Access()
    d = decide(backend(access), person(), Action.COLLECTION_WRITE, collection(open=True))
    assert (d.allowed, d.reason) == (
        False,
        DenyReason.ROLE_NOT_PERMITTED,
    )  # everyone can read it, so: forbidden
    access.held[("om_1", "c1")] = {"collection:write"}
    assert decide(backend(access), person(), Action.COLLECTION_WRITE, collection(open=True)).allowed


# ── documents in a governed collection ───────────────────────────────────────


@pytest.mark.parametrize(
    ("held", "action", "allowed"),
    [
        ({"collection:read", "collection:write"}, Action.DOCUMENT_UPDATE, True),
        # Even a contributor does not delete: that is an administrator's action (see test below).
        ({"collection:read", "collection:write"}, Action.DOCUMENT_DELETE, False),
        ({"collection:read", "collection:write", "collection:manage"}, Action.DOCUMENT_DELETE, False),
        ({"collection:read", "collection:write"}, Action.DOCUMENT_PUBLISH, False),
        ({"collection:read", "collection:write", "collection:manage"}, Action.DOCUMENT_PURGE, True),
        ({"collection:read"}, Action.DOCUMENT_UPDATE, False),
        ({"collection:read"}, Action.DOCUMENT_HISTORY_READ, True),
        (set(), Action.DOCUMENT_HISTORY_READ, False),
    ],
)
def test_a_document_in_a_governed_collection_follows_the_collections_permissions(
    held, action, allowed
) -> None:
    access = Access({("om_1", "c1"): held})
    assert decide(backend(access), person(), action, document()).allowed is allowed


def test_only_an_administrator_deletes_a_document_whatever_the_collection_says() -> None:
    nothing_held = Access()
    assert decide(backend(nothing_held), person("admin"), Action.DOCUMENT_DELETE, document()).allowed
    assert nothing_held.asked == []  # the role table decided; WorkOS was not asked
    owner = Access({("om_1", "c1"): {"collection:read", "collection:write", "collection:manage"}})
    assert not decide(backend(owner), person("member", user="u1"), Action.DOCUMENT_DELETE, document(owner="u1")).allowed


def test_someone_who_cannot_see_a_restricted_collection_is_not_told_its_document_exists() -> None:
    delete = Action.DOCUMENT_DELETE
    nothing = backend(Access())
    assert decide(nothing, person("member"), delete, document()).reason is DenyReason.NOT_OWNER
    reader = backend(Access({("om_1", "c1"): {"collection:read"}}))
    assert decide(reader, person("member"), delete, document()).reason is DenyReason.ROLE_NOT_PERMITTED
    # Open to the organization: everyone can see it, so a refusal says what it is.
    assert decide(nothing, person("member"), delete, document(open=True)).reason is DenyReason.ROLE_NOT_PERMITTED


def test_a_failing_access_check_still_refuses_and_conceals() -> None:
    access = Access()
    access.fail = RuntimeError("down")
    decision = decide(backend(access), person("member"), Action.DOCUMENT_DELETE, document())
    assert not decision.allowed and decision.reason is DenyReason.NOT_OWNER


def test_the_documents_owner_has_no_special_right_in_a_governed_collection() -> None:
    # By the role table a member may update their own documents; in a governed collection only the collection decides.
    access = Access({("om_1", "c1"): {"collection:read"}})
    assert not decide(
        backend(access), person(user="u1"), Action.DOCUMENT_UPDATE, document(owner="u1")
    ).allowed


def test_an_administrator_with_manage_but_no_write_can_publish_but_not_change_documents() -> None:
    access = Access({("om_1", "c1"): {"collection:manage"}})
    admin = person("admin")
    assert decide(backend(access), admin, Action.DOCUMENT_PUBLISH, document()).allowed
    assert not decide(backend(access), admin, Action.DOCUMENT_UPDATE, document()).allowed


def test_reading_the_history_in_an_open_collection_follows_the_role_table() -> None:
    access = Access()
    assert decide(
        backend(access), person("member"), Action.DOCUMENT_HISTORY_READ, document(open=True)
    ).allowed
    assert access.asked == []
    # changing it does not: an open collection inside a workspace is still written only by the workspace's people
    assert not decide(
        backend(access),
        person("member"),
        Action.DOCUMENT_UPDATE,
        document(open=True, owner="other"),
    ).allowed


def test_a_document_that_is_not_in_a_governed_collection_follows_the_role_table() -> None:
    access = Access()
    own = decide(
        backend(access), person("member"), Action.DOCUMENT_UPDATE, document(via=None, owner="u1")
    )
    other = decide(
        backend(access), person("member"), Action.DOCUMENT_UPDATE, document(via=None, owner="u2")
    )
    assert own.allowed and not other.allowed and access.asked == []


# ── failing closed ───────────────────────────────────────────────────────────


def test_a_workos_error_is_a_denial_that_looks_like_not_found() -> None:
    access = Access({("om_1", "c1"): {"collection:read"}})
    access.fail = TimeoutError()
    for action, resource in (
        (Action.COLLECTION_READ, collection()),
        (Action.DOCUMENT_UPDATE, document()),
        (Action.PROJECT_MANAGE, project()),
    ):
        d = decide(backend(access), person(), action, resource)
        assert (d.allowed, d.reason) == (False, DenyReason.NOT_OWNER)


def test_a_caller_without_a_membership_id_is_denied() -> None:
    access = Access({("om_1", "c1"): {"collection:read"}})
    assert not decide(
        backend(access), person(membership=None), Action.COLLECTION_READ, collection()
    ).allowed
    assert access.asked == []


def test_with_no_workos_connected_the_role_table_decides() -> None:
    bare = ResourceBackend({})
    assert decide(bare, person("admin"), Action.COLLECTION_MANAGE, collection()).allowed
    assert not decide(bare, person("member"), Action.COLLECTION_MANAGE, collection()).allowed
    assert not decide(
        bare, person("member"), Action.COLLECTION_READ, collection()
    ).allowed  # no way in without WorkOS
    assert decide(bare, person("member"), Action.COLLECTION_READ, collection(open=True)).allowed


def test_creating_one_is_the_role_tables_decision_and_never_asks_workos() -> None:
    access = Access()
    assert decide(backend(access), person("admin"), Action.PROJECT_CREATE).allowed
    assert not decide(backend(access), person("member"), Action.COLLECTION_CREATE).allowed
    assert access.asked == []


def test_the_default_collection_has_no_workos_resource_so_the_role_table_decides() -> None:
    access = Access()
    general = Resource(ResourceType.COLLECTION, "general", ORG, shared=False, collection_open=True)
    assert decide(backend(access), person("admin"), Action.COLLECTION_MANAGE, general).allowed
    assert not decide(backend(access), person("member"), Action.COLLECTION_MANAGE, general).allowed
    assert access.asked == []
