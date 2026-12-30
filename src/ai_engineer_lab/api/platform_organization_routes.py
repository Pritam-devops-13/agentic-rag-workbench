"""The platform supervisor manages organizations: create one, see who is in it, invite people, remove people (docs/platform_operator.md).

Narrow on purpose. For a person the supervisor sees a name, an e-mail address and a role, and can send an invitation
(``platform_invitation_routes.py``) or remove them; the supervisor still reads no chat, document or agent of any organization.
An organization's administrators can see and manage the same people from their own screen.

* **Removing** a person ends their membership in that organization (the WorkOS account stays). The organization must keep at least
  one administrator, so its last one cannot be removed.
* **Creating** an organization gives it no members and no limits: invite its first administrator next, and set its limits.
* Every create, member addition, and removal is logged (``platform_organization_created``,
  ``platform_member_added``, ``platform_member_removed``) with who did it, and every request is a
  ``platform_decision`` like any platform route. Addresses are never logged.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field, field_validator
from workos.exceptions import BadRequestException, ConflictException

from ai_engineer_lab.api.dependencies import (
    limits_store_dependency,
    org_invitations_dependency,
    org_names_dependency,
    settings_dependency,
    usage_ledger_dependency,
)
from ai_engineer_lab.api.invitation_routes import _EMAIL, InviteItem
from ai_engineer_lab.api.limits_views import offered_models
from ai_engineer_lab.api.org_invitations import OrgInvitations
from ai_engineer_lab.api.platform_common import BudgetSummary, TenantId, known_organization
from ai_engineer_lab.api.platform_deps import require_platform
from ai_engineer_lab.api.resource_members import workos
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.authz.platform import PlatformAction
from ai_engineer_lab.authz.sync import run_sync
from ai_engineer_lab.core.budgets import budget_percent, budget_state
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.invitation_ledger import postgres_invitation_ledger
from ai_engineer_lab.persistence.limits_store import LimitsStore
from ai_engineer_lab.persistence.usage_ledger import UsageLedger

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

OrgReader = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.ORGS_READ))]
OrgWriter = Annotated[AuthenticatedUser, Depends(require_platform(PlatformAction.ORGS_WRITE))]
UserId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")]
ADMIN = "admin"
NAME_MIN, NAME_MAX = 2, 100
# How many organizations get a member count on the list (each is a WorkOS lookup, cached a minute); the rest show none.
MAX_COUNTED = 100
MAX_DOMAINS = 10
COUNT_AT_ONCE = 5
PEOPLE_LIST_LABEL = "The list of people"
# Not a company's own domain: nobody can own these, and WorkOS would refuse them.
PUBLIC_DOMAINS = frozenset(
    {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "icloud.com",
     "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "zoho.com"}
)  # fmt: skip
_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class DomainItem(BaseModel):
    domain: str
    # verified, pending (added but not verified in WorkOS: it grants nothing) or failed
    state: Literal["verified", "pending", "failed"]


class OrganizationItem(BaseModel):
    tenant_id: str
    name: str | None
    domains: list[DomainItem] = []
    created_at: str | None = None
    # The people, and how many are administrators; None when WorkOS could not be asked (or past the first MAX_COUNTED).
    members: int | None = None
    admins: int | None = None
    # The models it actually gets: its own list, else the platform default, else every model the platform offers.
    # ``models_from`` says which. None only when the limits could not be read.
    models: list[str] | None = None
    models_from: Literal["own", "default", "all", "unknown"] = "unknown"
    # The monthly budget the supervisor set (None: none), and this month's spend in dollars.
    budget: BudgetSummary | None = None
    spent_usd: float = 0.0


class NewOrganization(BaseModel):
    name: str
    # Optional: the organization's own e-mail domains, added as pending (they grant nothing until verified in the WorkOS portal).
    domains: list[str] = []

    @field_validator("domains")
    @classmethod
    def _domains(cls, values: list[str]) -> list[str]:
        clean = list(dict.fromkeys(v.strip().lower() for v in values if v and v.strip()))
        if len(clean) > MAX_DOMAINS:
            raise ValueError(f"At most {MAX_DOMAINS} domains.")
        for domain in clean:
            if not _DOMAIN.fullmatch(domain):
                raise ValueError(
                    f"{domain[:60]}: enter a domain such as acme.com: no http://, no @, no path."
                )
            if domain in PUBLIC_DOMAINS:
                raise ValueError(f"{domain} is a public mail provider, not a company's own domain.")
        return clean

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        clean = " ".join(value.split())
        if not (NAME_MIN <= len(clean) <= NAME_MAX):
            raise ValueError(f"The name must be between {NAME_MIN} and {NAME_MAX} characters.")
        return clean


class MemberItem(BaseModel):
    user_id: str
    name: str
    email: str
    role: str


class PendingInvitation(BaseModel):
    id: str
    email: str
    # The role it was sent with, when this app sent it (an invitation made in the WorkOS dashboard has none recorded).
    role: str | None
    state: Literal["pending", "expired"]
    expires_at: str
    created_at: str


def _names(names: Any) -> Any:
    if names is None:
        raise HTTPException(503, "Organizations need WorkOS authentication.")
    return names


def _directory(request: Request) -> Any:
    directory = getattr(request.app.state, "org_directory", None)
    if directory is None:
        raise HTTPException(503, "The list of people needs WorkOS authentication.")
    return directory


def _event(event: str, user: AuthenticatedUser, **fields: Any) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "event": event,
                "actor_id": user.user_id,
                "actor_tenant_id": user.tenant_id,
                **fields,
            }
        },
    )


async def _count_people(directory: Any, ids: list[str]) -> dict[str, tuple[int, int]]:
    """``{organization: (people, administrators)}``, a few lookups at a time. One that fails is left out, never the rest."""
    gate = asyncio.Semaphore(COUNT_AT_ONCE)

    async def one(organization_id: str) -> tuple[str, tuple[int, int] | None]:
        async with gate:
            try:
                found = await directory.members(organization_id)
            except Exception as exc:
                logger.warning(
                    "platform organizations: member count unavailable: %s", type(exc).__name__
                )
                return organization_id, None
        return organization_id, (len(found), sum(1 for m in found if m.role == ADMIN))

    done = await asyncio.gather(*(one(i) for i in ids))
    return {i: counts for i, counts in done if counts is not None}


@router.get("/organizations", response_model=list[OrganizationItem])
def list_organizations(
    request: Request,
    user: OrgReader,
    names: Annotated[Any, Depends(org_names_dependency)],
    store: Annotated[LimitsStore, Depends(limits_store_dependency)],
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> list[OrganizationItem]:
    """Every organization WorkOS has (the platform's own left out), by name, with its people, models and budget."""
    found = workos(lambda: run_sync(_names(names).details), "Organizations")
    ordered = sorted(
        ((i, d) for i, d in found.items() if i != user.tenant_id),
        key=lambda p: (p[1].name or p[0]).lower(),
    )

    counts: dict[str, tuple[int, int]] = {}
    directory = getattr(request.app.state, "org_directory", None)
    if directory is not None:
        counts = run_sync(_count_people, directory, [i for i, _ in ordered[:MAX_COUNTED]])

    limits: dict[str, Any] = {}
    default: tuple[str, ...] | None = None
    limits_known = True
    spend: dict[str, float] = {}
    try:
        limits, default = store.all_organizations(), store.get_platform_models()
        today = datetime.now(UTC).date()
        spend = {
            r["tenant_id"]: float(r["cost_usd"] or 0)
            for r in usage.organizations(today.replace(day=1), today)
        }
    except Exception as exc:  # the names still list: only the models and budget columns are lost
        logger.warning("platform organizations: limits unavailable: %s", type(exc).__name__)
        limits_known = False

    items = []
    for tenant_id, detail in ordered:
        own = limits.get(tenant_id)
        own_models = own.allowed_models if own else None
        source: Literal["own", "default", "all", "unknown"]
        if not limits_known:
            models, source = None, "unknown"
        elif own_models is not None:
            models, source = list(own_models), "own"
        elif default is not None:
            models, source = list(default), "default"
        else:
            # No list of its own and no default: every model the platform offers (counted, so the list can say how many).
            models, source = offered_models(settings), "all"
        spent = round(spend.get(tenant_id, 0.0), 6)
        budget = None
        if own is not None and own.monthly_budget_usd is not None:
            budget = BudgetSummary(
                monthly_budget_usd=own.monthly_budget_usd,
                mode=own.budget_mode,
                spent_usd=spent,
                percent=budget_percent(spent, own.monthly_budget_usd),
                state=budget_state(spent, own.monthly_budget_usd),
            )
        people, admins = counts.get(tenant_id, (None, None))
        items.append(
            OrganizationItem(
                tenant_id=tenant_id, name=detail.name, members=people, admins=admins, models=models,
                models_from=source, budget=budget, spent_usd=spent, created_at=detail.created_at,
                domains=[DomainItem(domain=d, state=s) for d, s in detail.domains],
            )
        )  # fmt: skip
    return items


@router.post("/organizations", response_model=OrganizationItem, status_code=201)
def create_organization(
    body: NewOrganization, user: OrgWriter, names: Annotated[Any, Depends(org_names_dependency)]
) -> OrganizationItem:
    """Create an organization. It starts with no members and no limits."""
    directory = _names(names)
    existing = workos(lambda: run_sync(directory.listing), "Organizations")
    if any(n.lower() == body.name.lower() for n in existing.values()):
        raise HTTPException(409, "An organization with that name already exists.")
    try:
        tenant_id, shown = workos(
            lambda: run_sync(directory.create, body.name, body.domains), "Organizations"
        )
    except HTTPException as unavailable:
        # WorkOS refusing the request is not WorkOS being down: the domain is the usual reason.
        cause = unavailable.__cause__
        if isinstance(cause, BadRequestException | ConflictException):
            raise HTTPException(
                422,
                "WorkOS did not accept a domain. It may already belong to another organization."
                if body.domains
                else "WorkOS did not accept that organization.",
            ) from None
        raise
    _event(
        "platform_organization_created",
        user,
        target_tenant_id=tenant_id,
        domains=len(body.domains),
    )
    return OrganizationItem(tenant_id=tenant_id, name=shown)


@router.get("/organizations/{tenant_id}/members", response_model=list[MemberItem])
def list_members(
    tenant_id: TenantId,
    request: Request,
    user: OrgReader,
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
) -> list[MemberItem]:
    """The people of an organization: name, e-mail address and role."""
    known_organization(tenant_id, user, usage, names)
    directory = _directory(request)
    people = workos(
        lambda: run_sync(directory.members, tenant_id, refresh=True), PEOPLE_LIST_LABEL
    )
    return sorted(
        (MemberItem(user_id=m.user_id, name=m.name, email=m.email, role=m.role) for m in people),
        key=lambda m: m.name.lower(),
    )


class AccountQuery(BaseModel):
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def _address(cls, value: str) -> str:
        clean = value.strip().lower()
        if len(clean) > 254 or not _EMAIL.fullmatch(clean):
            raise ValueError("Enter a valid email address.")
        return clean


class AccountItem(BaseModel):
    email: str
    name: str


@router.post("/accounts/lookup", response_model=AccountItem)
def look_up_account(body: AccountQuery, request: Request, user: OrgWriter) -> AccountItem:
    """Whether a person already has a WorkOS account, and their name: so an existing account can be added to an organization.
    The address travels in the body, never the URL (URLs are logged)."""
    found = workos(lambda: run_sync(_directory(request).find_account, body.email), "Accounts")
    if found is None:
        raise HTTPException(404, "No account for that address. Invite them by email instead.")
    return AccountItem(email=found.email, name=found.name)


AddStatus = Literal["added", "already_member", "no_account", "failed"]
_ADD_DETAIL: dict[str, str] = {
    "added": "Added. They are in the organization now.",
    "already_member": "Already has a membership in this organization.",
    "no_account": "No account for that address. Invite them by email instead.",
    "failed": "Could not be added. Try again, or invite them by email.",
}


class AddMembers(BaseModel):
    members: list[InviteItem] = Field(..., min_length=1, max_length=50)


class AddResult(BaseModel):
    email: str
    role: str
    status: AddStatus
    detail: str


class AddResponse(BaseModel):
    results: list[AddResult]
    added: int


async def _add_one_member(directory: Any, tenant_id: str, item: InviteItem) -> AddResult:
    try:
        account = await directory.find_account(item.email)
        if account is None:
            status: AddStatus = "no_account"
        else:
            status = (
                "added"
                if await directory.add(tenant_id, account.user_id, item.role)
                else "already_member"
            )
    except Exception as exc:  # the reason stays in the log; the screen gets a plain one
        logger.warning("platform member add failed: %s", type(exc).__name__)
        status = "failed"
    return AddResult(email=item.email, role=item.role, status=status, detail=_ADD_DETAIL[status])


async def _add_all_members(
    directory: Any, tenant_id: str, items: list[InviteItem]
) -> list[AddResult]:
    results: list[AddResult] = []
    seen: set[str] = set()
    for item in items:
        if item.email in seen:
            continue  # listed twice: the first is used
        seen.add(item.email)
        results.append(await _add_one_member(directory, tenant_id, item))
    return results


@router.post("/organizations/{tenant_id}/members", response_model=AddResponse)
def add_members(
    tenant_id: TenantId,
    body: AddMembers,
    request: Request,
    user: OrgWriter,
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
) -> AddResponse:
    """Add people who already have an account straight into an organization, each with a role of their own: no invitation to
    accept. One result per address, in the order given; one that fails never stops the rest."""
    known_organization(tenant_id, user, usage, names)
    directory = _directory(request)
    results = workos(
        lambda: run_sync(_add_all_members, directory, tenant_id, body.members), PEOPLE_LIST_LABEL
    )
    for result in results:
        if result.status == "added":
            _event(
                "platform_member_added",
                user,
                target_tenant_id=tenant_id,
                role=result.role,
                email_domain=result.email.rsplit("@", 1)[-1],  # never the address
            )
    return AddResponse(results=results, added=sum(1 for r in results if r.status == "added"))


@router.delete("/organizations/{tenant_id}/members/{user_id}", status_code=204)
def remove_member(
    tenant_id: TenantId,
    user_id: UserId,
    request: Request,
    user: OrgWriter,
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
) -> Response:
    """Remove a person from an organization. The organization keeps at least one administrator."""
    known_organization(tenant_id, user, usage, names)
    directory = _directory(request)
    people = workos(
        lambda: run_sync(directory.members, tenant_id, refresh=True), PEOPLE_LIST_LABEL
    )
    target = next((m for m in people if m.user_id == user_id), None)
    if target is None:
        raise HTTPException(404, "That person is not a member of this organization.")
    if target.role == ADMIN and sum(1 for m in people if m.role == ADMIN) <= 1:
        raise HTTPException(409, "The organization must keep at least one administrator.")
    removed = workos(lambda: run_sync(directory.remove, tenant_id, user_id), PEOPLE_LIST_LABEL)
    if not removed:
        raise HTTPException(404, "That person is not a member of this organization.")
    _event(
        "platform_member_removed",
        user,
        target_tenant_id=tenant_id,
        target_user_id=user_id,
        role=target.role,
    )
    return Response(status_code=204)


@router.get("/organizations/{tenant_id}/invitations", response_model=list[PendingInvitation])
def list_invitations(
    tenant_id: TenantId,
    user: OrgReader,
    invitations: Annotated[OrgInvitations, Depends(org_invitations_dependency)],
    usage: Annotated[UsageLedger, Depends(usage_ledger_dependency)],
    names: Annotated[Any, Depends(org_names_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> list[PendingInvitation]:
    """Invitations sent to an organization that have not been accepted: pending, or expired. Never the link."""
    known_organization(tenant_id, user, usage, names)
    found = workos(lambda: run_sync(invitations.listing, tenant_id), "Invitations")
    open_ones = [i for i in found if i.state in {"pending", "expired"}]
    roles: dict[str, str] = {}
    try:
        with postgres_invitation_ledger(tenant_id, settings) as ledger:
            roles = ledger.roles([i.id for i in open_ones])
    except Exception as exc:  # the role shown next to an invitation is a convenience
        logger.warning("invitation roles unavailable: %s", type(exc).__name__)
    return [
        PendingInvitation(
            id=i.id,
            email=i.email,
            role=roles.get(i.id),
            state="pending" if i.state == "pending" else "expired",
            expires_at=i.expires_at,
            created_at=i.created_at,
        )
        for i in open_ones
    ]
