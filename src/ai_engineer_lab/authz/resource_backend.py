"""The policy backend that lets WorkOS decide what the role table cannot (docs/permission_aware_rag.md).

It wraps the role backend and changes exactly these outcomes; every other action, every unknown role and every tenant
mismatch is still the role backend's answer:

* **Conversations**: a caller who is not the owner may read or continue a shared conversation if WorkOS says their
  membership holds the matching permission on it (docs/conversation_sharing.md).
* **Workspaces and collections**: reading, editing and managing one is a role assignment on it (or on the workspace
  above it), asked of WorkOS. An *open* collection (visible to the whole organization) is readable by every member
  without asking.
* **Documents in a governed collection** (restricted, or inside a workspace): changing, deleting, publishing, purging
  and reading the history of such a document needs the matching permission on its collection, not the role table.

Rules shared by all of it:

* the owner of a conversation never asks WorkOS (the owner is a column in PostgreSQL);
* a conversation that was never shared is not looked up in WorkOS at all (``Resource.shared``);
* any WorkOS error or timeout is a denial (fail closed), logged without detail, and answered like "not yours";
* nothing is cached, so a removal is felt on the next request;
* a denial for someone who cannot even *read* the resource is "not found" (404), so its existence is not revealed;
  a denial for someone who can read it is "forbidden" (403).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from ai_engineer_lab.authz.actions import Action, ResourceType
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS, PolicyBackend, RoleBackend
from ai_engineer_lab.authz.models import (
    AuthenticatedUser,
    AuthzContext,
    Decision,
    DenyReason,
    Resource,
)
from ai_engineer_lab.authz.resource_access import (
    AGENT,
    CHANNEL,
    COLLECTION,
    CONVERSATION,
    KINDS,
    PROJECT,
    ResourceAccess,
)

logger = logging.getLogger("ai_engineer_lab.authz")

# The only conversation actions a share can unlock. Rename, delete and sharing itself stay with the owner.
SHARED_PERMISSION = {
    Action.CONVERSATION_READ: CONVERSATION.role("viewer").permission,
    Action.CONVERSATION_WRITE: CONVERSATION.role("editor").permission,
}

# Actions on a workspace or a collection: the resource type and the WorkOS permission that answers them.
RESOURCE_PERMISSION: Mapping[Action, tuple[ResourceType, str]] = {
    Action.PROJECT_READ: (ResourceType.PROJECT, PROJECT.weakest),
    Action.PROJECT_EDIT: (ResourceType.PROJECT, PROJECT.role("member").permission),
    Action.PROJECT_MANAGE: (ResourceType.PROJECT, PROJECT.role("owner").permission),
    Action.COLLECTION_READ: (ResourceType.COLLECTION, COLLECTION.role("reader").permission),
    Action.COLLECTION_WRITE: (ResourceType.COLLECTION, COLLECTION.role("contributor").permission),
    Action.COLLECTION_MANAGE: (ResourceType.COLLECTION, COLLECTION.role("owner").permission),
    Action.CHANNEL_READ: (ResourceType.CHANNEL, CHANNEL.role("reader").permission),
    Action.CHANNEL_ASK: (ResourceType.CHANNEL, CHANNEL.role("poster").permission),
    Action.CHANNEL_MANAGE: (ResourceType.CHANNEL, CHANNEL.role("owner").permission),
    Action.AGENT_USE: (ResourceType.AGENT, AGENT.role("runner").permission),
}

# Document actions that, for a document in a governed collection, are the collection's permission instead.
# ``DOCUMENT_DELETE`` is deliberately not here: deleting a document is an administrator's action wherever it lives, so a
# collection's contributors do not get it and the role table answers (admin only). See ``ADMIN_ONLY_DOCUMENT_ACTIONS``.
DOCUMENT_PERMISSION: Mapping[Action, str] = {
    Action.DOCUMENT_UPDATE: COLLECTION.role("contributor").permission,
    Action.DOCUMENT_PUBLISH: COLLECTION.role("owner").permission,
    Action.DOCUMENT_PURGE: COLLECTION.role("owner").permission,
    Action.DOCUMENT_HISTORY_READ: COLLECTION.role("reader").permission,
}
# Document actions only an administrator may take, in a governed collection too: the role table decides, and the collection is
# consulted only to avoid telling someone who cannot even see a restricted collection that a document exists in it.
ADMIN_ONLY_DOCUMENT_ACTIONS = frozenset({Action.DOCUMENT_DELETE})
# The ones that only read: in an open collection they follow the role table, like reading always did.
READ_ONLY_ACTIONS = frozenset(
    {Action.COLLECTION_READ, Action.DOCUMENT_HISTORY_READ, Action.CHANNEL_READ, Action.AGENT_USE}
)


class ResourceBackend:
    def __init__(
        self,
        accesses: Mapping[ResourceType, ResourceAccess],
        roles: PolicyBackend | None = None,
    ) -> None:
        self._access = dict(accesses)
        self._roles: PolicyBackend = roles or RoleBackend()

    async def check(
        self,
        user: AuthenticatedUser,
        action: Action,
        resource: Resource | None,
        context: AuthzContext,
    ) -> Decision:
        if resource is not None and action in RESOURCE_PERMISSION:
            return await self._on_resource(user, action, resource, context)
        if resource is not None and resource.via_collection and action in ADMIN_ONLY_DOCUMENT_ACTIONS:
            return await self._admin_only_on_document(user, action, resource, context)
        if resource is not None and resource.via_collection and action in DOCUMENT_PERMISSION:
            return await self._on_document(user, action, resource, context)
        return await self._check_role_or_conversation(user, action, resource, context)

    # ── workspaces and collections ───────────────────────────────────────────

    async def _on_resource(
        self, user: AuthenticatedUser, action: Action, resource: Resource, context: AuthzContext
    ) -> Decision:
        type_, permission = RESOURCE_PERMISSION[action]
        if action is Action.COLLECTION_READ and resource.collection_open:
            # Open to the organization: readable by any role permitted to read documents (blocks future narrower roles).
            grants = ROLE_PERMISSIONS.get(user.role)
            if grants is None:
                return Decision(False, DenyReason.UNKNOWN_ROLE)
            if Action.DOCUMENT_READ in grants:
                return Decision(True)
            return Decision(False, DenyReason.ROLE_NOT_PERMITTED)
        access = self._access.get(type_)
        if access is None or not resource.shared:
            # No WorkOS (local development), or an object that has no WorkOS resource (the default collection):
            # the role table decides.
            return await self._roles.check(user, action, resource, context)
        return await self._ask(
            user, access, resource.id, permission, action, resource.collection_open
        )

    async def _on_document(
        self, user: AuthenticatedUser, action: Action, resource: Resource, context: AuthzContext
    ) -> Decision:
        access = self._access.get(ResourceType.COLLECTION)
        if access is None or (action in READ_ONLY_ACTIONS and resource.collection_open):
            return await self._roles.check(user, action, resource, context)
        if not resource.via_collection:
            return Decision(False, DenyReason.BACKEND_ERROR)
        return await self._ask(
            user,
            access,
            resource.via_collection,
            DOCUMENT_PERMISSION[action],
            action,
            resource.collection_open,
        )

    async def _admin_only_on_document(
        self, user: AuthenticatedUser, action: Action, resource: Resource, context: AuthzContext
    ) -> Decision:
        """The role table decides (administrators only). A refused person who cannot read the document's restricted
        collection is told it does not exist, as for every other action on such a document, not that it is forbidden."""
        decision = await self._roles.check(user, action, resource, context)
        if decision.allowed or decision.reason is not DenyReason.ROLE_NOT_PERMITTED:
            return decision
        access = self._access.get(ResourceType.COLLECTION)
        if access is None or resource.collection_open:
            return decision
        if not resource.via_collection:
            return Decision(False, DenyReason.NOT_OWNER)
        try:
            if user.membership_id and await access.check(
                user.membership_id, resource.via_collection, COLLECTION.weakest
            ):
                return decision
        except Exception as exc:
            logger.warning("access check failed: %s", type(exc).__name__)
        return Decision(False, DenyReason.NOT_OWNER)

    async def _ask(
        self,
        user: AuthenticatedUser,
        access: ResourceAccess,
        resource_id: str,
        permission: str,
        action: Action,
        readable_by_all: bool,
    ) -> Decision:
        if not user.membership_id:
            return Decision(False, DenyReason.NOT_OWNER)
        try:
            if await access.check(user.membership_id, resource_id, permission):
                return Decision(True)
            if action in READ_ONLY_ACTIONS or action is Action.PROJECT_READ:
                return Decision(False, DenyReason.NOT_OWNER)
            if readable_by_all:
                return Decision(False, DenyReason.ROLE_NOT_PERMITTED)
            # Can the person at least see it? Then say "forbidden"; if not, it does not exist as far as they know.
            kind = KINDS.get(_type_of(action))
            if kind is None:
                return Decision(False, DenyReason.BACKEND_ERROR)
            if await access.check(user.membership_id, resource_id, kind.weakest):
                return Decision(False, DenyReason.ROLE_NOT_PERMITTED)
            return Decision(False, DenyReason.NOT_OWNER)
        except Exception as exc:
            logger.warning("access check failed: %s", type(exc).__name__)
            return Decision(False, DenyReason.NOT_OWNER)

    # ── role fallback & shared conversations ─────────────────────────────────

    async def _check_role_or_conversation(
        self,
        user: AuthenticatedUser,
        action: Action,
        resource: Resource | None,
        context: AuthzContext,
    ) -> Decision:
        decision = await self._roles.check(user, action, resource, context)
        permission = SHARED_PERMISSION.get(action)
        access = self._access.get(ResourceType.CONVERSATION)
        if (
            decision.allowed
            or access is None
            or permission is None
            or decision.reason is not DenyReason.NOT_OWNER
            or resource is None
            or not resource.shared
            or not user.membership_id
        ):
            return decision
        try:
            allowed = await access.check(user.membership_id, resource.id, permission)
        except Exception as exc:
            # Denied, and answered like any other conversation that is not yours: during an outage a guest must not be
            # able to tell a shared conversation from one that does not exist. The log says what failed.
            logger.warning("conversation share check failed: %s", type(exc).__name__)
            return decision
        return Decision(True) if allowed else decision

    async def grant(self, resource: Resource, subject_id: str, relation: str) -> None:
        await self._roles.grant(resource, subject_id, relation)

    async def revoke(self, resource: Resource, subject_id: str | None) -> None:
        await self._roles.revoke(resource, subject_id)

    async def filter_authorized(
        self,
        user: AuthenticatedUser,
        action: Action,
        resources: Sequence[Resource],
        context: AuthzContext,
    ) -> list[Resource]:
        return [r for r in resources if (await self.check(user, action, r, context)).allowed]


def _type_of(action: Action) -> str:
    return RESOURCE_PERMISSION[action][0].value if action in RESOURCE_PERMISSION else "collection"
