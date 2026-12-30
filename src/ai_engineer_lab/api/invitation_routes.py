"""Invite people to the organization from the app, each with their own role (administrators only).

One request can invite many people, each with a role of their own ("a: admin, b: member"). It is a partial success by
design: every address gets its own result (sent, already a member, already invited, duplicate in the list, failed), so one
bad address never costs the others. WorkOS sends the email. The organization is always the caller's.

A person who accepts becomes a member with the role they were invited as and, at first, sees only what every member sees
(docs/permission_aware_rag.md): chat, and the open collections. Workspaces are given afterwards.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field, field_validator

from ai_engineer_lab.api.audit import record_audit_event
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    invitation_ledger_dependency,
    org_directory_dependency,
    org_invitations_dependency,
)
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_invitations import (
    NO_ACCOUNT_DETAIL,
    InvitationInfo,
    InvitationRefused,
    OrgInvitations,
)
from ai_engineer_lab.api.resource_members import workos
from ai_engineer_lab.api.validators import EMAIL_PATTERN
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.persistence.invitation_ledger import InvitationLedger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/org/invitations", tags=["invitations"])

MAX_BATCH = 50
_EMAIL = EMAIL_PATTERN

Invitations = Annotated[OrgInvitations, Depends(org_invitations_dependency)]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Ledger = Annotated[InvitationLedger | None, Depends(invitation_ledger_dependency)]
Admin = Annotated[AuthenticatedUser, Depends(require(Action.ORG_INVITES_MANAGE))]
InvitationId = Annotated[str, Path(pattern=r"^invitation_[A-Za-z0-9]{1,64}$")]

Status = Literal["sent", "already_member", "already_invited", "duplicate", "no_account", "failed"]
_DETAIL = {
    "sent": "Invitation sent.",
    "already_member": "Already a member of your organization.",
    "already_invited": "Already has an invitation that has not expired.",
    "duplicate": "Listed more than once; only the first was used.",
    "no_account": NO_ACCOUNT_DETAIL,
    "failed": "The invitation could not be sent. Check the address and try again.",
}


class InviteItem(BaseModel):
    email: str = Field(..., max_length=254)
    role: str

    @field_validator("email")
    @classmethod
    def _address(cls, value: str) -> str:
        clean = value.strip().lower()
        if not _EMAIL.fullmatch(clean):
            raise ValueError(f"{value.strip()[:80]!r} is not an email address")
        return clean

    @field_validator("role")
    @classmethod
    def _role(cls, value: str) -> str:
        # Only a role the app has rules for: anything else would invite someone who is then denied everything.
        if value not in ROLE_PERMISSIONS:
            raise ValueError(f"{value!r} is not a role this application can assign")
        return value


class InviteRequest(BaseModel):
    invitations: list[InviteItem] = Field(..., min_length=1, max_length=MAX_BATCH)


class InviteResult(BaseModel):
    email: str
    role: str
    status: Status
    detail: str
    invitation_id: str | None = None


class InviteResponse(BaseModel):
    results: list[InviteResult]
    sent: int


class InvitationResponse(BaseModel):
    id: str
    email: str
    role: str | None = (
        None  # None for an invitation this app did not send (made in the WorkOS dashboard)
    )
    state: Literal["pending", "expired"]
    expires_at: str
    created_at: str
    invited_by: str | None = None  # the inviter's user id


def _record_event(event: str, user: AuthenticatedUser, **fields: Any) -> None:
    record_audit_event(logger, event, tenant_id=user.tenant_id, actor_id=user.user_id, **fields)


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1]


def _invite_result(item: InviteItem, status: Status, invitation_id: str | None = None) -> InviteResult:
    return InviteResult(
        email=item.email,
        role=item.role,
        status=status,
        detail=_DETAIL[status],
        invitation_id=invitation_id,
    )


def _check_account_exists(
    item: InviteItem, invitations: OrgInvitations, actor: AuthenticatedUser
) -> Status | None:
    try:
        known = run_sync(invitations.account_exists, item.email)
    except Exception as exc:
        logger.warning("account lookup failed: %s", type(exc).__name__)
        return "failed"
    if not known:
        _record_event(
            "org_invitation_refused_no_account",
            actor,
            email_domain=_domain(item.email),
        )
        return "no_account"
    return None


def _deliver_invitation(
    item: InviteItem,
    *,
    tenant_id: str,
    inviter_id: str,
    invitations: OrgInvitations,
    ledger: InvitationLedger | None,
    event: str,
    actor: AuthenticatedUser,
) -> InviteResult:
    try:
        sent = run_sync(invitations.send, tenant_id, item.email, item.role, inviter_id)
    except InvitationRefused as exc:
        logger.info("invitation refused: %s", exc)
        return _invite_result(item, "failed")
    except Exception as exc:
        logger.warning("invitation failed: %s", type(exc).__name__)
        return _invite_result(item, "failed")
    if ledger is not None:
        try:
            ledger.record(sent.id, item.email, item.role, inviter_id)
        except Exception as exc:  # the invitation is already sent; only the role display is lost
            logger.warning("invitation ledger write failed: %s", type(exc).__name__)
    _record_event(
        event,
        actor,
        invitation_id=sent.id,
        role=item.role,
        email_domain=_domain(item.email),
        target_tenant_id=tenant_id,
    )
    return _invite_result(item, "sent", sent.id)


def send_invitations(
    items: list[InviteItem],
    *,
    tenant_id: str,
    inviter_id: str,
    invitations: OrgInvitations,
    members_now: set[str],
    ledger: InvitationLedger | None,
    new_accounts_allowed: bool,
    event: str,
    actor: AuthenticatedUser,
) -> InviteResponse:
    """Send each invitation to ``tenant_id``'s organization and report one result per entry, in the order given.

    ``new_accounts_allowed`` is the rule that only the platform supervisor may bring in a person who has no WorkOS account:
    without it, an address WorkOS does not know is ``no_account`` and nothing is sent. WorkOS being unable to say is a
    ``failed``, never a "no account" and never a send: the rule fails closed.
    """
    existing = workos(lambda: run_sync(invitations.listing, tenant_id), "Invitations")
    open_now = {i.email.lower() for i in existing if i.state == "pending"}

    results: list[InviteResult] = []
    seen: set[str] = set()
    for item in items:
        if item.email in seen:
            results.append(_invite_result(item, "duplicate"))
            continue
        seen.add(item.email)
        if item.email in members_now:
            results.append(_invite_result(item, "already_member"))
            continue
        if item.email in open_now:
            results.append(_invite_result(item, "already_invited"))
            continue
        if not new_accounts_allowed and (
            refusal := _check_account_exists(item, invitations, actor)
        ) is not None:
            results.append(_invite_result(item, refusal))
            continue
        results.append(
            _deliver_invitation(
                item,
                tenant_id=tenant_id,
                inviter_id=inviter_id,
                invitations=invitations,
                ledger=ledger,
                event=event,
                actor=actor,
            )
        )
    return InviteResponse(results=results, sent=sum(1 for r in results if r.status == "sent"))


@router.post("", response_model=InviteResponse)
def invite_people(
    body: InviteRequest,
    user: Admin,
    invitations: Invitations,
    directory: Directory,
    ledger: Ledger,
) -> InviteResponse:
    """Invite people who already have an account, each with their own role. A person with no WorkOS account yet is only
    invited by the platform supervisor: that entry is ``no_account``, and nothing is sent for it."""
    members = workos(
        lambda: run_sync(directory.members, user.tenant_id, refresh=True), "Invitations"
    )
    return send_invitations(
        body.invitations,
        tenant_id=user.tenant_id,
        inviter_id=user.user_id,
        invitations=invitations,
        members_now={m.email.lower() for m in members},
        ledger=ledger,
        new_accounts_allowed=False,
        event="org_invitation_sent",
        actor=user,
    )


def _response(info: InvitationInfo, roles: dict[str, str]) -> InvitationResponse:
    return InvitationResponse(
        id=info.id,
        email=info.email,
        role=roles.get(info.id),
        state="pending" if info.state == "pending" else "expired",
        expires_at=info.expires_at,
        created_at=info.created_at,
        invited_by=info.inviter_user_id,
    )


@router.get("", response_model=list[InvitationResponse])
def list_invitations(
    user: Admin, invitations: Invitations, ledger: Ledger
) -> list[InvitationResponse]:
    """The invitations still open, and those that expired before being accepted (so they can be resent)."""
    found = workos(lambda: run_sync(invitations.listing, user.tenant_id), "Invitations")
    open_ones = [i for i in found if i.state in ("pending", "expired")]
    roles: dict[str, str] = {}
    if ledger is not None:
        try:
            roles = ledger.roles([i.id for i in open_ones])
        except Exception as exc:
            logger.warning("invitation ledger read failed: %s", type(exc).__name__)
    return [
        _response(i, roles) for i in sorted(open_ones, key=lambda i: i.created_at, reverse=True)
    ]


@router.post("/{invitation_id}/resend", response_model=InvitationResponse)
def resend_invitation(
    invitation_id: InvitationId, user: Admin, invitations: Invitations, ledger: Ledger
) -> InvitationResponse:
    """Send the email again (and extend the invitation, if WorkOS allows it)."""

    def attempt() -> InvitationInfo | None:
        try:
            return run_sync(invitations.resend, user.tenant_id, invitation_id)  # type: ignore[no-any-return]
        except InvitationRefused:
            raise HTTPException(
                409, "That invitation can no longer be resent. Send a new one."
            ) from None

    info = workos(attempt, "Invitations")
    if info is None:
        raise HTTPException(404, "Not found.")
    _record_event("org_invitation_resent", user, invitation_id=invitation_id)
    return _response(info, ledger.roles([info.id]) if ledger is not None else {})


@router.delete("/{invitation_id}", status_code=204)
def revoke_invitation(invitation_id: InvitationId, user: Admin, invitations: Invitations) -> None:
    """Cancel an invitation: its link stops working."""
    info = workos(
        lambda: run_sync(invitations.revoke, user.tenant_id, invitation_id), "Invitations"
    )
    if info is None:
        raise HTTPException(404, "Not found.")
    _record_event("org_invitation_revoked", user, invitation_id=invitation_id)
