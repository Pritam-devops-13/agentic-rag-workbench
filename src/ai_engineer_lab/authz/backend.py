"""Policy backends: the one thing that changes when RBAC becomes FGA.

``authorize()`` owns the invariants that must hold for *every* backend
(unknown action, resource type, tenant boundary, fail-closed). A backend only
answers "is this user allowed this action on this resource?" — today from a
role matrix (``RoleBackend``), later from WorkOS FGA relationship checks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol

from ai_engineer_lab.authz.actions import Action
from ai_engineer_lab.authz.models import (
    AuthenticatedUser,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
)


class PolicyBackend(Protocol):
    async def check(
        self,
        user: AuthenticatedUser,
        action: Action,
        resource: Resource | None,
        context: AuthzContext,
    ) -> Decision: ...

    async def grant(self, resource: Resource, subject_id: str, relation: str) -> None:
        """Record that ``subject_id`` holds ``relation`` on ``resource``.

        No-op for role-based policy; FGA writes a relationship tuple.
        """
        ...

    async def revoke(self, resource: Resource, subject_id: str | None) -> None:
        """Remove ``subject_id``'s relationships on ``resource`` (all subjects if None)."""
        ...

    async def filter_authorized(
        self,
        user: AuthenticatedUser,
        action: Action,
        resources: Sequence[Resource],
        context: AuthzContext,
    ) -> list[Resource]:
        """Return the subset of ``resources`` the user may act on.

        Exists so list and retrieval filtering can be written against the seam
        today; an FGA backend can answer it with a single list-objects call.
        """
        ...


class Scope(StrEnum):
    ANY = "any"  # any resource within the caller's tenant
    OWN = "own"  # only resources whose owner is the caller


def _freeze(
    matrix: Mapping[str, Mapping[Action, Scope]],
) -> Mapping[str, Mapping[Action, Scope]]:
    return MappingProxyType({role: MappingProxyType(dict(perms)) for role, perms in matrix.items()})


# WorkOS role slug -> action -> scope. A role missing from this table, or an
# action missing from a role's entry, is denied.
ROLE_PERMISSIONS: Mapping[str, Mapping[Action, Scope]] = _freeze(
    {
        "admin": {
            Action.CHAT_CREATE: Scope.ANY,
            Action.AGENT_RUN: Scope.ANY,
            Action.AGENT_READ: Scope.ANY,
            Action.AGENT_MANAGE: Scope.ANY,
            Action.AGENT_USE: Scope.ANY,
            Action.PROMPT_RUN: Scope.ANY,
            Action.PROMPT_READ: Scope.ANY,
            Action.PROMPT_MANAGE: Scope.ANY,
            Action.TOOL_WEB_SEARCH: Scope.ANY,
            Action.DOCUMENT_UPLOAD: Scope.ANY,
            Action.DOCUMENT_READ: Scope.ANY,
            Action.DOCUMENT_QUERY: Scope.ANY,
            Action.DOCUMENT_DELETE: Scope.ANY,
            Action.DOCUMENT_UPDATE: Scope.ANY,
            Action.DOCUMENT_PUBLISH: Scope.ANY,
            Action.DOCUMENT_HISTORY_READ: Scope.ANY,
            Action.DOCUMENT_PURGE: Scope.ANY,
            Action.CONVERSATION_CREATE: Scope.ANY,
            Action.CONVERSATION_LIST: Scope.ANY,
            Action.CONVERSATION_READ: Scope.OWN,
            Action.CONVERSATION_WRITE: Scope.OWN,
            Action.CONVERSATION_DELETE: Scope.ANY,
            Action.CONVERSATION_ERASE_MINE: Scope.ANY,
            Action.CONVERSATION_RENAME: Scope.OWN,
            Action.CONVERSATION_SHARE: Scope.OWN,
            Action.ORG_MEMBERS_READ: Scope.ANY,
            Action.ORG_MEMBERS_MANAGE: Scope.ANY,
            Action.ORG_MODEL_READ: Scope.ANY,
            Action.ORG_GROUPS_READ: Scope.ANY,
            Action.ORG_GROUPS_MANAGE: Scope.ANY,
            Action.ORG_ACCESS_READ: Scope.ANY,
            Action.ORG_INVITES_MANAGE: Scope.ANY,
            Action.ORG_USAGE_READ: Scope.ANY,
            Action.ORG_BUDGET_MANAGE: Scope.ANY,
            Action.ACCESS_REQUEST_MINE: Scope.ANY,
            Action.ACCESS_REQUEST_DECIDE: Scope.ANY,
            # Creating a workspace or a collection is an administrator's decision. The rest is WorkOS's (the
            # ResourceBackend asks it); with no WorkOS (local development) the administrator may do everything.
            Action.PROJECT_CREATE: Scope.ANY,
            Action.PROJECT_LIST: Scope.ANY,
            Action.PROJECT_READ: Scope.ANY,
            Action.PROJECT_EDIT: Scope.ANY,
            Action.PROJECT_MANAGE: Scope.ANY,
            Action.PROJECT_MEMBERS_MANAGE: Scope.ANY,
            Action.COLLECTION_CREATE: Scope.ANY,
            Action.COLLECTION_LIST: Scope.ANY,
            Action.COLLECTION_READ: Scope.ANY,
            Action.COLLECTION_WRITE: Scope.ANY,
            Action.COLLECTION_MANAGE: Scope.ANY,
            Action.CHANNEL_LIST: Scope.ANY,
            Action.CHANNEL_READ: Scope.ANY,
            Action.CHANNEL_ASK: Scope.ANY,
            Action.CHANNEL_MANAGE: Scope.ANY,
            Action.JOB_CREATE: Scope.ANY,
            Action.JOB_LIST: Scope.ANY,
            Action.JOB_READ: Scope.ANY,
            Action.JOB_CANCEL: Scope.ANY,
            Action.JOB_REPLAY: Scope.ANY,
            Action.EVAL_RUN: Scope.ANY,
            Action.EVAL_FEEDBACK: Scope.ANY,
            Action.EVAL_DATASET_SYNC: Scope.ANY,
            # Budget keys carry no tenant, so admins read only their own until
            # a same-tenant user lookup exists.
            Action.BUDGET_READ: Scope.OWN,
            Action.HITL_PROPOSE: Scope.ANY,
            # An administrator can *see* every thread of the organization but decides only their own: approving
            # someone else's action, or rewinding their history, is not an administrator's to do.
            Action.HITL_APPROVE: Scope.OWN,
            Action.HITL_REWIND: Scope.OWN,
            Action.HITL_READ: Scope.ANY,
            Action.HITL_DELETE: Scope.OWN,
            Action.HITL_LIST: Scope.ANY,
            Action.HITL_LIST_ALL: Scope.ANY,
            Action.SLO_READ: Scope.ANY,
        },
        "member": {
            Action.CHAT_CREATE: Scope.ANY,
            Action.AGENT_RUN: Scope.ANY,
            Action.AGENT_READ: Scope.ANY,
            Action.PROMPT_RUN: Scope.ANY,
            Action.PROMPT_READ: Scope.ANY,
            Action.TOOL_WEB_SEARCH: Scope.ANY,
            Action.DOCUMENT_UPLOAD: Scope.ANY,
            Action.DOCUMENT_READ: Scope.ANY,
            Action.DOCUMENT_QUERY: Scope.ANY,
            # Taking a document out of search is an administrator's decision, not its uploader's: a member can add a
            # new version of their own document (below) but cannot make it vanish for everyone else.
            Action.DOCUMENT_UPDATE: Scope.OWN,
            Action.DOCUMENT_HISTORY_READ: Scope.ANY,
            Action.CONVERSATION_CREATE: Scope.ANY,
            Action.CONVERSATION_LIST: Scope.ANY,
            Action.CONVERSATION_READ: Scope.OWN,
            Action.CONVERSATION_WRITE: Scope.OWN,
            Action.CONVERSATION_DELETE: Scope.OWN,
            Action.CONVERSATION_ERASE_MINE: Scope.ANY,
            Action.CONVERSATION_RENAME: Scope.OWN,
            Action.CONVERSATION_SHARE: Scope.OWN,
            Action.ORG_MEMBERS_READ: Scope.ANY,
            Action.ORG_GROUPS_READ: Scope.ANY,
            Action.ACCESS_REQUEST_MINE: Scope.ANY,
            # The lists are filtered to what WorkOS says the person may see; everything else on a workspace or a
            # collection is a role assignment there, which is the ResourceBackend's question, not the role table's.
            Action.PROJECT_LIST: Scope.ANY,
            Action.COLLECTION_LIST: Scope.ANY,
            Action.CHANNEL_LIST: Scope.ANY,
            Action.JOB_CREATE: Scope.ANY,
            Action.JOB_LIST: Scope.ANY,
            Action.JOB_READ: Scope.OWN,
            Action.JOB_CANCEL: Scope.OWN,
            Action.EVAL_FEEDBACK: Scope.ANY,
            Action.BUDGET_READ: Scope.OWN,
            Action.HITL_PROPOSE: Scope.ANY,
            Action.HITL_APPROVE: Scope.OWN,
            Action.HITL_REWIND: Scope.OWN,  # continue one's own thread from an earlier point
            Action.HITL_READ: Scope.OWN,
            Action.HITL_DELETE: Scope.OWN,
            Action.HITL_LIST: Scope.ANY,
        },
    }
)


class RoleBackend(PolicyBackend):
    """RBAC from the WorkOS organization-membership role slug."""

    async def check(
        self,
        user: AuthenticatedUser,
        action: Action,
        resource: Resource | None,
        context: AuthzContext,
    ) -> Decision:
        grants = ROLE_PERMISSIONS.get(user.role)
        if grants is None:
            return Decision(False, DenyReason.UNKNOWN_ROLE)
        scope = grants.get(action)
        if scope is None:
            return Decision(False, DenyReason.ROLE_NOT_PERMITTED)
        if scope is Scope.OWN:
            if resource is None:
                return Decision(False, DenyReason.RESOURCE_REQUIRED)
            if resource.owner_id != user.user_id:
                return Decision(False, DenyReason.NOT_OWNER)
        return Decision(True)

    async def grant(self, resource: Resource, subject_id: str, relation: str) -> None:
        return None

    async def revoke(self, resource: Resource, subject_id: str | None) -> None:
        return None

    async def filter_authorized(
        self,
        user: AuthenticatedUser,
        action: Action,
        resources: Sequence[Resource],
        context: AuthzContext,
    ) -> list[Resource]:
        return [r for r in resources if (await self.check(user, action, r, context)).allowed]
