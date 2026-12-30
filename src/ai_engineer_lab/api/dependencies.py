"""FastAPI Depends() providers for settings and the resources routes need.

Generator-based providers (feedback_store_dependency, budget_tracker_dependency)
hand FastAPI setup/teardown for free: the yielded resource stays open for the
whole request, including the full duration of a streaming response, and is
cleaned up via the request-scoped exit stack once that's done.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from typing import Annotated, Any, TypeVar

import psycopg
from fastapi import Depends, HTTPException, Request
from openai import OpenAI

from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.guardrail_metrics import LIMITER_FAIL_OPEN
from ai_engineer_lab.api.org_names import OrgNames
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker, redis_token_budget_tracker
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.caching.cache import MultiTierCache, postgres_semantic_cache, redis_exact_cache
from ai_engineer_lab.clients.llm import get_llm_client
from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.evaluation.feedback_store import FeedbackStore, postgres_feedback_store
from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository
from ai_engineer_lab.persistence.access_requests import AccessRequestStore, postgres_access_requests
from ai_engineer_lab.persistence.chat_store import ChatStore, postgres_chat_store
from ai_engineer_lab.persistence.eval_policy_store import (
    EvalPolicyStore,
    postgres_eval_policy_store,
)
from ai_engineer_lab.persistence.hitl_ledger import HitlLedger, postgres_hitl_ledger
from ai_engineer_lab.persistence.invitation_ledger import (
    InvitationLedger,
    postgres_invitation_ledger,
)
from ai_engineer_lab.persistence.limits_store import LimitsStore, pooled_limits_store
from ai_engineer_lab.persistence.long_term_store import postgres_long_term_store
from ai_engineer_lab.persistence.postgres_checkpointer import postgres_checkpointer
from ai_engineer_lab.persistence.usage_ledger import UsageLedger, pooled_usage_ledger
from ai_engineer_lab.rag.blob_store import BlobStore, default_blob_store
from ai_engineer_lab.rag.hybrid_search import HybridSearch
from ai_engineer_lab.rag.tenant_store import TenantPgVectorStore, postgres_tenant_vector_store
from ai_engineer_lab.rag.vector_store import HashingEmbedder, postgres_vector_store


def settings_dependency() -> Settings:
    return get_settings()


@lru_cache(maxsize=2)
def _job_repository(dsn: str) -> JobRepository:
    # The repository holds no state of its own: every call opens, uses and closes its own connection.
    return JobRepository(ConnectingDatabase(dsn))


def job_repository_dependency() -> JobRepository:
    return _job_repository(get_settings().postgres_tracking_uri)


def jobs_enabled_dependency(settings: Annotated[Settings, Depends(settings_dependency)]) -> None:
    """Background jobs are opt-in (JOBS_ENABLED, set by the messaging overlay)."""
    if not settings.jobs_enabled:
        raise HTTPException(503, "Background jobs are not enabled on this deployment.")


TENANT_SESSION_REQUIRED = "An authenticated tenant session is required."


def tenant_id_dependency(request: Request) -> str:
    """Use only the verified WorkOS organization; never trust a client tenant field."""
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id:
        raise HTTPException(401, TENANT_SESSION_REQUIRED)
    return tenant_id


def llm_client_dependency() -> OpenAI:
    return get_llm_client()


# Keep the old dependency object as an alias so existing dependency overrides
# remain valid while callers migrate to the provider-neutral name.
ollama_client_dependency = llm_client_dependency


def feedback_store_dependency(request: Request) -> Iterator[FeedbackStore]:
    """The judge's verdict store, scoped to the caller's organization.

    With authentication on, a request without a verified tenant is refused rather than falling back
    to the shared scope. With it off (local development) the single-user scope is used.
    """
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id:
        if get_settings().auth_enabled:
            raise HTTPException(401, TENANT_SESSION_REQUIRED)
        tenant_id = ""
    with postgres_feedback_store(tenant_id=tenant_id) as store:
        yield store


def budget_tracker_dependency() -> Iterator[TokenBudgetTracker | None]:
    """Yields None (never raises) when Redis is unreachable.

    A dependency that raises fails the whole request before the route body
    ever runs — for /chat that would turn a Redis outage into a hard 500
    instead of the graceful degradation established by RateLimitMiddleware
    already fails open the same way). Callers check for None.
    """
    with ExitStack() as stack:
        try:
            tracker: TokenBudgetTracker | None = stack.enter_context(redis_token_budget_tracker())
        except Exception:
            LIMITER_FAIL_OPEN.labels("tracker").inc()  # this request's tokens will not be counted
            tracker = None
        # Exactly one yield. FastAPI throws a failure of the route or the response into this
        # generator at teardown; a second `yield` inside an `except` would turn that into
        # "generator didn't stop after throw()" and hide the real error. Here it propagates,
        # and ExitStack closes whatever was opened.
        yield tracker


def cache_dependency() -> Iterator[MultiTierCache | None]:
    """Yields None (never raises) when Redis/Postgres/pgvector aren't reachable.

    Caching is a pure optimization for /chat, never a hard requirement —
    same fail-open contract as budget_tracker_dependency.
    """
    with ExitStack() as stack:
        try:
            exact = stack.enter_context(redis_exact_cache())
            semantic = stack.enter_context(postgres_semantic_cache(HashingEmbedder()))
            cache: MultiTierCache | None = MultiTierCache(exact, semantic)
        except Exception:
            stack.close()  # do not leave the first store open if the second was unreachable
            cache = None
        yield cache  # one yield only; see budget_tracker_dependency


def hitl_checkpointer_dependency() -> Iterator[Any]:
    """Postgres is required here, same as feedback_store_dependency — a HITL
    graph can't function at all without somewhere to persist the interrupt."""
    with postgres_checkpointer() as checkpointer:
        yield checkpointer


def eval_search_dependency(request: Request) -> Iterator[HybridSearch]:
    """The retrieval an evaluation scores: the caller's own organization's documents.

    A retrieval evaluation is only meaningful over the documents the organization actually uploaded,
    and must never read another organization's. With authentication off (local development) there
    is no organization, and the shared corpus is used.
    """
    tenant_id = getattr(request.state, "tenant_id", None)
    if isinstance(tenant_id, str) and tenant_id:
        with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
            yield HybridSearch(store)
        return
    if get_settings().auth_enabled:
        raise HTTPException(401, TENANT_SESSION_REQUIRED)
    with postgres_vector_store(HashingEmbedder()) as store:
        yield HybridSearch(store)


_T = TypeVar("_T")


def _open_postgres_dependency(
    open_store: Callable[[], Any],
    unavailable_message: str,
) -> Iterator[_T]:
    """Open a Postgres-backed context manager for the request, mapping outage errors to 503.

    Uses ``ExitStack`` so a single ``yield`` forwards teardown exceptions into the store's
    ``__exit__`` handler rather than swallowing exception info.
    """
    with ExitStack() as stack:
        try:
            resource: _T = stack.enter_context(open_store())
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            raise HTTPException(
                503,
                unavailable_message,
                headers={"Retry-After": "5"},
            ) from exc
        yield resource


def chat_store_dependency(
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[ChatStore]:
    """The saved-conversation store of the caller's organization. A database outage is a 503 with a retry hint."""
    yield from _open_postgres_dependency(
        lambda: postgres_chat_store(tenant_id, settings),
        "Saved conversations are temporarily unavailable. Try again shortly.",
    )


def usage_ledger_dependency(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[UsageLedger]:
    """The usage ledger on one of its pooled connections (persistence/usage_ledger.py). Not tied to an organization:
    the route passes the caller's, from the verified session. A database that cannot be reached is a 503."""
    yield from _open_postgres_dependency(
        lambda: pooled_usage_ledger(settings),
        "Usage figures are temporarily unavailable. Try again shortly.",
    )


def limits_store_dependency(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[LimitsStore]:
    """The limits store on a pooled connection (persistence/limits_store.py). A database that cannot be reached is a 503:
    a limit that cannot be saved must not look saved."""
    yield from _open_postgres_dependency(
        lambda: pooled_limits_store(settings),
        "Limits are temporarily unavailable. Try again shortly.",
    )


def access_request_store_dependency(
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[AccessRequestStore]:
    """The requests owners made of administrators (docs/access_requests.md). A database outage is a 503: unlike the
    invitation ledger, a request or a decision that cannot be recorded must not happen."""
    yield from _open_postgres_dependency(
        lambda: postgres_access_requests(tenant_id, settings),
        "Requests are temporarily unavailable. Try again shortly.",
    )


def conversation_access_dependency(request: Request) -> Any:
    """The WorkOS-backed sharing service, or a 503 while sharing is off (CONVERSATION_SHARING_ENABLED)."""
    access = getattr(request.app.state, "conversation_access", None)
    if access is None:
        raise HTTPException(503, "Sharing conversations is not enabled on this deployment.")
    return access


def project_access_dependency(request: Request) -> Any:
    """The WorkOS-backed access to workspaces, or a 503 while workspaces are off (WORKSPACES_ENABLED)."""
    access = getattr(request.app.state, "project_access", None)
    if access is None:
        raise HTTPException(503, "Workspaces are not enabled on this deployment.")
    return access


def agent_access_optional(request: Request) -> Any:
    """The WorkOS-backed access to workspace agents, or None while workspaces are off (WORKSPACES_ENABLED): organization-wide
    agents need none, so only placing an agent in a workspace (and removing it) insists on it."""
    return getattr(request.app.state, "agent_access", None)


def collection_access_dependency(request: Request) -> Any:
    """The WorkOS-backed access to collections, or a 503 while workspaces are off (WORKSPACES_ENABLED)."""
    access = getattr(request.app.state, "collection_access", None)
    if access is None:
        raise HTTPException(503, "Collections are not enabled on this deployment.")
    return access


def channel_access_dependency(request: Request) -> Any:
    """The WorkOS-backed access to channels, or a 503 while workspaces are off (WORKSPACES_ENABLED)."""
    access = getattr(request.app.state, "channel_access", None)
    if access is None:
        raise HTTPException(503, "Channels are not enabled on this deployment.")
    return access


def org_invitations_dependency(request: Request) -> Any:
    """Invitations through WorkOS, available whenever authentication is on."""
    invitations = getattr(request.app.state, "org_invitations", None)
    if invitations is None:
        raise HTTPException(503, "Invitations need WorkOS authentication.")
    return invitations


def invitation_ledger_dependency(
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[InvitationLedger | None]:
    """The record of invitations this app sent, or None when the database is unreachable: it only adds the role to the
    list of open invitations and an audit trail, so it never stops an invitation from being sent."""
    import logging

    with ExitStack() as stack:
        try:
            ledger: InvitationLedger | None = stack.enter_context(
                postgres_invitation_ledger(tenant_id, settings)
            )
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            logging.getLogger(__name__).warning(
                "invitation ledger unavailable: %s", type(exc).__name__
            )
            ledger = None
        yield ledger


def org_directory_dependency(request: Request) -> Any:
    """The people directory of WorkOS, available whenever authentication is on."""
    directory = getattr(request.app.state, "org_directory", None)
    if directory is None:
        raise HTTPException(503, "The list of people needs WorkOS authentication.")
    return directory


def org_names_dependency(request: Request) -> OrgNames | None:
    """The organization-name lookup of WorkOS, or None when authentication is off (the screen then shows ids)."""
    return getattr(request.app.state, "org_names", None)


def org_groups_dependency(request: Request) -> Any:
    """WorkOS groups, available whenever authentication is on."""
    groups = getattr(request.app.state, "org_groups", None)
    if groups is None:
        raise HTTPException(503, "Groups need WorkOS authentication.")
    return groups


def access_model_dependency(request: Request) -> Any:
    """The roles and permissions WorkOS knows, available whenever authentication is on."""
    model = getattr(request.app.state, "access_model", None)
    if model is None:
        raise HTTPException(503, "The access model needs WorkOS authentication.")
    return model


def hitl_ledger_dependency(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[HitlLedger]:
    """The approval-thread ledger of the caller's organization (the verified user's, as the thread ownership is).
    A database outage is a 503 with a retry hint."""
    yield from _open_postgres_dependency(
        lambda: postgres_hitl_ledger(user.tenant_id, settings),
        "The approval ledger is temporarily unavailable. Try again shortly.",
    )


def eval_policy_store_dependency(
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> Iterator[EvalPolicyStore]:
    """The organization's evaluation dataset policies and schedules (PostgreSQL). Database outages return 503."""
    yield from _open_postgres_dependency(
        lambda: postgres_eval_policy_store(tenant_id, settings),
        "Evaluation policies are temporarily unavailable. Try again shortly.",
    )


def blob_store_dependency() -> BlobStore | None:
    """Where originals are kept, or None when the storage overlay is off (DOCUMENT_STORAGE_ENABLED)."""
    return default_blob_store()


def tenant_document_store_dependency(
    tenant_id: Annotated[str, Depends(tenant_id_dependency)],
) -> Iterator[TenantPgVectorStore]:
    with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
        yield store


def hitl_store_dependency() -> Iterator[Any]:
    """Durable idempotency ledger for ``hitl_agent.execute``.

    Must be durable across requests, not a fresh InMemoryStore per call: a
    thread's /propose, /resume, and /rewind calls each arrive as separate
    HTTP requests (often handled by different worker threads), so the guard
    against double-executing an approved action only works if every one of
    those calls shares the same backing store.
    """
    with postgres_long_term_store() as store:
        yield store


@contextmanager
def open_hitl_runtime(tenant_id: str, settings: Settings) -> Iterator[tuple[Any, Any, HitlLedger]]:
    """Open checkpointer, idempotency store, and tenant-scoped approval ledger on the current thread.

    Used by agent endpoints (including SSE streams whose background worker thread can outlive the HTTP
    connection) so DB connections stay bound to the worker thread that executes the graph.
    """
    with (
        postgres_checkpointer() as checkpointer,
        postgres_long_term_store() as store,
        postgres_hitl_ledger(tenant_id, settings) as ledger,
    ):
        yield checkpointer, store, ledger
