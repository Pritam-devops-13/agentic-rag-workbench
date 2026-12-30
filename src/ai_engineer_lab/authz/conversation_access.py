"""Who besides the owner may open a saved conversation, kept in WorkOS (docs/conversation_sharing.md).

The owner is a column in PostgreSQL and never depends on this module. Sharing is a WorkOS *resource role*: a
conversation becomes a WorkOS resource (type ``conversation``, external id = the conversation id) the first time it
is shared, and a person's organization membership is given the ``conversation-viewer`` or ``conversation-editor``
role on it. Removing the role takes the access away; WorkOS answers every check, so nothing here is cached.

The behaviour itself lives in ``authz/resource_access.py``, shared with collections and workspaces; this module is the
conversation configuration of it and keeps the names the conversation code and its tests use.
"""

from __future__ import annotations

from typing import Any

from ai_engineer_lab.authz.resource_access import (
    CONVERSATION,
    GROUP_CONCURRENCY,
    GROUP_SOURCED_ROLE,
    MAX_PAGES,
    PAGE,
    Grant,
    GroupGrant,
    ResourceAccess,
    WorkOSResourceAccess,
)
from ai_engineer_lab.authz.workos_http import WorkOSHttp

__all__ = [
    "EDITOR",
    "GROUP_CONCURRENCY",
    "GROUP_SOURCED_ROLE",
    "MAX_PAGES",
    "PAGE",
    "READ_PERMISSION",
    "RESOURCE_TYPE",
    "ROLE_SLUGS",
    "VIEWER",
    "WRITE_PERMISSION",
    "ConversationAccess",
    "Grant",
    "GroupGrant",
    "WorkOSConversationAccess",
]

RESOURCE_TYPE = CONVERSATION.type_slug
READ_PERMISSION = CONVERSATION.role("viewer").permission
WRITE_PERMISSION = CONVERSATION.role("editor").permission
VIEWER = "viewer"
EDITOR = "editor"
ROLE_SLUGS = {spec.key: spec.slug for spec in CONVERSATION.roles}

# The same surface for every kind of resource; conversations are the kind with two roles.
ConversationAccess = ResourceAccess


class WorkOSConversationAccess(WorkOSResourceAccess):
    """``ConversationAccess`` on the WorkOS ``authorization`` API (async client)."""

    def __init__(
        self, client: Any, *, timeout: float = 5.0, http: WorkOSHttp | None = None
    ) -> None:
        super().__init__(client, CONVERSATION, timeout=timeout, http=http)
