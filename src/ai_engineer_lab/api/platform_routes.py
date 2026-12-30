"""The platform control plane (docs/platform_operator.md): what the people who run the platform may do.

Everything here needs a platform session (signed in under ``PLATFORM_ORG_ID``) and a listed supervisor
(``PLATFORM_SUPERVISORS``); a customer organization's administrator is refused with 403, and a supervisor is refused
every tenant route by the authorization seam. More screens (organizations, usage, limits) are added here, each with its
own ``PlatformAction``.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction, platform_permissions, platform_role_of
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.switches import MAX_REASON_CHARS, WEB_SEARCH, set_switch, switch_state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

Supervisor = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.ACCESS))]


class PlatformMeResponse(BaseModel):
    user_id: str
    email: str | None
    role: str | None
    permissions: list[str]


@router.get("/me", response_model=PlatformMeResponse)
async def platform_me(user: Supervisor) -> PlatformMeResponse:
    """Who the caller is on the platform and what they may do there."""
    return PlatformMeResponse(
        user_id=user.user_id,
        email=user.email,
        role=platform_role_of(user),
        permissions=platform_permissions(user),
    )


class SwitchView(BaseModel):
    """One run-time switch: whether it is off, who set it and why, and the setting it is read together with."""

    name: str
    off: bool
    reason: str
    by: str
    at: str
    # The environment setting (WEB_SEARCH_ENABLED). The feature is in effect only when this is on and the switch is not off.
    setting_enabled: bool
    in_effect: bool


class SwitchBody(BaseModel):
    off: bool
    reason: str = Field(default="", max_length=MAX_REASON_CHARS)

    @model_validator(mode="after")
    def _a_reason_for_switching_off(self) -> SwitchBody:
        if self.off and not self.reason.strip():
            raise ValueError("say why it is being switched off: the reason is shown to the next supervisor and logged")
        return self


def _web_search_view() -> SwitchView:
    settings = get_settings()
    state = switch_state(WEB_SEARCH, settings)
    return SwitchView(
        name=WEB_SEARCH,
        off=state.off,
        reason=state.reason,
        by=state.by,
        at=state.at,
        setting_enabled=settings.web_search_enabled,
        in_effect=settings.web_search_enabled and not state.off,
    )


@router.get("/switches", response_model=dict[str, SwitchView])
def platform_switches(user: Supervisor) -> dict[str, SwitchView]:
    """The run-time switches and their state (read by every replica within a few seconds)."""
    return {WEB_SEARCH: _web_search_view()}


@router.put("/switches/web-search", response_model=SwitchView)
def set_web_search_switch(
    body: SwitchBody,
    user: Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.SWITCHES_WRITE))],
) -> SwitchView:
    """Switch web search off for everyone (chat and agents), or back on. Takes effect on this replica at once and on the others within
    seconds; a search already running finishes. Who, when and why are kept with the switch and logged."""
    try:
        set_switch(WEB_SEARCH, off=body.off, reason=body.reason, by=user.user_id)
    except Exception as exc:
        # A switch that did not take is told as that: the operator must not believe a feature is off when it is not.
        logger.exception("could not save the web search switch (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="The switch could not be saved, so nothing changed. Try again."
        ) from exc
    return _web_search_view()
