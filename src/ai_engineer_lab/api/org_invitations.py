"""Invitations to the caller's own organization, sent through WorkOS (docs/access_admin.md).

WorkOS sends the email and keeps the invitation (state, expiry). Everything here is scoped to one organization by what
the caller passes in: an invitation that belongs to another organization is "not found", so an id from elsewhere can never
be revoked or resent from here. The invitation's token and its acceptance link are never returned: whoever holds the link
can join with the invited role.

``OrgInvitations`` is the small surface the routes use, so tests (and a different provider) can stand in for WorkOS.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from workos.exceptions import BadRequestException, ConflictException, NotFoundException

MAX_PAGES = 10
PAGE = 100
EXPIRES_IN_DAYS = 7


# What an administrator is told when the person has no WorkOS account yet. Only the platform supervisor brings in a person who
# is new to the platform, so the message points there and never says more than that.
NO_ACCOUNT_DETAIL = "This person has no account yet. Ask the platform supervisor to invite them."


class InvitationRefused(Exception):
    """WorkOS refused to send this invitation (for example the person already belongs to the organization)."""


@dataclass(frozen=True)
class InvitationInfo:
    id: str
    email: str
    state: str  # pending | expired | accepted | revoked
    expires_at: str
    created_at: str
    inviter_user_id: str | None = None


class OrgInvitations(Protocol):
    async def send(
        self, organization_id: str, email: str, role: str, inviter_user_id: str
    ) -> InvitationInfo:
        """Send the invitation. Raises ``InvitationRefused`` when WorkOS will not (already a member, bad address...)."""
        ...

    async def account_exists(self, email: str) -> bool:
        """Whether a person with this address already has an account in WorkOS (in any organization). Raises when WorkOS
        cannot say: the caller must treat that as "do not invite", never as "no account"."""
        ...

    async def listing(self, organization_id: str) -> list[InvitationInfo]:
        """The organization's invitations, newest first (every state)."""
        ...

    async def revoke(self, organization_id: str, invitation_id: str) -> InvitationInfo | None:
        """None when the organization has no such invitation."""
        ...

    async def resend(self, organization_id: str, invitation_id: str) -> InvitationInfo | None:
        """None when the organization has no such invitation."""
        ...


def _info(invitation: Any) -> InvitationInfo:
    return InvitationInfo(
        id=invitation.id,
        email=invitation.email,
        state=str(invitation.state),
        expires_at=invitation.expires_at,
        created_at=invitation.created_at,
        inviter_user_id=getattr(invitation, "inviter_user_id", None),
    )


class WorkOSOrgInvitations:
    def __init__(self, client: Any, *, timeout: float = 5.0) -> None:
        self._users = client.user_management
        self._timeout = timeout

    async def _run(self, call: Any) -> Any:
        return await asyncio.wait_for(call, self._timeout)

    async def send(
        self, organization_id: str, email: str, role: str, inviter_user_id: str
    ) -> InvitationInfo:
        try:
            sent = await self._run(
                self._users.send_invitation(
                    email=email,
                    organization_id=organization_id,
                    expires_in_days=EXPIRES_IN_DAYS,
                    inviter_user_id=inviter_user_id,
                    role_slug=role,
                )
            )
        except (BadRequestException, ConflictException) as exc:
            raise InvitationRefused(type(exc).__name__) from None
        return _info(sent)

    async def account_exists(self, email: str) -> bool:
        page = await self._run(self._users.list_users(email=email, limit=1))
        return any(getattr(user, "email", "").lower() == email.lower() for user in page.data)

    async def listing(self, organization_id: str) -> list[InvitationInfo]:
        found: list[InvitationInfo] = []
        after: str | None = None
        for _ in range(MAX_PAGES):
            page = await self._run(
                self._users.list_invitations(
                    organization_id=organization_id, limit=PAGE, after=after
                )
            )
            found.extend(_info(i) for i in page.data if i.organization_id == organization_id)
            after = page.list_metadata.after
            if not after:
                break
        return found

    async def _owned(self, organization_id: str, invitation_id: str) -> bool:
        try:
            found = await self._run(self._users.get_invitation(invitation_id))
        except NotFoundException:
            return False
        return bool(found.organization_id == organization_id)

    async def revoke(self, organization_id: str, invitation_id: str) -> InvitationInfo | None:
        if not await self._owned(organization_id, invitation_id):
            return None
        try:
            return _info(await self._run(self._users.revoke_invitation(invitation_id)))
        except NotFoundException:
            return None

    async def resend(self, organization_id: str, invitation_id: str) -> InvitationInfo | None:
        if not await self._owned(organization_id, invitation_id):
            return None
        try:
            return _info(await self._run(self._users.resend_invitation(invitation_id)))
        except NotFoundException:
            return None
        except (BadRequestException, ConflictException) as exc:
            raise InvitationRefused(type(exc).__name__) from None
