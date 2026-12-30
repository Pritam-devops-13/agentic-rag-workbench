"""The generic WorkOS resource access, for kinds with more than two roles (collections, workspaces).

The conversation kind (two roles) has its own long-standing tests in test_conversation_workos_access.py; these cover
what only the larger ladders and the hierarchy need: replacing one role of three, reading a role back from the
permissions held, creating under a parent, re-parenting, and listing what a person can read under a parent.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from workos.exceptions import ConflictException, NotFoundException

from ai_engineer_lab.authz.resource_access import (
    AGENT,
    CHANNEL,
    CHILD_PERMISSIONS,
    COLLECTION,
    CONVERSATION,
    KINDS,
    ORG_ROLE_PERMISSIONS,
    PROJECT,
    WorkOSResourceAccess,
)
from ai_engineer_lab.authz.workos_http import WorkOSHttp

pytestmark = pytest.mark.unit


def run(coro):
    return asyncio.run(coro)


def page(items: list, after: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(data=items, list_metadata=SimpleNamespace(after=after))


class FakeAuthorization:
    def __init__(self, **script) -> None:
        self.script = script
        self.calls: list[tuple] = []

    def __getattr__(self, name: str):
        async def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            outcome = self.script.get(name)
            if callable(outcome):
                outcome = outcome(*args, **kwargs)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        return call


def access(kind, http=None, **script) -> tuple[WorkOSResourceAccess, FakeAuthorization]:
    auth = FakeAuthorization(**script)
    return WorkOSResourceAccess(
        SimpleNamespace(authorization=auth), kind, timeout=0.2, http=http
    ), auth


def not_found() -> NotFoundException:
    return NotFoundException(httpx.Response(404), {"message": "not found"})


def group_sourced() -> ConflictException:
    return ConflictException(
        httpx.Response(409),
        {"message": "group-sourced", "code": "cannot_remove_group_sourced_role"},
    )


class Server:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={})

    def http(self) -> WorkOSHttp:
        return WorkOSHttp("sk_test", timeout=1.0, transport=httpx.MockTransport(self))

    def sent(self) -> dict:
        return json.loads(self.requests[-1].content or b"null")


# ── the ladders ──────────────────────────────────────────────────────────────


def test_the_kinds_name_their_workos_types_roles_and_permissions() -> None:
    assert sorted(KINDS) == ["agent", "channel", "collection", "conversation", "project"]
    assert [(r.key, r.slug, r.permission) for r in AGENT.roles] == [
        ("runner", "agent-runner", "agent:run")
    ]
    assert [(r.key, r.permission) for r in CHANNEL.roles] == [
        ("reader", "channel:read"),
        ("poster", "channel:post"),
        ("owner", "channel:manage"),
    ]
    assert [(r.key, r.slug, r.permission) for r in COLLECTION.roles] == [
        ("reader", "collection-reader", "collection:read"),
        ("contributor", "collection-contributor", "collection:write"),
        ("owner", "collection-owner", "collection:manage"),
    ]
    assert [(r.key, r.slug) for r in PROJECT.roles] == [
        ("member", "project-member"),
        ("owner", "project-owner"),
    ]
    assert [r.key for r in CONVERSATION.roles] == ["viewer", "editor"]


def test_every_workspace_role_carries_the_channel_permissions_down_and_only_the_administrator_holds_them_org_wide() -> (
    None
):
    carried = CHILD_PERMISSIONS["project"]
    # Everyone with a role on a workspace reads and asks in its channels; only an owner manages them.
    for role in ("member", "owner"):
        assert {"channel:read", "channel:post"} <= carried[role]
    assert "channel:manage" not in carried["member"]
    # Running a workspace's agents is for everyone with a role on it; nobody holds an edit permission on an agent.
    for role in ("member", "owner"):
        assert "agent:run" in carried[role]
    assert all(not p.startswith("agent:edit") for held in carried.values() for p in held)
    assert "channel:manage" in carried["owner"]
    # An administrator sees and edits everything in every workspace, so the administrator role holds the channel
    # permissions organization-wide. A member holds none: what a member reaches comes from a workspace.
    assert {"channel:read", "channel:post", "channel:manage", "agent:run"} <= ORG_ROLE_PERMISSIONS["admin"]
    assert ORG_ROLE_PERMISSIONS["member"] == frozenset()


def test_the_strongest_rung_among_the_permissions_held_is_the_role() -> None:
    assert COLLECTION.key_for_permissions({"collection:read"}) == "reader"
    assert COLLECTION.key_for_permissions({"collection:read", "collection:write"}) == "contributor"
    assert COLLECTION.key_for_permissions({"collection:manage", "collection:read"}) == "owner"
    assert COLLECTION.key_for_permissions({"documents:view"}) is None
    with pytest.raises(ValueError):
        COLLECTION.role("editor")


# ── changing a role ──────────────────────────────────────────────────────────


def test_a_role_change_adds_the_new_role_first_then_removes_each_other_role_of_the_kind() -> None:
    acc, auth = access(COLLECTION)
    run(acc.assign("om_1", "col1", "contributor"))
    assert [(c[0], c[2]["role_slug"]) for c in auth.calls] == [
        ("assign_role", "collection-contributor"),
        ("remove_role", "collection-reader"),
        ("remove_role", "collection-owner"),
    ]
    assert auth.calls[0][2]["resource_identifier"] == {
        "resource_external_id": "col1",
        "resource_type_slug": "collection",
    }


def test_removing_roles_tolerates_not_assigned_and_group_sourced_but_not_other_conflicts() -> None:
    acc, auth = access(PROJECT, remove_role=not_found())
    run(acc.unassign("om_1", "p1"))
    assert len(auth.calls) == 2  # every rung was attempted

    acc, _ = access(PROJECT, remove_role=group_sourced())
    run(
        acc.assign("om_1", "p1", "member")
    )  # a group-sourced role cannot be removed from the person: fine

    acc, _ = access(
        PROJECT, remove_role=ConflictException(httpx.Response(409), {"message": "other"})
    )
    with pytest.raises(ConflictException):
        run(acc.unassign("om_1", "p1"))


# ── reading roles back ───────────────────────────────────────────────────────


def test_grants_read_each_persons_role_from_the_permissions_they_hold() -> None:
    def memberships(*_args, **kwargs):
        who = {
            "collection:read": ["a", "b", "c", "gone"],
            "collection:write": ["b", "c"],
            "collection:manage": ["c"],
        }[kwargs["permission_slug"]]
        return page(
            [
                SimpleNamespace(
                    id=f"om_{n}",
                    user_id=f"user_{n}",
                    status="inactive" if n == "gone" else "active",
                )
                for n in who
            ]
        )

    acc, auth = access(COLLECTION, list_memberships_for_resource_by_external_id=memberships)
    found = run(acc.grants("org_1", "col1"))

    assert [(g.user_id, g.role) for g in found] == [
        ("user_a", "reader"),
        ("user_b", "contributor"),
        ("user_c", "owner"),
    ]
    assert all(
        c[2]["assignment"] == "direct" for c in auth.calls
    )  # inherited access is not a grant of this resource


def test_the_grants_of_a_resource_that_does_not_exist_are_empty() -> None:
    acc, _ = access(COLLECTION, list_memberships_for_resource_by_external_id=not_found())
    assert run(acc.grants("org_1", "nope")) == []


# ── the hierarchy ────────────────────────────────────────────────────────────


def test_a_resource_is_created_under_its_parent_or_the_organization() -> None:
    acc, auth = access(COLLECTION)
    run(acc.ensure_resource("org_1", "col1", "Payroll", parent=("project", "p1")))
    run(acc.ensure_resource("org_1", "col2", "Policies"))
    with_parent, without = auth.calls[0][2], auth.calls[1][2]
    assert with_parent["parent"] == {
        "parent_resource_type_slug": "project",
        "parent_resource_external_id": "p1",
    }
    assert with_parent["resource_type_slug"] == "collection"
    assert "parent" not in without


def test_re_parenting_names_the_new_parent_and_none_means_the_organization() -> None:
    server = Server()
    acc, _ = access(COLLECTION, http=server.http())
    run(acc.move_resource("org_1", "col1", ("project", "p2")))
    request = server.requests[-1]
    assert (request.method, request.url.raw_path.decode()) == (
        "PATCH",
        "/authorization/organizations/org_1/resources/collection/col1",
    )
    assert server.sent() == {
        "parent_resource_type_slug": "project",
        "parent_resource_external_id": "p2",
    }
    run(acc.move_resource("org_1", "col1", None))
    assert server.sent() == {
        "parent_resource_type_slug": "organization",
        "parent_resource_external_id": "org_1",
    }


def test_what_a_person_can_read_under_a_parent_is_listed_by_that_parent_and_followed_across_pages() -> (
    None
):
    def listing(membership, **kwargs):
        resources = {
            None: page(
                [SimpleNamespace(external_id="c1", resource_type_slug="collection")], after="next"
            ),
            "next": page(
                [
                    SimpleNamespace(external_id="c2", resource_type_slug="collection"),
                    SimpleNamespace(
                        external_id="p9", resource_type_slug="project"
                    ),  # another kind: left out
                ]
            ),
        }
        return resources[kwargs["after"]]

    acc, auth = access(COLLECTION, list_resources_for_membership=listing)
    ids = run(acc.readable_ids("om_1", "collection:read", ("project", "p1")))

    assert ids == ["c1", "c2"]
    assert auth.calls[0][2]["permission_slug"] == "collection:read"
    assert auth.calls[0][2]["parent_resource"] == {
        "parent_resource_type_slug": "project",
        "parent_resource_external_id": "p1",
    }


# ── groups ───────────────────────────────────────────────────────────────────


def test_a_group_role_change_is_one_call_that_adds_the_new_role_and_removes_the_others() -> None:
    server = Server()
    acc, _ = access(PROJECT, http=server.http())
    run(acc.assign_group("grp_1", "p1", "member"))
    body = server.sent()
    assert [r["role_slug"] for r in body["add"]] == ["project-member"]
    assert sorted(r["role_slug"] for r in body["remove"]) == ["project-owner"]
    assert all(r["resource_type_slug"] == "project" for r in body["add"] + body["remove"])
