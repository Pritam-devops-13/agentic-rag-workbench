"""The policy backend that adds *sharing* to saved conversations (docs/conversation_sharing.md).

This is the ``ResourceBackend`` (authz/resource_backend.py) with only the conversation kind connected: it wraps the
role backend and changes exactly one outcome, namely that a caller who is not the owner may read or continue a
conversation if WorkOS says their membership holds the matching permission on it. Kept as its own name because it is
what a deployment with sharing but without workspaces installs.
"""

from __future__ import annotations

from ai_engineer_lab.authz.actions import ResourceType
from ai_engineer_lab.authz.backend import PolicyBackend
from ai_engineer_lab.authz.conversation_access import ConversationAccess
from ai_engineer_lab.authz.resource_backend import SHARED_PERMISSION, ResourceBackend

__all__ = ["SHARED_PERMISSION", "ConversationBackend"]


class ConversationBackend(ResourceBackend):
    def __init__(self, access: ConversationAccess, roles: PolicyBackend | None = None) -> None:
        super().__init__({ResourceType.CONVERSATION: access}, roles)
