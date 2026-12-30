"""The platform supervisor invites a person to an organization, including one who has no WorkOS account yet.

An organization's own administrator can only invite people who already have an account (api/invitation_routes.py): a person
who is new to the platform arrives through here. The supervisor chooses the organization and the role (including the
organization's first administrator) and WorkOS sends the invitation.

This is deliberately narrow. It sends an invitation and reports what happened, and that is all: the supervisor still reads no
member list, chat, document or agent of the organization, and cannot resend or revoke (the organization's administrators see
every pending invitation, including these, and can). Every invitation is logged as ``platform_invitation_sent`` with who sent
it, to which organization, in which role and the address's domain (never the address), and every request is a
``platform_decision`` like any platform route.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ai_engineer_lab.api.dependencies import (
    org_invitations_dependency,
    org_names_dependency,
    settings_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.invitation_routes import InviteRequest, InviteResponse, send_invitations
from ai_engineer_lab.api.org_invitations import OrgInvitations
from ai_engineer_lab.api.platform_common import TenantId, known_organization
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.api.resource_members import workos
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.invitation_ledger import (
    InvitationLedger,
    postgres_invitation_ledger,
)
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

Inviter = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.INVITES_WRITE))]


@router.post("/organizations/{tenant_id}/invitations", response_model=InviteResponse)
def invite_to_organization(
    tenant_id: TenantId,
    body: InviteRequest,
    request: Request,
    user: Inviter,
    invitations: Annotated[OrgInvitations, Depends(org_invitations_dependency)],
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> InviteResponse:
    """Invite people to ``tenant_id``, each with a role of their own. One result per address, in the order given."""
    known_organization(
        tenant_id, user, usage, names
    )  # a 404 for an organization that does not exist
    directory = getattr(request.app.state, "org_directory", None)
    if directory is None:
        raise HTTPException(503, "Invitations need WorkOS authentication.")
    members = workos(lambda: run_sync(directory.members, tenant_id, refresh=True), "Invitations")

    manager = postgres_invitation_ledger(tenant_id, settings)
    ledger: InvitationLedger | None
    try:
        ledger = manager.__enter__()
    except Exception as exc:  # only the role shown next to a pending invitation is lost
        logger.warning("invitation ledger unavailable: %s", type(exc).__name__)
        ledger, manager = None, None  # type: ignore[assignment]
    try:
        return send_invitations(
            body.invitations,
            tenant_id=tenant_id,
            inviter_id=user.user_id,
            invitations=invitations,
            members_now={m.email.lower() for m in members},
            ledger=ledger,
            new_accounts_allowed=True,
            event="platform_invitation_sent",
            actor=user,
        )
    finally:
        if manager is not None:
            manager.__exit__(None, None, None)
