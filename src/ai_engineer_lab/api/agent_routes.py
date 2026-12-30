"""Agents defined in the MLflow registry: list what the caller can run, and (administrators) create, version and promote.

Running an agent is ``POST /chat/agent`` with ``agent`` set to its name or to ``auto``. Everything here acts on the
caller's own organization; platform agents are read-only.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, StringConstraints

from ai_engineer_lab.agents import (
    MAX_AGENTS_PER_ORGANIZATION,
    MAX_CASES,
    MAX_INSTRUCTIONS_CHARS,
    MAX_OVERRIDE_CHARS,
    MAX_QUESTION_CHARS,
    MAX_STEPS_LIMIT,
    MIN_OVERRIDE_CHARS,
    NAME_PATTERN,
    AgentAdmin,
    AgentAdminError,
    AgentDeleted,
    AgentDetail,
    AgentDraft,
    AgentSummary,
    CreateAgentRequest,
    MlflowAgentWriter,
    MlflowSnapshotStore,
    get_catalog,
)
from ai_engineer_lab.api import resource_members as members
from ai_engineer_lab.api.agent_access import may_run, visible_names
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import agent_access_optional, settings_dependency
from ai_engineer_lab.api.validators import REQUEST_ID_PATTERN, confirm_matching_name
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.authz.sync import can_sync, run_sync
from ai_engineer_lab.core.config import Settings, cached_for_settings, current_git_sha
from ai_engineer_lab.evaluation.guardrails import REDACTION_PATTERNS, UNSAFE_PATTERNS
from ai_engineer_lab.evaluation.judge import sample_production_traces
from ai_engineer_lab.graphs.tools import TOOLS
from ai_engineer_lab.persistence.access_requests import postgres_access_requests
from ai_engineer_lab.rag.tenant_store import ProjectNotFound, postgres_tenant_vector_store
from ai_engineer_lab.rag.vector_store import HashingEmbedder
from ai_engineer_lab.tracking.experiments import EXPERIMENT_AGENT, org_experiment

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents", tags=["agents"])

AgentName = Annotated[str, Path(pattern=NAME_PATTERN)]


# Trimmed before it is measured, so spaces cannot make up the length (the screen counts the trimmed text too).
OverrideReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=MIN_OVERRIDE_CHARS, max_length=MAX_OVERRIDE_CHARS)
]


class PromoteRequest(BaseModel):
    version: int = Field(ge=1)
    # Why a version that does not pass the evaluation gate is promoted anyway (recorded on the version). Ignored when it passes.
    override_reason: OverrideReason | None = None


_shared: tuple[object, AgentAdmin] | None = None


def _admin(settings: Settings) -> AgentAdmin:
    """The process's admin object, rebuilt only if the settings object changes (Settings is not hashable)."""
    global _shared
    _shared = cached_for_settings(
        _shared,
        settings,
        lambda s: AgentAdmin(
            s,
            get_catalog(),
            MlflowAgentWriter(s),
            MlflowSnapshotStore(s.mlflow_tracking_uri),
            git_sha=current_git_sha(),
        ),
    )
    return _shared[1]


def agent_admin_dependency(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> AgentAdmin:
    return _admin(settings)


Admin = Annotated[AgentAdmin, Depends(agent_admin_dependency)]


def _refuse(exc: AgentAdminError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


AgentAccess = Annotated[Any, Depends(agent_access_optional)]
Reader = Annotated[AuthenticatedUser, Depends(require(Action.AGENT_READ))]
Manager = Annotated[AuthenticatedUser, Depends(require(Action.AGENT_MANAGE))]


def workspace_names(tenant_id: str | None) -> dict[str, str]:
    """The organization's workspaces by id, for the names an agent list shows. Only the name is lost on a failure."""
    if not tenant_id:
        return {}
    try:
        with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
            return {p.project_id: p.name for p in store.list_projects()}
    except Exception as exc:
        logger.warning("workspace names unavailable: %s", type(exc).__name__)
        return {}


def workspace_exists(tenant_id: str | None, project_id: str) -> bool:
    if not tenant_id:
        return False
    with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
        try:
            store.get_project(project_id)
        except ProjectNotFound:
            return False
    return True


def _named(items: list[Any], tenant_id: str | None) -> None:
    """Fill ``project_name`` on every agent that is in a workspace (one lookup, and only when there is one)."""
    if any(item.project_id for item in items):
        names = workspace_names(tenant_id)
        for item in items:
            if item.project_id:
                item.project_name = names.get(item.project_id)


def _hidden_from(user: AuthenticatedUser, admin: AgentAdmin, tenant_id: str | None) -> set[str]:
    """The workspace agents this person may not see: they are also kept out of what other agents say they hand off to."""
    placements = [(s.name, s.project_id) for s in admin.list(tenant_id)]
    allowed = visible_names(user, placements)
    return set() if allowed is None else {name for name, _ in placements} - allowed


def _drop_resource(access: Any, tenant_id: str, name: str) -> None:
    try:
        run_sync(access.delete_resource, tenant_id, name)
    except (
        Exception
    ) as exc:  # nothing refers to it any more; the next create of this name re-parents it
        logger.warning("agent resource cleanup failed: %s", type(exc).__name__)


class AgentTool(BaseModel):
    name: str
    description: str
    effect: str = "local"


class AgentLimits(BaseModel):
    max_steps: int
    instructions_chars: int
    agents_per_organization: int


class AgentOptions(BaseModel):
    """What the agent form offers: the tools the server has, the models it allows, and the limits it enforces."""

    tools: list[AgentTool]
    models: list[str]
    limits: AgentLimits


# Declared before "/{name}", which would otherwise take "options" for an agent name.
@router.get(
    "/options", response_model=AgentOptions, dependencies=[Depends(require(Action.AGENT_READ))]
)
def agent_options(settings: Annotated[Settings, Depends(settings_dependency)]) -> AgentOptions:
    return AgentOptions(
        # A tool that needs something set up (web search) is offered only once it is.
        tools=[
            AgentTool(name=tool.name, description=tool.description, effect=tool.effect)
            for tool in TOOLS.values()
            if tool.is_available()
        ],
        models=list(settings.llm_endpoints),
        limits=AgentLimits(
            max_steps=MAX_STEPS_LIMIT,
            instructions_chars=MAX_INSTRUCTIONS_CHARS,
            agents_per_organization=MAX_AGENTS_PER_ORGANIZATION,
        ),
    )


class GuardrailCheck(BaseModel):
    key: str
    label: str
    description: str


class GuardrailPolicy(BaseModel):
    """The guardrails every chat and agent run goes through. They are organization-wide: an agent cannot loosen or
    tighten them (``per_agent_overrides`` is false)."""

    mode: str  # "enforce" blocks and redacts, "monitor" only counts and logs, "off" does nothing
    input_checks: list[GuardrailCheck]
    output_pii: str  # "redact" replaces them in answers, "allow" leaves them
    output_redacts: list[str]
    daily_token_budget: int  # per person; 0 would mean no limit
    tenant_daily_token_quota: int  # for the caller's organization; 0 = no limit
    tenant_requests_per_minute: int  # for the caller's organization; 0 = no limit
    per_agent_overrides: bool = False


_UNSAFE_LABELS = {
    "violence": "violence",
    "self_harm": "self-harm",
    "illegal_activity": "illegal activity",
    "hate_speech": "hate speech",
}


# Declared before "/{name}", which would otherwise take "guardrails" for an agent name (the name is reserved too).
@router.get("/guardrails", response_model=GuardrailPolicy)
def guardrail_policy(
    user: Reader,
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> GuardrailPolicy:
    daily_tokens, per_minute = settings.quota_for(user.tenant_id)
    unsafe = ", ".join(_UNSAFE_LABELS.get(key, key.replace("_", " ")) for key in UNSAFE_PATTERNS)
    return GuardrailPolicy(
        mode=settings.guardrails_mode,
        input_checks=[
            GuardrailCheck(
                key="prompt_injection",
                label="Prompt injection",
                description="Questions that try to override the agent's instructions are stopped before any model is asked.",
            ),
            GuardrailCheck(
                key="unsafe_content",
                label="Unsafe requests",
                description=f"Requests for {unsafe} are stopped before any model is asked.",
            ),
        ],
        output_pii=settings.guardrails_output_pii,
        output_redacts=[key.replace("_", " ") for key in REDACTION_PATTERNS],
        daily_token_budget=settings.daily_token_budget,
        tenant_daily_token_quota=daily_tokens,
        tenant_requests_per_minute=per_minute,
    )


class RecentQuestions(BaseModel):
    questions: list[str]


# Declared before "/{name}" only for tidiness; the path has a segment after the name, so nothing else matches it.
@router.get("/{name}/recent-questions", response_model=RecentQuestions)
def recent_questions(
    name: AgentName,
    user: Annotated[AuthenticatedUser, Depends(require(Action.EVAL_RUN))],
    settings: Annotated[Settings, Depends(settings_dependency)],
    limit: Annotated[int, Query(ge=1, le=MAX_CASES)] = MAX_CASES,
) -> RecentQuestions:
    """The newest distinct questions this organization's chats put to the agent, to start an evaluation from.

    They are read from the recorded traces, which hold the questions as they were stored (sensitive values already
    masked). Someone starting an evaluation may edit the list or write their own instead."""
    with org_experiment(settings, user.tenant_id, EXPERIMENT_AGENT) as (workspace, experiment_id):
        samples = sample_production_traces(
            max_results=200, experiment_id=experiment_id, workspace=workspace
        )
    found: list[str] = []
    for sample in samples:
        question = str(sample.get("question", "")).strip()
        if (
            sample.get("agent") == name
            and question
            and len(question) <= MAX_QUESTION_CHARS
            and question not in found
        ):
            found.append(question)
        if len(found) >= limit:
            break
    return RecentQuestions(questions=found)


@router.get("", response_model=list[AgentSummary])
def list_agents(admin: Admin, user: Reader) -> list[AgentSummary]:
    """The agents the caller may run: organization-wide ones, and workspace ones they hold a role on (administrators
    see them all). A workspace agent they may not run is not here, and not named as anyone's hand-off."""
    tenant = user.tenant_id
    agents = admin.list(tenant, with_staging=can_sync(user, Action.AGENT_MANAGE))
    allowed = visible_names(user, [(a.name, a.project_id) for a in agents])
    if allowed is not None:
        hidden = {a.name for a in agents} - allowed
        agents = [
            a.model_copy(update={"handoffs": [h for h in a.handoffs if h not in hidden]})
            for a in agents
            if a.name in allowed
        ]
    _named(agents, tenant)
    return agents


@router.get("/{name}", response_model=AgentDetail)
def get_agent(name: AgentName, admin: Admin, user: Reader) -> AgentDetail:
    tenant = user.tenant_id
    try:
        found = admin.detail(tenant, name)
    except AgentAdminError as exc:
        raise _refuse(exc) from None
    if not may_run(user, name, found.project_id):
        # The same answer as for a name that does not exist: whether it exists is not for this person to know.
        raise HTTPException(status_code=404, detail="Unknown agent.")
    hidden = _hidden_from(user, admin, tenant) if found.handoffs else set()
    if hidden:
        found = found.model_copy(
            update={"handoffs": [h for h in found.handoffs if h not in hidden]}
        )
    _named([found], tenant)
    return found


def _claimable(
    user: AuthenticatedUser,
    settings: Settings,
    request_id: str,
    kind: str,
    *,
    project_id: str | None = None,
    agent_name: str | None = None,
) -> None:
    """Refuse, before anything is changed, a request this agent cannot be the answer to: not found, not approved, already
    carried out, of the other kind, for another workspace (create or delete) or naming another agent (delete)."""
    try:
        with postgres_access_requests(user.tenant_id, settings) as requests:
            found = requests.get(request_id)
    except Exception as exc:
        logger.warning("access request lookup failed: %s", type(exc).__name__)
        raise HTTPException(
            503, "Requests are temporarily unavailable. Try again shortly.", headers={"Retry-After": "5"}
        ) from exc
    if found is None:
        raise HTTPException(404, "No such request.")
    if found.kind != kind:
        raise HTTPException(422, "That request is not for this kind of change.")
    if found.status != "approved":
        raise HTTPException(409, "That request has not been approved.")
    if found.fulfilled_at is not None:
        raise HTTPException(409, "That request was already carried out.")
    if kind == "create_agent" and found.project_id != project_id:
        raise HTTPException(422, "That request is for another workspace: place the agent in it.")
    if kind == "delete_agent":
        if (found.agent_name or "").lower() != (agent_name or "").lower():
            raise HTTPException(422, "That request names another agent.")
        if found.project_id is not None and found.project_id != project_id:
            raise HTTPException(422, "That request is for another workspace.")


def _fulfilled(
    user: AuthenticatedUser, settings: Settings, request_id: str | None, kind: str, name: str
) -> None:
    """Mark the request done. The agent change already happened, so a failure here is only logged."""
    if request_id is None:
        return
    try:
        with postgres_access_requests(user.tenant_id, settings) as requests:
            requests.fulfil(request_id, kind, name)
    except Exception as exc:
        logger.warning("access request not marked done: %s", type(exc).__name__)


@router.post("", response_model=AgentDetail, status_code=201)
def create_agent(
    body: CreateAgentRequest,
    admin: Admin,
    user: Manager,
    access: AgentAccess,
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> AgentDetail:
    """Create a workspace-scoped agent: its WorkOS resource is registered under ``project_id`` first so whoever holds a
    role there can run it, and is cleaned up if the registry write fails before landing."""
    draft = AgentDraft.model_validate(body.model_dump(exclude={"name", "request_id"}))
    tenant = user.tenant_id
    if body.project_id is None:
        # An agent belongs to a workspace (decided 2026-11-03); the platform's built-in agents are not created here.
        raise HTTPException(422, "An agent belongs to a workspace: choose which one.")
    if body.request_id is not None:
        _claimable(user, settings, body.request_id, "create_agent", project_id=body.project_id)
    try:
        # Every refusal before anything is registered, so a refusal never touches WorkOS (and a rollback can never
        # delete the resource of an agent that already exists under this name).
        admin.check_creatable(tenant, body.name, draft)
        if access is None:
            raise HTTPException(503, "Workspaces are not enabled on this deployment.")
        if not workspace_exists(tenant, body.project_id):
            raise AgentAdminError(422, "Unknown workspace.")
        parent = ("project", body.project_id)
        members.workos(
            lambda: run_sync(access.ensure_resource, tenant, body.name, body.name, parent),
            "Agents",
        )
        # Re-check before moving an existing WorkOS resource so a concurrent create can never re-parent a live agent.
        existing_project = admin.project_of(tenant, body.name)
        if existing_project is not None:
            raise AgentAdminError(
                409, f"'{body.name}' already exists in this organization; add a version to it."
            )
        try:
            members.workos(
                lambda: run_sync(access.move_resource, tenant, body.name, parent), "Agents"
            )
            created = admin.create(tenant, body.name, draft, actor=user.user_id)
        except AgentAdminError as exc:
            if exc.status != 409:  # 409: it exists (a race), so the resource may be its own
                _drop_resource(access, tenant, body.name)
            raise
        except BaseException:
            # Never drop the WorkOS resource if the registry write actually landed before the exception.
            if admin.project_of(tenant, body.name) is None:
                _drop_resource(access, tenant, body.name)
            raise
        _named([created], tenant)
        _fulfilled(user, settings, body.request_id, "create_agent", body.name)
        return created
    except AgentAdminError as exc:
        raise _refuse(exc) from None


@router.post("/{name}/versions", response_model=AgentDetail, status_code=201)
def add_agent_version(
    name: AgentName, body: AgentDraft, admin: Admin, user: Manager
) -> AgentDetail:
    """A new version. It stays in the workspace the agent was created in; naming another is a 409."""
    tenant = user.tenant_id
    try:
        added = admin.add_version(tenant, name, body)
    except AgentAdminError as exc:
        raise _refuse(exc) from None
    _named([added], tenant)
    return added


@router.delete("/{name}", response_model=AgentDeleted)
def delete_agent(
    name: AgentName,
    admin: Admin,
    user: Manager,
    access: AgentAccess,
    settings: Annotated[Settings, Depends(settings_dependency)],
    confirm: Annotated[str, Query()] = "",
    request_id: Annotated[str | None, Query(pattern=REQUEST_ID_PATTERN)] = None,
) -> AgentDeleted:
    # Erasing every version of an agent cannot be undone, so the caller has to name it a second time.
    confirm_matching_name(name, confirm, "agent")
    tenant = user.tenant_id
    placed = admin.project_of(tenant, name)
    if request_id is not None:
        _claimable(user, settings, request_id, "delete_agent", project_id=placed, agent_name=name)
    try:
        if placed is not None:
            # The WorkOS resource goes first, as a channel's does: if that fails nothing is lost and the agent can be
            # deleted again; if the registry delete then fails, restore the resource so the agent is not stranded.
            if access is None:
                raise HTTPException(503, "Workspaces are not enabled on this deployment.")
            members.workos(lambda: run_sync(access.delete_resource, tenant, name), "Agents")
        try:
            deleted = admin.delete(tenant, name)
        except BaseException:
            if placed is not None:
                parent = ("project", placed)
                try:
                    run_sync(access.ensure_resource, tenant, name, name, parent)
                    run_sync(access.move_resource, tenant, name, parent)
                except Exception as exc:
                    logger.warning("agent resource restore failed: %s", type(exc).__name__)
            raise
        _fulfilled(user, settings, request_id, "delete_agent", name)
        return deleted
    except AgentAdminError as exc:
        raise _refuse(exc) from None


@router.post("/{name}/promote", response_model=AgentDetail)
def promote_agent(
    name: AgentName, body: PromoteRequest, admin: Admin, user: Manager
) -> AgentDetail:
    tenant = user.tenant_id
    try:
        promoted = admin.promote(
            tenant, name, body.version, actor=user.user_id, override_reason=body.override_reason
        )
    except AgentAdminError as exc:
        raise _refuse(exc) from None
    _named([promoted], tenant)
    return promoted
