"""The platform control plane's route dependency: ``require_platform(PlatformAction.X)``.

Separate from ``require()`` on purpose: platform actions are not tenant actions, and a platform route never takes a
tenant resource. Every decision, allow or deny, is logged (platform reads are audited, not only writes), with ids and
enums only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.authz import AuthenticatedUser, AuthorizationError, DenyReason
from ai_engineer_lab.authz.platform import PlatformAction, platform_allows, platform_role_of

PLATFORM_ACTION_ATTR = "__platform_action__"

logger = logging.getLogger("ai_engineer_lab.authz")


def require_platform(action: PlatformAction) -> Callable[..., Any]:
    def dependency(
        request: Request,
        user: AuthenticatedUser = Depends(current_user),  # noqa: B008
    ) -> AuthenticatedUser:
        allowed = platform_allows(user, action)
        logger.log(
            logging.INFO if allowed else logging.WARNING,
            "platform_decision",
            extra={
                "fields": {
                    "event": "platform_decision",
                    "decision": "allow" if allowed else "deny",
                    "action": action.value,
                    "user_id": user.user_id,
                    "tenant_id": user.tenant_id,
                    "platform_role": platform_role_of(user),
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )
        if not allowed:
            raise AuthorizationError(action.value, DenyReason.ROLE_NOT_PERMITTED)
        return user

    setattr(dependency, PLATFORM_ACTION_ATTR, action)
    return dependency
