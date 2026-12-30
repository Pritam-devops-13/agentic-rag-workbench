"""Requests a workspace owner makes of an administrator (docs/access_requests.md).

An owner cannot add or remove people or create an agent: they ask, with a reason. An administrator approves or rejects.
Everything is enforced here, not in the screens:

* submitting is ``PROJECT_MANAGE`` on that workspace (WorkOS says who is an owner of it; an administrator also passes);
* listing one's own is open to everyone and returns only their own rows;
* seeing all, approving and rejecting are ``ACCESS_REQUEST_DECIDE`` (administrators only).

Approving carries the request out at once:

* ``add_member``: a person already in the organization gets the member role in the workspace; someone who is not is sent an
  invitation (as an organization member) and the workspace role is applied when they first sign in (``apply_pending_grants``);
* ``remove_member``: the person's own role in the workspace is ended (a role held through a group is not touched);
* ``create_agent`` / ``delete_agent``: nothing is built or deleted; the request tells the administrator what to do, and
  the administrator does it in the agents screen.

A decision whose effect could not be carried out (WorkOS unavailable) is put back to pending so it can be tried again.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.audit import record_audit_event
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import project_resource
from ai_engineer_lab.api.dependencies import (
    access_request_store_dependency,
    invitation_ledger_dependency,
    org_directory_dependency,
    org_invitations_dependency,
    project_access_dependency,
    tenant_document_store_dependency,
)
from ai_engineer_lab.api.org_directory import OrgDirectory
from ai_engineer_lab.api.org_invitations import NO_ACCOUNT_DETAIL, InvitationRefused, OrgInvitations
from ai_engineer_lab.api.validators import EMAIL_PATTERN, ID_PATTERN
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.resource_access import ResourceAccess
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence.access_requests import (
    AccessRequest,
    AccessRequestStore,
    DuplicateRequest,
    RequestNotPending,
    postgres_access_requests,
)
from ai_engineer_lab.persistence.invitation_ledger import InvitationLedger
from ai_engineer_lab.rag.tenant_store import ProjectNotFound, TenantPgVectorStore

logger = logging.getLogger(__name__)

router = APIRouter(tags=["access-requests"])

# The role an owner can ask for, and the role approval gives: the plain member of a workspace. Owners of a workspace are
# made by an administrator directly, never through a request.
MEMBER_ROLE = "member"
ORG_MEMBER_ROLE = "member"
ALREADY_DECIDED = "That request was already decided."

_EMAIL = EMAIL_PATTERN

Requests = Annotated[AccessRequestStore, Depends(access_request_store_dependency)]
Store = Annotated[TenantPgVectorStore, Depends(tenant_document_store_dependency)]
Access = Annotated[ResourceAccess, Depends(project_access_dependency)]
Directory = Annotated[OrgDirectory, Depends(org_directory_dependency)]
Invitations = Annotated[OrgInvitations, Depends(org_invitations_dependency)]
Ledger = Annotated[InvitationLedger | None, Depends(invitation_ledger_dependency)]
Owner = Annotated[
    AuthenticatedUser, Depends(require(Action.PROJECT_MANAGE, resource=project_resource))
]
Mine = Annotated[AuthenticatedUser, Depends(require(Action.ACCESS_REQUEST_MINE))]
Admin = Annotated[AuthenticatedUser, Depends(require(Action.ACCESS_REQUEST_DECIDE))]
ProjectId = Annotated[str, Path(pattern=ID_PATTERN)]
RequestId = Annotated[str, Path(pattern=r"^req_[0-9a-f]{16}$")]


class SubmitRequest(BaseModel):
    kind: Literal["add_member", "remove_member", "create_agent", "delete_agent"]
    reason: str = Field(..., min_length=5, max_length=1000)
    subject_email: str | None = Field(default=None, max_length=254)
    subject_name: str | None = Field(default=None, max_length=120)
    subject_user_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{1,64}$")
    agent_name: str | None = Field(default=None, min_length=2, max_length=80)
    agent_purpose: str | None = Field(default=None, min_length=10, max_length=1000)

    @field_validator("reason", "agent_purpose", "subject_name", "agent_name")
    @classmethod
    def _trim(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @field_validator("subject_email")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip().lower()
        if not _EMAIL.fullmatch(clean):
            raise ValueError("that is not an email address")
        return clean

    @model_validator(mode="after")
    def _complete(self) -> SubmitRequest:
        allowed: dict[str, set[str]] = {
            "add_member": {"subject_email", "subject_name"},
            "remove_member": {"subject_user_id", "subject_name"},
            "create_agent": {"agent_name", "agent_purpose"},
            "delete_agent": {"agent_name"},
        }
        optional_fields = ("subject_email", "subject_name", "subject_user_id", "agent_name", "agent_purpose")
        extra = [f for f in optional_fields if f not in allowed[self.kind] and getattr(self, f) is not None]
        if extra:
            raise ValueError(f"Unexpected field(s) for {self.kind}: {', '.join(extra)}.")
        if self.kind == "add_member" and not self.subject_email:
            raise ValueError("Say who to add: an email address is required.")
        if self.kind == "remove_member" and not self.subject_user_id:
            raise ValueError("Say who to remove.")
        if self.kind == "create_agent" and not (self.agent_name and self.agent_purpose):
            raise ValueError("An agent request needs a name and what the agent should do.")
        if self.kind == "delete_agent" and not self.agent_name:
            raise ValueError("Say which agent to delete.")
        return self


class DecisionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class RequestResponse(BaseModel):
    id: str
    kind: str
    status: str
    project_id: str
    project_name: str | None = None
    requester_id: str
    requester_name: str | None = None
    requester_email: str | None = None
    subject_email: str | None = None
    subject_user_id: str | None = None
    subject_name: str | None = None
    agent_name: str | None = None
    agent_purpose: str | None = None
    reason: str
    created_at: datetime
    decided_by: str | None = None
    decided_by_name: str | None = None
    decided_at: datetime | None = None
    decision_note: str | None = None
    outcome: str | None = None  # granted | invited | removed | agent_to_build | agent_to_delete
    waiting_for_sign_in: bool = False
    fulfilled_agent: str | None = (
        None  # the agent an administrator built or deleted for this request
    )
    fulfilled_at: datetime | None = None


def _record(event: str, user: AuthenticatedUser, request_id: str, **fields: Any) -> None:
    record_audit_event(
        logger,
        event,
        tenant_id=user.tenant_id,
        actor_id=user.user_id,
        request_id=request_id,
        **fields,
    )


def _names(store: TenantPgVectorStore) -> dict[str, str]:
    try:
        return {p.project_id: p.name for p in store.list_projects()}
    except Exception as exc:
        logger.warning("workspace names unavailable: %s", type(exc).__name__)
        return {}


def _response(r: AccessRequest, names: dict[str, str]) -> RequestResponse:
    return RequestResponse(
        id=r.id,
        kind=r.kind,
        status=r.status,
        project_id=r.project_id,
        project_name=names.get(r.project_id),
        requester_id=r.requester_id,
        requester_name=r.requester_name,
        requester_email=r.requester_email,
        subject_email=r.subject_email,
        subject_user_id=r.subject_user_id,
        subject_name=r.subject_name,
        agent_name=r.agent_name,
        agent_purpose=r.agent_purpose,
        reason=r.reason,
        created_at=r.created_at,
        decided_by=r.decided_by,
        decided_by_name=r.decided_by_name,
        decided_at=r.decided_at,
        decision_note=r.decision_note,
        outcome=r.outcome,
        waiting_for_sign_in=r.outcome == "invited" and r.applied_at is None,
        fulfilled_agent=r.fulfilled_agent,
        fulfilled_at=r.fulfilled_at,
    )


# ── an owner asks ────────────────────────────────────────────────────────────


def _prepare_add_member_subject(
    body: SubmitRequest,
    people: dict[str, Any],
    access: ResourceAccess,
    tenant_id: str,
    project_id: str,
) -> str | None:
    assert body.subject_email is not None
    known = next((p for p in people.values() if p.email.lower() == body.subject_email), None)
    if known is None:
        return body.subject_name
    held = members.workos(lambda: run_sync(access.grants, tenant_id, project_id))
    if any(g.user_id == known.user_id for g in held):
        raise HTTPException(409, "That person already has a role in this workspace.")
    return known.name or body.subject_name


def _prepare_remove_member_subject(
    body: SubmitRequest,
    people: dict[str, Any],
    access: ResourceAccess,
    tenant_id: str,
    project_id: str,
) -> tuple[SubmitRequest, str | None]:
    held = members.workos(lambda: run_sync(access.grants, tenant_id, project_id))
    target = next((g for g in held if g.user_id == body.subject_user_id), None)
    if target is None:
        raise HTTPException(
            422, "That person does not hold a role of their own in this workspace."
        )
    if target.role == "owner":
        raise HTTPException(
            422, "Owners are not removed by request. Ask an administrator directly."
        )
    found = people.get(target.user_id)
    subject_name = (found.name if found else None) or body.subject_name
    updated = body.model_copy(update={"subject_email": found.email if found else None})
    return updated, subject_name


def _prepare_request_subject(
    body: SubmitRequest,
    people: dict[str, Any],
    access: ResourceAccess,
    tenant_id: str,
    project_id: str,
) -> tuple[SubmitRequest, str | None]:
    if body.kind == "add_member":
        return body, _prepare_add_member_subject(body, people, access, tenant_id, project_id)
    if body.kind == "remove_member":
        return _prepare_remove_member_subject(body, people, access, tenant_id, project_id)
    return body, body.subject_name


@router.post(
    "/projects/{project_id}/access-requests", response_model=RequestResponse, status_code=201
)
def submit_request(
    project_id: ProjectId,
    body: SubmitRequest,
    user: Owner,
    requests: Requests,
    store: Store,
    access: Access,
    directory: Directory,
) -> RequestResponse:
    """Ask an administrator to add a person, remove a person, or create an agent, with a reason."""
    people = members.people(directory, user.tenant_id)
    me = people.get(user.user_id)
    body, subject_name = _prepare_request_subject(body, people, access, user.tenant_id, project_id)

    try:
        created = requests.create(
            kind=body.kind,
            project_id=project_id,
            requester_id=user.user_id,
            requester_email=user.email,
            requester_name=me.name if me else None,
            reason=body.reason,
            subject_email=body.subject_email,
            subject_user_id=body.subject_user_id,
            subject_name=subject_name,
            agent_name=body.agent_name,
            agent_purpose=body.agent_purpose,
        )
    except DuplicateRequest:
        raise HTTPException(
            409, "The same request is already waiting for an administrator."
        ) from None
    _record("access_request_submitted", user, created.id, kind=created.kind, project_id=project_id)
    return _response(created, _names(store))


@router.get("/access-requests/mine", response_model=list[RequestResponse])
def my_requests(user: Mine, requests: Requests, store: Store) -> list[RequestResponse]:
    """The caller's own requests and where each stands, newest first."""
    names = _names(store)
    return [_response(r, names) for r in requests.list_for_requester(user.user_id)]


# ── an administrator decides ─────────────────────────────────────────────────


@router.get("/access-requests", response_model=list[RequestResponse])
def all_requests(
    user: Admin,
    requests: Requests,
    store: Store,
    status: Annotated[Literal["pending", "approved", "rejected"] | None, Query()] = None,
) -> list[RequestResponse]:
    names = _names(store)
    return [_response(r, names) for r in requests.list_all(status)]


def _person(directory: OrgDirectory, user: AuthenticatedUser) -> str | None:
    found = members.people(directory, user.tenant_id).get(user.user_id)
    return found.name if found else None


@router.post("/access-requests/{request_id}/approve", response_model=RequestResponse)
def approve_request(
    request_id: RequestId,
    user: Admin,
    requests: Requests,
    store: Store,
    access: Access,
    directory: Directory,
    invitations: Invitations,
    ledger: Ledger,
    body: DecisionRequest | None = None,
) -> RequestResponse:
    """Approve and carry out the request. Someone else's decision made first is a 409."""
    note = body.note if body else None
    pending = requests.get(request_id)
    if pending is None:
        raise HTTPException(404, "Not found.")
    if pending.status != "pending":
        raise HTTPException(409, ALREADY_DECIDED)
    if pending.kind in ("add_member", "remove_member"):
        try:
            store.get_project(pending.project_id)
        except ProjectNotFound:
            raise HTTPException(
                409, "That workspace no longer exists. Reject the request."
            ) from None
    try:
        decided = requests.decide(
            request_id,
            status="approved",
            decided_by=user.user_id,
            decided_by_name=_person(directory, user),
            note=note,
        )
    except RequestNotPending:
        raise HTTPException(409, ALREADY_DECIDED) from None
    try:
        outcome, invitation_id, applied = _carry_out(
            decided, user, access, directory, invitations, ledger
        )
        requests.record_outcome(request_id, outcome, invitation_id=invitation_id, applied=applied)
    except Exception:
        requests.reopen(request_id)
        raise
    _record("access_request_approved", user, request_id, kind=decided.kind, outcome=outcome)
    final = requests.get(request_id)
    assert final is not None
    return _response(final, _names(store))


@router.post("/access-requests/{request_id}/reject", response_model=RequestResponse)
def reject_request(
    request_id: RequestId,
    user: Admin,
    requests: Requests,
    store: Store,
    directory: Directory,
    body: DecisionRequest | None = None,
) -> RequestResponse:
    """Reject it. No access changes; the requester sees the decision and the note."""
    try:
        decided = requests.decide(
            request_id,
            status="rejected",
            decided_by=user.user_id,
            decided_by_name=_person(directory, user),
            note=body.note if body else None,
        )
    except RequestNotPending:
        if requests.get(request_id) is None:
            raise HTTPException(404, "Not found.") from None
        raise HTTPException(409, ALREADY_DECIDED) from None
    _record("access_request_rejected", user, request_id, kind=decided.kind)
    return _response(decided, _names(store))


def _remove_member_for_request(
    r: AccessRequest, tenant: str, access: ResourceAccess
) -> tuple[str, str | None, bool]:
    assert r.subject_user_id is not None
    held = members.workos(lambda: run_sync(access.grants, tenant, r.project_id))
    target = next((g for g in held if g.user_id == r.subject_user_id), None)
    if target is not None and target.role == "owner":
        raise HTTPException(
            409, "That person is now an owner. Owners are not removed by request."
        )
    if target is not None:
        members.workos(lambda: run_sync(access.unassign, target.membership_id, r.project_id))
    return "removed", None, True


def _invite_for_request(
    r: AccessRequest,
    user: AuthenticatedUser,
    tenant: str,
    invitations: OrgInvitations,
    ledger: InvitationLedger | None,
) -> tuple[str, str | None, bool]:
    assert r.subject_email is not None
    existing = members.workos(lambda: run_sync(invitations.listing, tenant), "Invitations")
    open_one = next(
        (
            i
            for i in existing
            if i.state == "pending" and i.email.lower() == r.subject_email.lower()
        ),
        None,
    )
    if open_one is not None:
        return "invited", open_one.id, False
    # Approving cannot bring a brand-new person to the platform: that is the platform supervisor's to do.
    try:
        has_account = run_sync(invitations.account_exists, r.subject_email)
    except Exception as exc:
        logger.warning("account lookup failed: %s", type(exc).__name__)
        raise HTTPException(
            503, "Invitations are temporarily unavailable. Try again shortly."
        ) from exc
    if not has_account:
        record_audit_event(
            logger,
            "org_invitation_refused_no_account",
            tenant_id=tenant,
            actor_id=user.user_id,
            email_domain=r.subject_email.rsplit("@", 1)[-1],
            request_id=getattr(r, "id", None),
        )
        raise HTTPException(409, NO_ACCOUNT_DETAIL + " Or reject the request.")
    try:
        sent = run_sync(invitations.send, tenant, r.subject_email, ORG_MEMBER_ROLE, user.user_id)
    except InvitationRefused as exc:
        logger.info("invitation refused: %s", exc)
        raise HTTPException(
            409, "The invitation could not be sent. Check the address, or reject the request."
        ) from None
    except Exception as exc:
        logger.warning("invitation failed: %s", type(exc).__name__)
        raise HTTPException(
            503, "Invitations are temporarily unavailable. Try again shortly."
        ) from exc
    if ledger is not None:
        try:
            ledger.record(sent.id, r.subject_email, ORG_MEMBER_ROLE, user.user_id)
        except Exception as exc:
            logger.warning("invitation ledger write failed: %s", type(exc).__name__)
    record_audit_event(
        logger,
        "org_invitation_sent",
        tenant_id=tenant,
        actor_id=user.user_id,
        invitation_id=sent.id,
        role=ORG_MEMBER_ROLE,
        email_domain=r.subject_email.rsplit("@", 1)[-1],
        target_tenant_id=tenant,
        request_id=getattr(r, "id", None),
    )
    return "invited", sent.id, False


def _carry_out(
    r: AccessRequest,
    user: AuthenticatedUser,
    access: ResourceAccess,
    directory: OrgDirectory,
    invitations: OrgInvitations,
    ledger: InvitationLedger | None,
) -> tuple[str, str | None, bool]:
    """Do what the approved request says. Returns (outcome, invitation id, applied now)."""
    tenant = user.tenant_id
    if r.kind == "create_agent":
        return "agent_to_build", None, False
    if r.kind == "delete_agent":
        return "agent_to_delete", None, False
    if r.kind == "remove_member":
        return _remove_member_for_request(r, tenant, access)

    assert r.subject_email is not None
    current = members.workos(lambda: run_sync(directory.members, tenant, refresh=True))
    person = next((m for m in current if m.email.lower() == r.subject_email.lower()), None)
    if person is not None:
        held = members.workos(lambda: run_sync(access.grants, tenant, r.project_id))
        existing_grant = next((g for g in held if g.user_id == person.user_id), None)
        if existing_grant is None:
            members.set_member(access, directory, tenant, r.project_id, person.user_id, MEMBER_ROLE)
        return "granted", None, True
    return _invite_for_request(r, user, tenant, invitations, ledger)


# ── an invited person signs in for the first time ────────────────────────────


async def apply_pending_grants(request: Request, record: dict[str, Any]) -> None:
    """Give a person who was invited through an approved request the workspace role that was approved.

    Called when someone loads their own profile. Their email is verified by sign-in (authentication/service.py refuses
    an unverified one), so matching on it is safe. Costs one indexed query; best effort, never raises."""
    access = getattr(request.app.state, "project_access", None)
    email = record.get("email")
    membership_id = record.get("membership_id")
    tenant = record.get("tenant_id")
    if access is None or not (email and membership_id and tenant):
        return
    settings = get_settings()

    def load() -> list[AccessRequest]:
        with postgres_access_requests(tenant, settings) as store:
            return store.unapplied_for(email)

    def done(request_id: str) -> None:
        with postgres_access_requests(tenant, settings) as store:
            store.mark_applied(request_id)

    try:
        waiting = await anyio.to_thread.run_sync(load)
    except Exception as exc:
        logger.warning("pending workspace grants not loaded: %s", type(exc).__name__)
        return
    for r in waiting:
        try:
            held = await access.grants(tenant, r.project_id)
            if not any(g.membership_id == membership_id for g in held):
                await access.assign(membership_id, r.project_id, MEMBER_ROLE)
            await anyio.to_thread.run_sync(done, r.id)
            logger.info(
                "access_request_applied",
                extra={
                    "fields": {
                        "event": "access_request_applied",
                        "tenant_id": tenant,
                        "request_id": r.id,
                        "project_id": r.project_id,
                    }
                },
            )
        except Exception as exc:
            logger.warning(
                "pending workspace grant %s not applied: %s", r.id, type(exc).__name__
            )
