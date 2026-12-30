"""FastAPI application exposing chat, agents, evaluation, and health APIs.

Run with ``uvicorn ai_engineer_lab.api.main:app --reload`` from the repo root, or
``python src/ai_engineer_lab/api/main.py`` for a quick local run without auto-reload.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import anyio.to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ai_engineer_lab.api.access_matrix import router as access_matrix_router
from ai_engineer_lab.api.access_model import WorkOSAccessModel
from ai_engineer_lab.api.access_request_routes import (
    apply_pending_grants,
)
from ai_engineer_lab.api.access_request_routes import (
    router as access_request_router,
)
from ai_engineer_lab.api.agent_routes import router as agent_router
from ai_engineer_lab.api.authz_deps import install_authz
from ai_engineer_lab.api.budget_routes import router as budget_router
from ai_engineer_lab.api.channel_routes import router as channel_router
from ai_engineer_lab.api.chat_review_routes import router as chat_review_router
from ai_engineer_lab.api.collection_routes import router as collection_router
from ai_engineer_lab.api.conversation_routes import router as conversation_router
from ai_engineer_lab.api.document_routes import router as document_router
from ai_engineer_lab.api.errors import (
    ExperimentUnavailableError,
    experiment_unavailable_handler,
    provider_problem_handler,
)
from ai_engineer_lab.api.eval_dataset_routes import router as eval_dataset_router
from ai_engineer_lab.api.guardrails import UNTRUSTED_WITHHELD, screen_untrusted
from ai_engineer_lab.api.invitation_routes import router as invitation_router
from ai_engineer_lab.api.job_routes import router as job_router
from ai_engineer_lab.api.metrics import MetricsMiddleware
from ai_engineer_lab.api.metrics import router as metrics_router
from ai_engineer_lab.api.middleware import RateLimitMiddleware, RequestContextMiddleware
from ai_engineer_lab.api.org_directory import WorkOSOrgDirectory
from ai_engineer_lab.api.org_groups import WorkOSOrgGroups
from ai_engineer_lab.api.org_invitations import WorkOSOrgInvitations
from ai_engineer_lab.api.org_names import WorkOSOrgNames
from ai_engineer_lab.api.org_routes import router as org_router
from ai_engineer_lab.api.platform_drift_routes import router as platform_drift_router
from ai_engineer_lab.api.platform_invitation_routes import router as platform_invitation_router
from ai_engineer_lab.api.platform_limits_routes import router as platform_limits_router
from ai_engineer_lab.api.platform_organization_routes import router as platform_organization_router
from ai_engineer_lab.api.platform_routes import router as platform_router
from ai_engineer_lab.api.platform_usage_routes import router as platform_usage_router
from ai_engineer_lab.api.prompt_lab_routes import router as prompt_lab_router
from ai_engineer_lab.api.prompt_routes import router as prompt_router
from ai_engineer_lab.api.rate_limit import redis_token_budget_tracker, state_redis
from ai_engineer_lab.api.routes import router
from ai_engineer_lab.api.schema_warmup import warm_up_schemas
from ai_engineer_lab.api.slo import router as slo_router
from ai_engineer_lab.api.usage_routes import router as usage_router
from ai_engineer_lab.api.workspace_routes import router as workspace_router
from ai_engineer_lab.authentication.middleware import AuthenticationMiddleware
from ai_engineer_lab.authentication.routes import router as auth_router
from ai_engineer_lab.authentication.service import AuthService
from ai_engineer_lab.authz import RoleBackend, set_backend
from ai_engineer_lab.authz.actions import ResourceType
from ai_engineer_lab.authz.conversation_access import WorkOSConversationAccess
from ai_engineer_lab.authz.conversation_backend import ConversationBackend
from ai_engineer_lab.authz.resource_access import (
    AGENT,
    CHANNEL,
    COLLECTION,
    PROJECT,
    WorkOSResourceAccess,
)
from ai_engineer_lab.authz.resource_backend import ResourceBackend
from ai_engineer_lab.authz.workos_http import WorkOSHttp
from ai_engineer_lab.clients.provider_limits import PROVIDER_ERRORS, configure_limit_checker
from ai_engineer_lab.clients.web_search import configure_untrusted_screener
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.sentry import init_sentry
from ai_engineer_lab.core.switches import configure_redis_client_factory
from ai_engineer_lab.persistence.usage_ledger import close_usage_pools


def _check_provider_limits_via_redis(endpoint: Any) -> Any:
    with redis_token_budget_tracker() as tracker:
        return tracker.provider_denial(
            endpoint.name,
            rpm=endpoint.rpm,
            tpm=endpoint.tpm,
            input_tpm=endpoint.input_tpm,
            output_tpm=endpoint.output_tpm,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_limit_checker(_check_provider_limits_via_redis)
    configure_untrusted_screener(screen_untrusted, withheld_message=UNTRUSTED_WITHHELD)
    configure_redis_client_factory(lambda _settings: state_redis())
    try:
        async with _serve(app):
            yield
    finally:
        configure_redis_client_factory(None)
        configure_limit_checker(None)
        configure_untrusted_screener(None)
        # The usage ledger's own small pool (persistence/usage_ledger.py); a no-op when no request ever opened it.
        await anyio.to_thread.run_sync(close_usage_pools)


def _clear_auth_state(app: FastAPI) -> None:
    app.state.auth = None
    app.state.conversation_access = None
    app.state.project_access = None
    app.state.collection_access = None
    app.state.channel_access = None
    app.state.agent_access = None
    app.state.org_directory = None
    app.state.org_names = None
    app.state.access_model = None
    app.state.org_groups = None
    app.state.org_invitations = None
    app.state.on_profile_loaded = None


async def _init_auth_state(
    app: FastAPI, auth: AuthService, settings: Any, stack: AsyncExitStack
) -> None:
    open_store = getattr(auth.store, "open", None)
    if open_store is not None:
        await open_store()
    await auth.store.setup()
    app.state.auth = auth
    timeout = settings.workos_authz_timeout_seconds
    app.state.org_directory = WorkOSOrgDirectory(auth.client, timeout=timeout)
    app.state.org_names = WorkOSOrgNames(auth.client, timeout=timeout)
    app.state.access_model = WorkOSAccessModel(auth.client, timeout=timeout)
    app.state.org_invitations = WorkOSOrgInvitations(auth.client, timeout=timeout)
    # Groups are not in the pinned SDK, so they use a small HTTP client (authz/workos_http.py).
    http: WorkOSHttp | None = None
    key = getattr(settings, "workos_api_key", None)
    if key is not None and key.get_secret_value():
        http = WorkOSHttp(key.get_secret_value(), timeout=timeout)
        stack.push_async_callback(http.close)
        app.state.org_groups = WorkOSOrgGroups(http, timeout=timeout)
    accesses: dict[ResourceType, Any] = {}
    if settings.conversation_sharing_enabled:
        access = WorkOSConversationAccess(auth.client, timeout=timeout, http=http)
        app.state.conversation_access = access
        accesses[ResourceType.CONVERSATION] = access
    if settings.workspaces_enabled:
        app.state.on_profile_loaded = apply_pending_grants
        app.state.project_access = WorkOSResourceAccess(
            auth.client, PROJECT, timeout=timeout, http=http
        )
        app.state.collection_access = WorkOSResourceAccess(
            auth.client, COLLECTION, timeout=timeout, http=http
        )
        app.state.channel_access = WorkOSResourceAccess(
            auth.client, CHANNEL, timeout=timeout, http=http
        )
        app.state.agent_access = WorkOSResourceAccess(
            auth.client, AGENT, timeout=timeout, http=http
        )
        accesses[ResourceType.PROJECT] = app.state.project_access
        accesses[ResourceType.COLLECTION] = app.state.collection_access
        accesses[ResourceType.CHANNEL] = app.state.channel_access
        accesses[ResourceType.AGENT] = app.state.agent_access
    if set(accesses) == {ResourceType.CONVERSATION}:
        set_backend(ConversationBackend(accesses[ResourceType.CONVERSATION]))
    elif accesses:
        set_backend(ResourceBackend(accesses))


@asynccontextmanager
async def _serve(app: FastAPI) -> AsyncIterator[None]:
    _clear_auth_state(app)
    settings = get_settings()
    if settings.schema_warmup_on_startup:
        # Blocking psycopg work, kept off the event loop. Best-effort: it logs
        # and returns rather than failing startup (see src/ai_engineer_lab/api/schema_warmup.py).
        await anyio.to_thread.run_sync(warm_up_schemas)
    if not settings.auth_enabled:
        yield
        return
    auth = AuthService(settings)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(auth.close)
        try:
            await _init_auth_state(app, auth, settings, stack)
            yield
        finally:
            set_backend(RoleBackend())
            _clear_auth_state(app)


init_sentry(get_settings(), service="api")
app = FastAPI(title="ai-engineer-lab API", lifespan=lifespan)
app.add_exception_handler(ExperimentUnavailableError, experiment_unavailable_handler)
# A model that is busy or not answering is a 429 or 503 with Retry-After, not a 500 (clients/provider_limits.py).
for _provider_error in PROVIDER_ERRORS:
    app.add_exception_handler(_provider_error, provider_problem_handler)
app.include_router(router)
app.include_router(eval_dataset_router)
app.include_router(slo_router)
app.include_router(auth_router)
app.include_router(document_router)
app.include_router(collection_router)
app.include_router(workspace_router)
app.include_router(channel_router)
app.include_router(access_matrix_router)
app.include_router(invitation_router)
app.include_router(access_request_router)
app.include_router(chat_review_router)
app.include_router(job_router)
app.include_router(conversation_router)
app.include_router(org_router)
app.include_router(budget_router)
app.include_router(usage_router)
app.include_router(platform_router)
app.include_router(platform_drift_router)
app.include_router(platform_usage_router)
app.include_router(platform_limits_router)
app.include_router(platform_invitation_router)
app.include_router(platform_organization_router)
app.include_router(prompt_lab_router)
app.include_router(prompt_router)
app.include_router(agent_router)
app.include_router(metrics_router)
install_authz(app)

# add_middleware() prepends internally, and the stack wraps in reverse order,
# so the *last* middleware added ends up outermost (runs first per request).
# AuthenticationMiddleware runs first to establish a verified identity.
# RequestContextMiddleware must run before RateLimitMiddleware, since the
# latter reads request.state.user_id that the former assigns. CORSMiddleware
# must be outermost of all so it can attach CORS headers to every response,
# including a 429 from RateLimitMiddleware, and intercept preflight OPTIONS
# requests before they reach anything else. MetricsMiddleware only observes (it
# never alters a request or response), so it sits outside everything to count
# auth rejections and preflights too.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(AuthenticationMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(MetricsMiddleware)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8001)
