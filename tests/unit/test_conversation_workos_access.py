"""The WorkOS-facing adapters, against a fake client that answers the way the SDK does."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from sharing_fakes import FakeAccess
from workos.exceptions import ConflictException, NotFoundException

from ai_engineer_lab.api.access_model import WorkOSAccessModel
from ai_engineer_lab.api.org_directory import WorkOSOrgDirectory
from ai_engineer_lab.authz.conversation_access import (
    EDITOR,
    ROLE_SLUGS,
    VIEWER,
    WorkOSConversationAccess,
)
from ai_engineer_lab.authz.conversation_cleanup import reconcile

pytestmark = pytest.mark.unit

CID = "c" * 32


def not_found() -> NotFoundException:
    return NotFoundException(httpx.Response(404), {"message": "not found"})


def conflict() -> ConflictException:
    return ConflictException(httpx.Response(409), {"message": "exists"})


def page(items: list, after: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(data=items, list_metadata=SimpleNamespace(after=after))


class FakeAuthorization:
    """Records calls; ``script`` maps a method name to a value or an exception to raise."""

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


def access_for(**script) -> tuple[WorkOSConversationAccess, FakeAuthorization]:
    auth = FakeAuthorization(**script)
    return WorkOSConversationAccess(SimpleNamespace(authorization=auth), timeout=0.2), auth


def run(coro):
    return asyncio.run(coro)


def test_check_is_true_only_for_an_explicit_authorized_answer() -> None:
    yes, _ = access_for(check=SimpleNamespace(authorized=True))
    no, _ = access_for(check=SimpleNamespace(authorized=False))
    odd, _ = access_for(check=SimpleNamespace(authorized="yes"))
    assert run(yes.check("om_1", CID, "conversation:read")) is True
    assert run(no.check("om_1", CID, "conversation:read")) is False
    assert run(odd.check("om_1", CID, "conversation:read")) is False


def test_check_names_the_resource_by_its_conversation_id() -> None:
    access, auth = access_for(check=SimpleNamespace(authorized=True))
    run(access.check("om_1", CID, "conversation:write"))
    _, args, kwargs = auth.calls[0]
    assert args == ("om_1",)
    assert kwargs["permission_slug"] == "conversation:write"
    assert kwargs["resource"] == {"resource_external_id": CID, "resource_type_slug": "conversation"}


def test_a_resource_that_does_not_exist_means_no_access_but_other_errors_surface() -> None:
    gone, _ = access_for(check=not_found())
    assert run(gone.check("om_1", CID, "conversation:read")) is False
    broken, _ = access_for(check=RuntimeError("500"))
    with pytest.raises(RuntimeError):
        run(broken.check("om_1", CID, "conversation:read"))


def test_a_slow_workos_times_out_instead_of_hanging() -> None:
    async def slow(*_a, **_k):
        await asyncio.sleep(5)

    access = WorkOSConversationAccess(
        SimpleNamespace(authorization=SimpleNamespace(check=slow)), timeout=0.05
    )
    with pytest.raises(asyncio.TimeoutError):
        run(access.check("om_1", CID, "conversation:read"))


def test_creating_a_resource_twice_is_fine() -> None:
    access, auth = access_for(create_resource=conflict())
    run(access.ensure_resource("org_1", CID, "Fees"))
    assert (
        auth.calls[0][2]["external_id"] == CID
        and auth.calls[0][2]["resource_type_slug"] == "conversation"
    )


def test_a_role_change_adds_the_new_role_before_removing_the_old_one() -> None:
    access, auth = access_for()
    run(access.assign("om_1", CID, EDITOR))
    assert [(c[0], c[2]["role_slug"]) for c in auth.calls] == [
        ("assign_role", ROLE_SLUGS[EDITOR]),
        ("remove_role", ROLE_SLUGS[VIEWER]),
    ]


def test_removing_a_role_that_is_not_there_is_not_an_error() -> None:
    access, auth = access_for(remove_role=not_found())
    run(access.unassign("om_1", CID))
    assert [c[2]["role_slug"] for c in auth.calls] == [ROLE_SLUGS[VIEWER], ROLE_SLUGS[EDITOR]]


def group_sourced() -> ConflictException:
    """What WorkOS Staging answers when a role is removed from someone who holds it through a group."""
    return ConflictException(
        httpx.Response(409),
        {
            "message": "Cannot remove group-sourced role from organization membership. Remove the user from the group instead.",
            "code": "cannot_remove_group_sourced_role",
        },
    )


def test_a_role_held_only_through_a_group_is_not_an_error_to_remove() -> None:
    # A person in a group that holds the editor role is given the viewer role directly: the old role cannot be removed
    # from them, and that must not fail the share (seen on Staging, scripts/verify_workos_authz.py step 14).
    access, auth = access_for(remove_role=group_sourced())
    run(access.assign("om_1", CID, VIEWER))
    assert [c[0] for c in auth.calls] == ["assign_role", "remove_role"]
    run(access.unassign("om_1", CID))  # and unsharing them directly, while the group still holds a role, is fine


def test_any_other_conflict_when_removing_a_role_still_surfaces() -> None:
    access, _ = access_for(remove_role=conflict())  # a 409 without that code
    with pytest.raises(ConflictException):
        run(access.unassign("om_1", CID))


def membership(membership_id: str, user_id: str, status: str = "active") -> SimpleNamespace:
    return SimpleNamespace(
        id=membership_id, user_id=user_id, status=status, organization_id="org_1"
    )


def test_grants_mark_who_can_write_and_skip_inactive_memberships() -> None:
    def listed(*_a, permission_slug, **_k):
        return page(
            [
                membership("om_a", "u_a"),
                membership("om_b", "u_b"),
                membership("om_c", "u_c", "inactive"),
            ]
            if permission_slug == "conversation:read"
            else [membership("om_b", "u_b")]
        )

    access, _ = access_for(list_memberships_for_resource_by_external_id=listed)
    grants = run(access.grants("org_1", CID))
    assert [(g.user_id, g.role) for g in grants] == [("u_a", VIEWER), ("u_b", EDITOR)]


def test_grants_of_a_conversation_with_no_resource_are_empty() -> None:
    access, _ = access_for(list_memberships_for_resource_by_external_id=not_found())
    assert run(access.grants("org_1", CID)) == []


def test_lists_follow_their_cursor_to_the_last_page() -> None:
    resources = [SimpleNamespace(external_id=x) for x in ("a", "b")]
    answers = iter([page(resources[:1], after="p2"), page(resources[1:], after=None)])
    access, auth = access_for(list_resources=lambda **_k: next(answers))
    assert run(access.resource_ids("org_1")) == ["a", "b"]
    assert [c[2].get("after") for c in auth.calls] == [None, "p2"]


def test_shared_with_keeps_only_conversation_resources() -> None:
    def assignment(slug: str, external: str) -> SimpleNamespace:
        return SimpleNamespace(
            resource=SimpleNamespace(resource_type_slug=slug, external_id=external)
        )

    access, _ = access_for(
        list_role_assignments=page([assignment("conversation", CID), assignment("project", "p1")])
    )
    assert run(access.shared_with("om_1")) == [CID]


def test_deleting_a_resource_that_is_already_gone_is_fine_and_cascades() -> None:
    access, auth = access_for(delete_resource_by_external_id=not_found())
    run(access.delete_resource("org_1", CID))
    assert auth.calls[0][2]["cascade_delete"] is True


# ── the people directory ─────────────────────────────────────────────────────


class FakeUserManagement:
    def __init__(self) -> None:
        self.calls = 0

    async def list_organization_memberships(self, **kwargs):
        self.calls += 1
        if "user_id" in kwargs:
            wanted = kwargs["user_id"]
            return page([membership("om_x", wanted)] if wanted == "u_a" else [])
        role = SimpleNamespace(slug="admin")
        return page(
            [
                SimpleNamespace(id="om_a", user_id="u_a", role=role),
                SimpleNamespace(id="om_z", user_id="u_z", role=role),
            ]
        )

    async def list_users(self, **_kwargs):
        return page(
            [
                SimpleNamespace(
                    id="u_a", first_name="Ada", last_name="Lovelace", email="ada@example.com"
                )
            ]
        )


def directory() -> tuple[WorkOSOrgDirectory, FakeUserManagement]:
    users = FakeUserManagement()
    return WorkOSOrgDirectory(SimpleNamespace(user_management=users), timeout=0.2), users


def test_the_directory_lists_active_members_with_names_and_drops_those_without_a_user_record() -> (
    None
):
    people, _ = directory()
    found = run(people.members("org_1"))
    assert [(m.user_id, m.name, m.email, m.role) for m in found] == [
        ("u_a", "Ada Lovelace", "ada@example.com", "admin")
    ]


def test_the_directory_is_cached_but_the_membership_lookup_is_not() -> None:
    people, users = directory()
    run(people.members("org_1"))
    first = users.calls
    run(people.members("org_1"))
    assert users.calls == first
    assert run(people.membership_id_for("org_1", "u_a")) == "om_x"
    assert run(people.membership_id_for("org_1", "u_a")) == "om_x"
    assert users.calls == first + 2
    assert run(people.membership_id_for("org_1", "u_nobody")) is None


class ManagingUserManagement(FakeUserManagement):
    def __init__(self, fail: Exception | None = None) -> None:
        super().__init__()
        self.fail = fail
        self.changes: list[tuple] = []

    async def update_organization_membership(self, **kwargs):
        self.changes.append(("update", kwargs))
        if self.fail:
            raise self.fail

    async def delete_organization_membership(self, membership_id):
        self.changes.append(("delete", membership_id))
        if self.fail:
            raise self.fail


def managing(fail: Exception | None = None) -> tuple[WorkOSOrgDirectory, ManagingUserManagement]:
    users = ManagingUserManagement(fail)
    return WorkOSOrgDirectory(SimpleNamespace(user_management=users), timeout=0.2), users


def test_set_role_updates_the_membership_of_that_user_and_drops_the_cache() -> None:
    people, users = managing()
    run(people.members("org_1"))
    calls = users.calls
    assert run(people.set_role("org_1", "u_a", "admin")) is True
    assert users.changes == [
        ("update", {"organization_membership_id": "om_x", "role_slug": "admin"})
    ]
    run(people.members("org_1"))
    assert users.calls > calls + 1  # the list was read again, not served from the cache


def test_set_role_and_remove_do_nothing_for_someone_who_is_not_a_member() -> None:
    people, users = managing()
    assert run(people.set_role("org_1", "u_nobody", "admin")) is False
    assert run(people.remove("org_1", "u_nobody")) is False
    assert users.changes == []


def test_remove_deletes_that_membership_and_drops_the_cache() -> None:
    people, users = managing()
    run(people.members("org_1"))
    assert run(people.remove("org_1", "u_a")) is True
    assert users.changes == [("delete", "om_x")]
    calls = users.calls
    run(people.members("org_1"))
    assert users.calls > calls


def test_the_cache_is_dropped_even_when_the_change_fails() -> None:
    # A timeout does not say whether WorkOS applied it, so the next read must go to WorkOS.
    people, users = managing(fail=TimeoutError())
    run(people.members("org_1"))
    with pytest.raises(TimeoutError):
        run(people.remove("org_1", "u_a"))
    calls = users.calls
    run(people.members("org_1"))
    assert users.calls > calls


def test_members_can_skip_the_cache() -> None:
    people, users = managing()
    run(people.members("org_1"))
    first = users.calls
    run(people.members("org_1"))
    assert users.calls == first
    run(people.members("org_1", refresh=True))
    assert users.calls > first


def test_the_access_model_maps_environment_roles_and_puts_organization_roles_first() -> None:
    def role(slug: str, scope: str, *permissions: str) -> SimpleNamespace:
        return SimpleNamespace(
            slug=slug, name=slug.title(), resource_type_slug=scope, permissions=list(permissions)
        )

    model = WorkOSAccessModel(
        SimpleNamespace(
            authorization=FakeAuthorization(
                list_environment_roles=SimpleNamespace(
                    data=[
                        role(
                            "conversation-editor",
                            "conversation",
                            "conversation:write",
                            "conversation:read",
                        ),
                        role("member", "organization", "documents:view"),
                        role("admin", "organization"),
                    ]
                )
            )
        ),
        timeout=0.2,
    )
    found = run(model.roles())
    assert [(r.slug, r.resource_type) for r in found] == [
        ("admin", "organization"),
        ("member", "organization"),
        ("conversation-editor", "conversation"),
    ]
    assert found[2].permissions == ("conversation:read", "conversation:write")


# ── cleanup of leftovers ─────────────────────────────────────────────────────


def test_reconcile_reports_both_directions_and_only_removes_when_asked() -> None:
    access = FakeAccess()
    access.resources.update({"kept", "leftover"})
    report = run(reconcile(access, "org_1", {"kept", "lost"}))
    assert (report.leftover, report.missing, report.removed) == (["leftover"], ["lost"], [])
    assert "leftover" in access.resources

    applied = run(reconcile(access, "org_1", {"kept", "lost"}, apply=True))
    assert (
        applied.removed == ["leftover"]
        and "leftover" not in access.resources
        and "kept" in access.resources
    )


def test_reconcile_clears_a_leftover_resources_group_roles_when_it_has_the_groups() -> None:
    from sharing_fakes import FakeGroups

    access, groups = FakeAccess(), FakeGroups()
    finance = groups.add_group("org_1", "Finance")
    access.resources.add("leftover")
    access.group_roles["leftover"] = {finance.id: "viewer"}

    run(reconcile(access, "org_1", set(), apply=True, groups=groups))

    assert "leftover" not in access.resources
    assert access.group_roles["leftover"] == {}
