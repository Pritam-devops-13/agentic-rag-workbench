"""Find (and remove) what deleting a shared conversation left behind in WorkOS (docs/conversation_sharing.md).

Deleting a conversation removes its row first and its WorkOS resource second, and a retention purge does not touch
WorkOS at all. A leftover resource is harmless (the row is gone, so nobody can open it) but it is clutter, and it holds
role assignments. This compares what PostgreSQL says is shared with what WorkOS holds, in both directions:

* ``leftover``: a WorkOS resource whose conversation no longer exists as shared. Removed when ``apply`` is true.
* ``missing``: a conversation marked shared whose WorkOS resource is gone. Only reported: its shares are lost and the
  owner has to share it again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from ai_engineer_lab.authz.conversation_access import ConversationAccess


class _HasId(Protocol):
    id: str


class GroupDirectory(Protocol):
    async def groups(self, organization_id: str) -> Sequence[_HasId]: ...


@dataclass(frozen=True)
class Reconciliation:
    leftover: list[str]
    missing: list[str]
    removed: list[str]


async def remove_shared_resource(
    access: ConversationAccess,
    groups: GroupDirectory | None,
    organization_id: str,
    resource_id: str,
) -> None:
    """Take every share off a resource (a conversation, a collection, a workspace), then delete its WorkOS resource.

    Deleting the resource (``cascade_delete``) clears the roles of people but leaves a *group's* role assignment behind:
    it stays on the group, still listed, and shows up in every member's "shared with me" (found on Staging,
    ``scripts/verify_workos_authz.py`` step 18). So the groups that hold a role on it are cleared first. WorkOS cannot say
    which groups those are, so every group of the organization is asked (at most ``MAX_GROUPS``). If that fails the
    resource is *not* deleted, so the leftover stays findable by ``reconcile``."""
    if groups is not None:
        known = [group.id for group in await groups.groups(organization_id)]
        for grant in await access.group_grants(known, resource_id):
            await access.unassign_group(grant.group_id, resource_id)
    await access.delete_resource(organization_id, resource_id)


# The name the conversation code and its tests use.
remove_shared_conversation = remove_shared_resource


async def reconcile(
    access: ConversationAccess,
    organization_id: str,
    shared_in_database: set[str],
    *,
    apply: bool = False,
    groups: GroupDirectory | None = None,
) -> Reconciliation:
    held = set(await access.resource_ids(organization_id))
    leftover = sorted(held - shared_in_database)
    missing = sorted(shared_in_database - held)
    removed: list[str] = []
    if apply:
        for conversation_id in leftover:
            await remove_shared_conversation(access, groups, organization_id, conversation_id)
            removed.append(conversation_id)
    return Reconciliation(leftover=leftover, missing=missing, removed=removed)
