"""Who holds which role on a workspace or a collection: the operations the two sets of routes share.

Each is a thin step over ``ResourceAccess`` (authz/resource_access.py) and ``OrgDirectory``/``OrgGroups``. The routes
decide *who may call them* (``Action.PROJECT_MANAGE`` / ``Action.COLLECTION_MANAGE``); this module only does the work and
turns a WorkOS failure into a 503 with no detail.

Changing someone's access later is the same call again with another role (one role per person per resource, replaced in
one step); a role they hold through a group is changed on the group, and ending a person's own role leaves a group's
untouched.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel

from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_groups import OrgGroups
from ai_engineer_lab.api.workos_errors import call_workos
from ai_engineer_lab.authz.resource_access import ResourceAccess
from ai_engineer_lab.authz.sync import run_sync

logger = logging.getLogger(__name__)
NOT_FOUND = "Not found."


class MemberResponse(BaseModel):
    user_id: str
    name: str | None = None
    email: str | None = None
    role: str


class GroupRoleResponse(BaseModel):
    group_id: str
    name: str | None = None
    role: str


def workos(call: Any, what: str = "Access") -> Any:
    """Run a WorkOS call; a failure is a 503 with a retry hint and no detail (the log has the type)."""
    return call_workos(call, f"{what} is temporarily unavailable. Try again shortly.")


def people(directory: OrgDirectory, tenant_id: str) -> dict[str, Any]:
    """Names for the people on a list. A directory failure only costs the names."""
    try:
        return {m.user_id: m for m in run_sync(directory.members, tenant_id)}
    except Exception as exc:
        logger.warning("organization members unavailable: %s", type(exc).__name__)
        return {}


def org_groups(groups: OrgGroups, tenant_id: str) -> dict[str, Any]:
    found = workos(lambda: run_sync(groups.groups, tenant_id))
    return {g.id: g for g in found}


def list_members(
    access: ResourceAccess, directory: OrgDirectory, tenant_id: str, resource_id: str
) -> list[MemberResponse]:
    grants = workos(lambda: run_sync(access.grants, tenant_id, resource_id))
    named = people(directory, tenant_id)
    return [
        MemberResponse(
            user_id=g.user_id,
            name=named[g.user_id].name if g.user_id in named else None,
            email=named[g.user_id].email if g.user_id in named else None,
            role=g.role,
        )
        for g in grants
    ]


def set_member(
    access: ResourceAccess,
    directory: OrgDirectory,
    tenant_id: str,
    resource_id: str,
    user_id: str,
    role: str,
) -> MemberResponse:
    membership_id = workos(lambda: run_sync(directory.membership_id_for, tenant_id, user_id))
    if membership_id is None:
        raise HTTPException(422, "That person is not an active member of your organization.")
    workos(lambda: run_sync(access.assign, membership_id, resource_id, role))
    person = people(directory, tenant_id).get(user_id)
    return MemberResponse(
        user_id=user_id,
        name=person.name if person else None,
        email=person.email if person else None,
        role=role,
    )


def remove_member(access: ResourceAccess, tenant_id: str, resource_id: str, user_id: str) -> None:
    grants = workos(lambda: run_sync(access.grants, tenant_id, resource_id))
    match = next((g for g in grants if g.user_id == user_id), None)
    if match is None:
        raise HTTPException(404, NOT_FOUND)
    workos(lambda: run_sync(access.unassign, match.membership_id, resource_id))


def list_group_roles(
    access: ResourceAccess, groups: OrgGroups, tenant_id: str, resource_id: str
) -> list[GroupRoleResponse]:
    known = org_groups(groups, tenant_id)
    held = workos(lambda: run_sync(access.group_grants, list(known), resource_id))
    return [
        GroupRoleResponse(group_id=g.group_id, name=known[g.group_id].name, role=g.role)
        for g in held
    ]


def set_group_role(
    access: ResourceAccess,
    groups: OrgGroups,
    tenant_id: str,
    resource_id: str,
    group_id: str,
    role: str,
) -> GroupRoleResponse:
    group = org_groups(groups, tenant_id).get(group_id)
    if group is None:
        raise HTTPException(422, "That group does not exist in your organization.")
    workos(lambda: run_sync(access.assign_group, group_id, resource_id, role))
    return GroupRoleResponse(group_id=group_id, name=group.name, role=role)


def remove_group_role(
    access: ResourceAccess, groups: OrgGroups, tenant_id: str, resource_id: str, group_id: str
) -> None:
    if group_id not in org_groups(groups, tenant_id):
        raise HTTPException(404, NOT_FOUND)
    if workos(lambda: run_sync(access.group_role, group_id, resource_id)) is None:
        raise HTTPException(404, NOT_FOUND)
    workos(lambda: run_sync(access.unassign_group, group_id, resource_id))
