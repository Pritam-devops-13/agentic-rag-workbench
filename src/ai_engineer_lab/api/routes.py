"""Chat, agent, evaluation, health, budget, and HITL HTTP routes.

Uses FastAPI's native SSE support (``fastapi.sse.EventSourceResponse`` / ``ServerSentEvent``) for
chat and agent streams, splits evaluation into ``/eval/scorers`` and ``/eval/judge`` (plus
``/eval/judge/stream``), and requires explicit ``Action.*`` authorization on every route except
public ``/health`` and ``/livez``. OpenAI streaming parameter negotiation lives in
``clients/openai_stream.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, nullcontext, suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict, cast

import anyio.from_thread
import anyio.to_thread
import mlflow
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from langgraph.errors import EmptyInputError
from langgraph.store.base import BaseStore
from langgraph.types import Command, Interrupt
from mlflow.entities import SpanType
from mlflow.entities.trace_location import MlflowExperimentLocation
from openai import OpenAI
from pydantic import BaseModel, Field
from starlette.requests import Request

from ai_engineer_lab.agents.catalog import get_catalog
from ai_engineer_lab.agents.policy import RunPolicy
from ai_engineer_lab.agents.spec import InvalidAgentSpec
from ai_engineer_lab.api.agent_access import live_run_policy, visible_names
from ai_engineer_lab.api.agent_stream_limiter import (
    AGENT_STREAMS_BUSY,
    AgentStreamLimiter,
)
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.authz_resources import (
    budget_resource,
    hitl_thread_from_body,
    hitl_thread_from_query,
)
from ai_engineer_lab.api.chat_history import ChatHistoryRefused, ChatHistorySession, bounded_trace
from ai_engineer_lab.api.chat_schemas import (
    ChatModels,
    ChatRequest,
    ChatTurn,
    SessionId,
    StyleSelectionMixin,
)
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency,
    cache_dependency,
    eval_search_dependency,
    feedback_store_dependency,
    hitl_checkpointer_dependency,
    hitl_ledger_dependency,
    hitl_store_dependency,
    llm_client_dependency,
    open_hitl_runtime,
    settings_dependency,
)
from ai_engineer_lab.api.guardrail_metrics import AGENT_RUN_CANCELLED, AGENT_RUN_DEADLINE
from ai_engineer_lab.api.guardrails import (
    WITHHELD,
    OutputFilter,
    redact_input,
    redact_turns,
    screen_input,
    screen_untrusted,
)
from ai_engineer_lab.api.health_routes import (
    HealthDetailsResponse,
    HealthResponse,
    LivezResponse,
    health,
    health_details,
    livez,
)
from ai_engineer_lab.api.health_routes import (
    check_dependencies as _check_dependencies,
)
from ai_engineer_lab.api.health_routes import (
    router as health_router,
)
from ai_engineer_lab.api.identity import user_email
from ai_engineer_lab.api.limits_enforcement import enforce_limits, model_settings_dependency
from ai_engineer_lab.api.metrics import record_chat_outcome
from ai_engineer_lab.api.middleware import Reservation, hold_until_run_ends
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker, record_tokens, state_redis
from ai_engineer_lab.api.run_control import (
    RunControl,
    new_run_id,
    run_control_or_none,
    stoppable_run,
)
from ai_engineer_lab.authz import (
    Action,
    AuthenticatedUser,
    AuthzContext,
    Resource,
    ResourceType,
    authorize,
)
from ai_engineer_lab.authz.ownership import forget_thread_owner, record_thread_owner
from ai_engineer_lab.authz.sync import grant_sync
from ai_engineer_lab.caching.cache import CacheEntry, MultiTierCache
from ai_engineer_lab.clients.chat_history import (
    MAX_HISTORY_CHARS as MAX_HISTORY_CHARS,
)
from ai_engineer_lab.clients.chat_history import (
    MAX_HISTORY_TURNS as MAX_HISTORY_TURNS,
)
from ai_engineer_lab.clients.chat_history import (
    MAX_TURN_CHARS as MAX_TURN_CHARS,
)
from ai_engineer_lab.clients.llm import (
    model_ids,
    resolve_llm_model,
    takes_stream_options,
    use_llm_model,
)
from ai_engineer_lab.clients.openai_stream import (
    open_stream as _open_stream,
)
from ai_engineer_lab.clients.provider_limits import ProviderProblem, provider_problem
from ai_engineer_lab.clients.style_call import (
    incomplete_reason as _incomplete_reason,
)
from ai_engineer_lab.clients.style_call import (
    refused_temperature_with_top_p as _refused_temperature_with_top_p,
)
from ai_engineer_lab.clients.style_call import (
    style_kwargs as _style_kwargs,
)
from ai_engineer_lab.clients.usage import measure
from ai_engineer_lab.clients.web_search import (
    SWITCHED_OFF_MESSAGE,
    WebSearchNotAvailable,
    collect_web_search,
    count_links_removed,
    hosts_of,
    neutralize_links,
    record_web_search,
    redacted_queries,
    searchable_endpoints,
    web_answer,
    web_search_enabled,
)
from ai_engineer_lab.core.agent_events import emit_agent_event, listen_to_agent
from ai_engineer_lab.core.cancellation import RUN_CANCELLED, RunCancelled
from ai_engineer_lab.core.cancellation import checkpoint as cancellation_checkpoint
from ai_engineer_lab.core.config import GatewayEndpoint, Settings
from ai_engineer_lab.core.deadline import RUN_TIMED_OUT, DeadlineExceeded, run_deadline
from ai_engineer_lab.core.logging_config import log_request
from ai_engineer_lab.core.pricing import cost_usd, search_cost_usd
from ai_engineer_lab.core.reply_style import ReplyStyle, resolve_style, use_reply_style
from ai_engineer_lab.datasets.mlflow_eval_datasets import (
    build_review_rows,
    get_or_create_dataset,
    sync_qa_dataset,
)
from ai_engineer_lab.evaluation.feedback_store import FeedbackStore
from ai_engineer_lab.evaluation.guardrails import (
    check_content_safety,
    check_prompt_injection,
    redact_sensitive_info,
)
from ai_engineer_lab.evaluation.judge import (
    detect_drift,
    judge_samples,
    log_judge_summary,
    sample_production_traces,
)
from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset
from ai_engineer_lab.evaluation.retrieval_eval import RetrievalQuery, run_retrieval_eval
from ai_engineer_lab.graphs import agent
from ai_engineer_lab.graphs.context import format_context, select_turns
from ai_engineer_lab.graphs.hitl_agent import build_graph as build_hitl_graph
from ai_engineer_lab.graphs.hitl_retention import forget_idempotency, maybe_expire
from ai_engineer_lab.graphs.model_routing import route_agent_model
from ai_engineer_lab.graphs.state import AgentState
from ai_engineer_lab.graphs.supervisor import (
    SupervisorState,
    build_supervisor_graph,
    run_supervisor,
)
from ai_engineer_lab.graphs.time_travel import list_checkpoints, rewind
from ai_engineer_lab.graphs.tools import TOOLS
from ai_engineer_lab.persistence.hitl_ledger import Actor, HitlLedger, HitlThread, normalize_status
from ai_engineer_lab.persistence.usage_ledger import (
    UsageEvent,
    event_for_call,
    events_from_meter,
)
from ai_engineer_lab.prompts.provenance import stage_prompt_tags
from ai_engineer_lab.rag.hybrid_search import HybridSearch
from ai_engineer_lab.tracking.costs import CostProjection, project_monthly_cost
from ai_engineer_lab.tracking.experiments import (
    EXPERIMENT_AGENT,
    EXPERIMENT_CHAT,
    EXPERIMENT_EVAL_DATASETS,
    EXPERIMENT_EVAL_JUDGE,
    EXPERIMENT_EVAL_RETRIEVAL,
    EXPERIMENT_EVAL_SCORERS,
    org_experiment,
)
from ai_engineer_lab.tracking.node_spans import TOKEN_USAGE_ATTRIBUTE, token_usage, use_redactor

CHAT_DISCLAIMER = "AI-generated — verify before relying on this for high-stakes decisions."
CHAT_PATH = "/chat"
CHAT_TOTAL_TOKENS_ATTR = "chat.total_tokens"
REQUEST_ID_ATTR = "request.id"
SESSION_REQUIRED = "An authenticated session is required."

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(health_router)


# ── /health (re-exported from api/health_routes.py) ──────────────────────────
_REEXPORTED_HEALTH = (
    HealthResponse,
    HealthDetailsResponse,
    LivezResponse,
    _check_dependencies,
    health,
    health_details,
    livez,
)


# ── /chat (schemas re-exported from api/chat_schemas.py) ─────────────────────
_REEXPORTED_CHAT_SCHEMAS = (ChatTurn, ChatRequest, ChatModels, SessionId, StyleSelectionMixin)


def _user_tags(user_email: str | None) -> dict[str, str]:
    return {"user.email": user_email} if user_email else {}


def _session_metadata(session_id: str | None) -> dict[str, str]:
    return {"mlflow.trace.session": session_id} if session_id else {}


def _estimate_tokens(text: str) -> int:
    """Rough chars/4 token estimate — no tokenizer dependency, same spirit as
    this project's other lightweight non-ML metrics (Jaccard overlap, etc.)."""
    return len(text) // 4


def _done_payload(answer: str, **extra: Any) -> dict[str, Any]:
    """Shared by both the cache-hit and live-generation success paths, so
    the safety flag and disclaimer are computed exactly once, consistently."""
    safety = check_content_safety(answer)
    return {
        "safety_flagged": safety.flagged,
        "safety_categories": safety.categories,
        "notice": CHAT_DISCLAIMER,
        **extra,
    }


def _token_usage(total: int, split: tuple[int, int] | None) -> dict[str, int]:
    """The usage MLflow reads from a span; the split is 0/0 when only a total is known."""
    prompt, completion = split or (0, 0)
    return {"input_tokens": prompt, "output_tokens": completion, "total_tokens": total}


@dataclass(frozen=True)
class _ChatRecord:
    model: str
    question: str
    answer: str
    ttft_ms: float
    latency_s: float
    total_tokens: int
    tokens_estimated: bool
    request_id: str
    user_id: str
    started_ns: int
    ended_ns: int
    token_split: tuple[int, int] | None = None
    session_id: str | None = None
    user_email: str | None = None
    history_turns: int = 0
    style: ReplyStyle | None = None
    ignored_settings: list[str] | None = None
    history: list[dict[str, str]] | None = None
    conversation_id: str | None = None
    cost: float | None = None
    sources: list[dict[str, str]] | None = None
    web_searches: int | None = None
    web_queries: list[str] | None = None
    web_returned: list[dict[str, str]] | None = None


def _chat_run_params(entry: _ChatRecord, redacted_question: str) -> dict[str, Any]:
    params: dict[str, Any] = {
        "model": entry.model,
        "question": redacted_question,
        "token_source": "estimate" if entry.tokens_estimated else "provider",
    }
    if entry.web_searches is not None:
        params["web_search"] = "true"
    # How the person asked it to answer, and exactly what was sent: an answer cannot be compared with
    # another without knowing this. Nothing is logged for a request that asked for no style.
    if entry.style is not None:
        params["reply_style"] = entry.style.name
        params.update(entry.style.kwargs())
    return params


def _chat_run_metrics(entry: _ChatRecord) -> dict[str, float]:
    metrics: dict[str, float] = {
        "ttft_ms": entry.ttft_ms,
        "latency_s": round(entry.latency_s, 3),
        "total_tokens": float(entry.total_tokens),
    }
    if entry.web_searches is not None:
        metrics["web_searches"] = float(entry.web_searches)
    # What this answer cost, in US dollars, when the provider's token split and a price are known (unknown is
    # not zero: nothing is logged without both). The organization's own total is in the usage ledger.
    if entry.cost is not None:
        metrics["cost_usd"] = entry.cost
    return metrics


def _chat_span_attributes(entry: _ChatRecord) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "chat.model": entry.model,
        "chat.ttft_ms": entry.ttft_ms,
        "chat.latency_s": round(entry.latency_s, 3),
        CHAT_TOTAL_TOKENS_ATTR: entry.total_tokens,
        "chat.history_turns": entry.history_turns,
        # the attribute MLflow sums into the trace's Tokens column
        "mlflow.chat.tokenUsage": _token_usage(entry.total_tokens, entry.token_split),
        REQUEST_ID_ATTR: entry.request_id,
    }
    if entry.web_searches is not None:
        attributes["chat.web_searches"] = entry.web_searches
    if entry.web_queries:
        attributes["chat.web_queries"] = " | ".join(entry.web_queries)[:1000]
    if entry.cost is not None:
        attributes["chat.cost_usd"] = entry.cost
    if entry.style is not None:
        attributes["chat.reply_style"] = entry.style.name
    if entry.ignored_settings:
        attributes["chat.ignored_settings"] = ",".join(entry.ignored_settings)
    return attributes


def _record_chat(
    settings: Settings,
    tenant_id: str | None,
    entry: _ChatRecord,
) -> dict[str, str]:
    """Record one finished chat as a run and a trace in the organization's chat experiment.

    A single synchronous burst after the last token has been sent, so nothing yields while the
    organization's workspace is held (see ``org_experiment``). Only redacted text is stored; the
    live conversation itself is never altered. The user already has the answer, so a tracking
    failure is logged and not shown to them.
    """
    redacted_question = redact_sensitive_info(entry.question).redacted_text
    redacted_answer = redact_sensitive_info(entry.answer).redacted_text
    # Only redacted text is stored, for the earlier turns as for this one.
    redacted_history = [
        {"role": turn["role"], "content": redact_sensitive_info(turn["content"]).redacted_text}
        for turn in entry.history or []
    ]
    turn = len(redacted_history) // 2 + 1
    try:
        with org_experiment(settings, tenant_id, EXPERIMENT_CHAT) as (workspace, experiment_id):
            with mlflow.start_run(experiment_id=experiment_id, run_name="chat") as run:
                mlflow.log_params(_chat_run_params(entry, redacted_question))
                mlflow.log_metrics(_chat_run_metrics(entry))
                mlflow.log_text(redacted_answer, "response.txt")
                if entry.web_searches is not None:
                    # What the model searched for (redacted), every page the searches returned, and the ones the answer cites.
                    mlflow.log_dict(
                        {
                            "searches": entry.web_searches,
                            "queries": entry.web_queries or [],
                            "returned": entry.web_returned or [],
                            "cited": entry.sources or [],
                        },
                        "web_search.json",
                    )
                # The conversation this answer belongs to, as the model saw it: the earlier turns, this question and its answer.
                mlflow.log_dict(
                    {
                        "conversation_id": entry.conversation_id,
                        "turn": turn,
                        "history": redacted_history,
                        "question": redacted_question,
                        "answer": redacted_answer,
                        **({"sources": entry.sources} if entry.sources else {}),
                    },
                    "conversation.json",
                )
            tags: dict[str, str] = {"application": "chat", **_user_tags(entry.user_email)}
            if entry.web_searches is not None:
                tags["web_search"] = "true"
            if workspace:
                tags["workspace"] = workspace
            if entry.conversation_id:
                tags["conversation_id"] = entry.conversation_id
            span = mlflow.start_span_no_context(
                name="chat",
                span_type=SpanType.CHAIN,
                inputs={
                    "question": redacted_question,
                    "model": entry.model,
                    "history": redacted_history,
                    "turn": turn,
                },
                attributes=_chat_span_attributes(entry),
                tags=tags,
                metadata={"mlflow.trace.user": entry.user_id, **_session_metadata(entry.session_id)},
                experiment_id=experiment_id,
                start_time_ns=entry.started_ns,
            )
            span.end(outputs={"answer": redacted_answer}, end_time_ns=entry.ended_ns)
            run_id = getattr(getattr(run, "info", None), "run_id", None)
            trace_id = getattr(span, "trace_id", None)
            out: dict[str, str] = {}
            if run_id:
                out["run_id"] = str(run_id)
            if trace_id:
                out["trace_id"] = str(trace_id)
            return out
    except Exception:
        logger.exception("chat: could not record the run in MLflow (request %s)", entry.request_id)
    return {}


def _guardrail_meta(output: OutputFilter) -> dict[str, Any]:
    """What the output guardrails did to this answer, for the saved message (nothing when they did nothing)."""
    meta = output.report.as_metadata()
    return {"guardrails": meta} if meta else {}


def _save_turn(
    session: ChatHistorySession | None, question: str, answer: str, metadata: dict[str, Any]
) -> dict[str, Any]:
    """What a saved conversation adds to the ``done`` event (nothing when the chat is not being saved)."""
    if session is None:
        return {}
    metadata = {
        **{key: value for key, value in metadata.items() if value is not None},
        "safety_flagged": check_content_safety(answer).flagged,
    }
    return session.save(question, answer, source="chat", answer_metadata=metadata)


_STREAM_CHAT_OPTIONS = frozenset(
    {"session_id", "user_email", "history", "history_session", "style", "web_search"}
)


def _blocked_chat_event(
    verdict: Any, *, request_id: str, user_id: str, model: str, settings: Settings
) -> ServerSentEvent:
    # Runs before any gateway call — unlike output safety, this can be a
    # real block, not just a flag: no tokens generated, no cost, no
    # partial content ever streamed.
    log_request(
        request_id=request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=200,
        latency_ms=0.0,
        tokens=0,
        user_id=user_id,
    )
    record_chat_outcome("blocked", model, settings)
    return ServerSentEvent(
        event="blocked",
        data={
            "reason": verdict.reason,
            # What matched is shown for an injection (as it always was), not for an unsafe request.
            "matched_patterns": verdict.matched_patterns
            if verdict.reason == "prompt_injection"
            else [],
            "explanation": verdict.explanation,
            "categories": verdict.categories,
            # The plain refusal, or for a person writing about harming themselves a message that points to help.
            "message": verdict.message,
        },
    )


def _prepare_chat_cache(
    tenant_id: str | None,
    model: str,
    model_question: str,
    *,
    use_cache: bool,
    history: list[dict[str, str]],
    style: ReplyStyle | None,
) -> tuple[bool, dict[str, str], str]:
    # An organization's answers are its own: the question can carry its data, and the semantic tier answers a question
    # that is merely close to one asked before, so without the organization in the key and the scope, one organization
    # could be served another's answer (and could tell, from a hit, that the other had asked). "-" is local development
    # without sign-in, which has no organization.
    cache_owner = tenant_id or "-"
    cache_request = {"tenant": cache_owner, "model": model, "question": model_question}
    # An answer that depends on earlier turns cannot be shared through a cache keyed on the
    # question alone, so a conversation with history bypasses it.
    cache_enabled = use_cache and not history
    # A person's reply style changes the answer, so it is part of what is cached; one meant to vary is not cached at all.
    if style is not None:
        cache_request["style"] = style.cache_key()
        cache_enabled = cache_enabled and style.cacheable
    cache_scope = (
        f"{cache_owner}|{model}"
        if style is None
        else f"{cache_owner}|{model}|{style.cache_key()}"
    )
    return cache_enabled, cache_request, cache_scope


def _lookup_cache_hit(
    cache: MultiTierCache | None,
    use_cache: bool,
    cache_request: dict[str, str],
    model_question: str,
    cache_scope: str,
) -> Any:
    if cache is None or not use_cache:
        return None
    hit = cache.lookup(cache_request, semantic_query=model_question, semantic_scope=cache_scope)
    # An empty entry (stored before empty answers were kept out of the cache) is no answer: ask the model again.
    if hit is not None and hit.entry.response.strip():
        return hit
    return None


def _emit_cached_chat(
    hit: Any,
    *,
    question: str,
    model: str,
    settings: Settings,
    request_id: str,
    user_id: str,
    output: OutputFilter,
    history_session: ChatHistorySession | None,
    redaction_note: dict[str, Any],
) -> Iterator[ServerSentEvent]:
    answer = output.apply(
        hit.entry.response
    )  # an entry cached before the filter was on is cleaned too
    tokens = _estimate_tokens(question) + _estimate_tokens(answer)
    log_request(
        request_id=request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=200,
        latency_ms=0.0,
        tokens=tokens,
        user_id=user_id,
    )
    record_chat_outcome("cached", model, settings, tokens=tokens)
    # A cache hit made no LLM call, so — unlike a real generation —
    # it never counts against the daily token budget. That's the
    # whole point of caching: it's supposed to show up as savings.
    yield ServerSentEvent(event="ttft", data={"ttft_ms": 0.0})
    yield ServerSentEvent(event="token", data={"content": answer})
    saved = _save_turn(
        history_session,
        question,
        answer,
        {
            "model": model,
            "cached": True,
            "cache_source": hit.source,
            "latency_s": 0.0,
            # No model was called: these are estimates of what the question and answer weigh.
            "input_tokens": _estimate_tokens(question),
            "output_tokens": _estimate_tokens(answer),
            "total_tokens": tokens,
            "tokens_estimated": True,
            "cost_usd": 0.0,  # no model was called, so nothing was spent
            **_guardrail_meta(output),
        },
    )
    yield ServerSentEvent(
        event="done",
        data=_done_payload(
            answer,
            latency_s=0.0,
            ttft_ms=0.0,
            cached=True,
            cache_source=hit.source,
            model=model,
            **redaction_note,
            **_guardrail_meta(output),
            **saved,
        ),
    )


@dataclass(frozen=True)
class _LiveChatOutcome:
    question: str
    answer: str
    finish_reason: str | None
    ignored_settings: list[str]
    output_cap: int | None
    model: str
    model_question: str
    history: list[dict[str, str]]
    history_session: ChatHistorySession | None
    style: ReplyStyle | None
    session_id: str | None
    user_email: str | None
    tenant_id: str | None
    user_id: str
    request_id: str
    settings: Settings
    tracker: TokenBudgetTracker | None
    cache: MultiTierCache | None
    use_cache: bool
    cache_request: dict[str, str]
    cache_scope: str
    output: OutputFilter
    redaction_note: dict[str, Any]
    start: float
    started_ns: int
    first_token_at: float | None
    provider_tokens: int | None
    token_split: tuple[int, int] | None


def _split_tokens(
    token_split: tuple[int, int] | None,
) -> tuple[int | None, int | None, tuple[int, int] | None]:
    if token_split and any(token_split):
        return token_split[0], token_split[1], token_split
    return None, None, None


def _finalize_live_chat(ctx: _LiveChatOutcome) -> ServerSentEvent:
    latency_s = time.perf_counter() - ctx.start
    ttft_ms = round((ctx.first_token_at - ctx.start) * 1000, 1) if ctx.first_token_at else -1.0
    ctx.output.flag_unsafe(
        ctx.answer
    )  # already sent: counted and logged, as the safety flag below always was

    # An empty or cut-off answer is told to the person (the done event) and is never what a later question is
    # answered with: it is not cached, and an empty one is not saved to the conversation.
    output_cap = None if "max_tokens" in ctx.ignored_settings else ctx.output_cap
    input_tokens, output_tokens, reported_split = _split_tokens(ctx.token_split)
    incomplete = _incomplete_reason(ctx.answer, ctx.finish_reason, output_cap, output_tokens)
    if ctx.cache is not None and ctx.use_cache and incomplete is None:
        ctx.cache.store(
            ctx.cache_request,
            CacheEntry(response=ctx.answer),
            semantic_query=ctx.model_question,
            semantic_scope=ctx.cache_scope,
        )

    tokens_estimated = ctx.provider_tokens is None
    tokens = (
        _estimate_tokens(ctx.question) + _estimate_tokens(ctx.answer)
        if tokens_estimated
        else ctx.provider_tokens
    )
    assert tokens is not None
    log_request(
        request_id=ctx.request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=200,
        latency_ms=latency_s * 1000,
        tokens=tokens,
        user_id=ctx.user_id,
    )
    record_tokens(
        ctx.tracker,
        ctx.user_id,
        tokens,
        ctx.request_id,
        ctx.tenant_id,
        usage=event_for_call(
            ctx.settings,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            model=ctx.model,
            source="chat",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=tokens,
        ),
    )
    conversation_key = ctx.history_session.key if ctx.history_session is not None else None
    cost = cost_usd(ctx.settings, ctx.model, *reported_split) if reported_split else None
    recorded = _record_chat(
        ctx.settings,
        ctx.tenant_id,
        _ChatRecord(
            model=ctx.model,
            question=ctx.question,
            answer=ctx.answer,
            ttft_ms=ttft_ms,
            latency_s=latency_s,
            total_tokens=tokens,
            tokens_estimated=tokens_estimated,
            token_split=reported_split,
            session_id=conversation_key or ctx.session_id,
            user_email=ctx.user_email,
            history_turns=len(ctx.history),
            style=ctx.style,
            ignored_settings=ctx.ignored_settings,
            history=ctx.history,
            conversation_id=conversation_key,
            cost=cost,
            request_id=ctx.request_id,
            user_id=ctx.user_id,
            started_ns=ctx.started_ns,
            ended_ns=time.time_ns(),
        ),
    )
    record_chat_outcome("done", ctx.model, ctx.settings, tokens=tokens)
    saved = _save_turn(
        ctx.history_session if incomplete != "empty" else None,
        ctx.question,
        ctx.answer,
        {
            "model": ctx.model,
            "cached": False,
            "latency_s": round(latency_s, 3),
            "ttft_ms": ttft_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": cost,
            "total_tokens": tokens,
            "tokens_estimated": tokens_estimated,
            **recorded,
            **_guardrail_meta(ctx.output),
        },
    )
    if incomplete == "empty" and ctx.history_session is not None:
        saved = {"history_saved": False}
    return ServerSentEvent(
        event="done",
        data=_done_payload(
            ctx.answer,
            latency_s=round(latency_s, 3),
            ttft_ms=ttft_ms,
            cached=False,
            model=ctx.model,
            total_tokens=tokens,
            tokens_estimated=tokens_estimated,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            incomplete=incomplete,
            output_cap=output_cap,
            style=ctx.style.name if ctx.style else None,
            ignored_settings=ctx.ignored_settings,
            history_turns=len(ctx.history),
            **ctx.redaction_note,
            **_guardrail_meta(ctx.output),
            **saved,
        ),
    )


def _handle_stream_error(
    exc: Exception,
    *,
    partial: str,
    stream_ended: bool,
    style: ReplyStyle | None,
    interrupted_ctx: _InterruptedChat,
) -> ServerSentEvent:
    # A model that is busy or not answering is an expected condition, not a bug: it is told with a time to retry.
    problem = provider_problem(exc)
    if problem is None:
        logger.exception("chat: generation failed (request %s)", interrupted_ctx.request_id)
    else:
        logger.warning(
            "chat: the model is %s (request %s): %s",
            problem.kind,
            interrupted_ctx.request_id,
            type(exc).__name__,
        )
    if partial and not stream_ended:
        # Some of the answer has already reached the person, so this is not "the model could not answer": it is an answer that
        # broke off. What they were sent is kept (and counted, and saved), and they are told it is partial.
        return _interrupted_chat(problem, interrupted_ctx)
    log_request(
        request_id=interrupted_ctx.request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=problem.status if problem else 500,
        latency_ms=(time.perf_counter() - interrupted_ctx.start) * 1000,
        tokens=0,
        user_id=interrupted_ctx.user_id,
    )
    record_chat_outcome("error", interrupted_ctx.model, interrupted_ctx.settings)
    if problem is not None:
        return ServerSentEvent(
            event="error",
            data={
                "message": problem.message,
                "status": problem.status,
                "retry_after": problem.retry_after,
            },
        )
    # A provider that refuses the person's own settings (some accept only one of temperature and top p) is told plainly.
    refused = (
        style is not None
        and style.name == "custom"
        and _refused_temperature_with_top_p(exc, f"{exc} {getattr(exc, 'body', '')}".lower())
    )
    message = (
        "The model did not accept those settings. Try a preset, or change only one of creativity and variety."
        if refused
        else f"The model could not answer. Reference: {interrupted_ctx.request_id}"
    )
    return ServerSentEvent(event="error", data={"message": message})


@dataclass
class _StreamState:
    start: float
    first_token_at: float | None = None
    answer_parts: list[str] = field(default_factory=list)
    finish_reason: str | None = None
    provider_tokens: int | None = None
    token_split: tuple[int, int] | None = None
    stream_ended: bool = False


def _pump_stream_chunks(
    stream: Any, output: OutputFilter, state: _StreamState
) -> Iterator[ServerSentEvent]:
    for chunk in stream:
        if chunk.usage is not None:
            state.provider_tokens = chunk.usage.total_tokens
            state.token_split = (
                getattr(chunk.usage, "prompt_tokens", None) or 0,
                getattr(chunk.usage, "completion_tokens", None) or 0,
            )
        if not chunk.choices:
            continue  # The last chunk carries only the usage and has no choices.
        choice = chunk.choices[0]
        state.finish_reason = getattr(choice, "finish_reason", None) or state.finish_reason
        delta = choice.delta.content
        if not delta:
            continue
        if state.first_token_at is None:
            state.first_token_at = time.perf_counter()
            yield ServerSentEvent(
                event="ttft", data={"ttft_ms": round((state.first_token_at - state.start) * 1000, 1)}
            )
        safe = output.feed(delta)
        if safe:
            state.answer_parts.append(safe)
            yield ServerSentEvent(event="token", data={"content": safe})
    tail = output.flush()
    if tail:
        state.answer_parts.append(tail)
        yield ServerSentEvent(event="token", data={"content": tail})
    state.stream_ended = True


def _stream_chat(
    question: str,
    *,
    tenant_id: str | None,
    request_id: str,
    user_id: str,
    settings: Settings,
    llm_client: OpenAI,
    tracker: TokenBudgetTracker | None,
    cache: MultiTierCache | None,
    use_cache: bool,
    model: str,
    **options: Any,
) -> Iterator[ServerSentEvent]:
    unknown = set(options) - _STREAM_CHAT_OPTIONS
    if unknown:
        raise TypeError(f"_stream_chat() got unexpected keyword argument(s): {', '.join(sorted(unknown))}")
    session_id: str | None = options.get("session_id")
    user_email: str | None = options.get("user_email")
    history: list[dict[str, str]] = options.get("history") or []
    history_session: ChatHistorySession | None = options.get("history_session")
    style: ReplyStyle | None = options.get("style")
    web_search: GatewayEndpoint | None = options.get("web_search")

    verdict = screen_input(question, settings, history=history, request_id=request_id)
    if verdict.blocked:
        yield _blocked_chat_event(
            verdict, request_id=request_id, user_id=user_id, model=model, settings=settings
        )
        return
    output = OutputFilter(settings, request_id=request_id)
    model_question, input_redactions = redact_input(question, settings, request_id=request_id)
    model_history = redact_turns(history, settings, request_id=request_id)
    redaction_note = {"input_redactions": input_redactions} if input_redactions else {}

    if web_search is not None:
        yield from _stream_web_chat(
            question,
            _WebChatContext(
                endpoint=web_search,
                tenant_id=tenant_id,
                request_id=request_id,
                user_id=user_id,
                settings=settings,
                tracker=tracker,
                session_id=session_id,
                user_email=user_email,
                history=history,
                history_session=history_session,
                style=style,
                output=output,
                model_question=model_question,
                model_history=model_history,
                input_redactions=input_redactions,
            ),
        )
        return

    cache_enabled, cache_request, cache_scope = _prepare_chat_cache(
        tenant_id, model, model_question, use_cache=use_cache, history=history, style=style
    )
    hit = _lookup_cache_hit(cache, cache_enabled, cache_request, model_question, cache_scope)
    if hit is not None:
        yield from _emit_cached_chat(
            hit,
            question=question,
            model=model,
            settings=settings,
            request_id=request_id,
            user_id=user_id,
            output=output,
            history_session=history_session,
            redaction_note=redaction_note,
        )
        return

    state = _StreamState(start=time.perf_counter())
    started_ns = time.time_ns()
    min_output_tokens = (getattr(settings, "llm_min_output_tokens", None) or {}).get(model)
    output_cap = _style_kwargs(style, min_output_tokens).get("max_tokens")
    try:
        style_msg = [{"role": "system", "content": style.instruction}] if style and style.instruction else []
        messages = [*style_msg, *model_history, {"role": "user", "content": model_question}]
        stream, ignored_settings = _open_stream(
            llm_client,
            model=model,
            messages=messages,
            style=style,
            send_usage=takes_stream_options(settings, model),
            min_output_tokens=min_output_tokens,
        )
        yield from _pump_stream_chunks(stream, output, state)
        yield _finalize_live_chat(
            _LiveChatOutcome(
                question=question,
                answer="".join(state.answer_parts),
                finish_reason=state.finish_reason,
                ignored_settings=ignored_settings,
                output_cap=output_cap,
                model=model,
                model_question=model_question,
                history=history,
                history_session=history_session,
                style=style,
                session_id=session_id,
                user_email=user_email,
                tenant_id=tenant_id,
                user_id=user_id,
                request_id=request_id,
                settings=settings,
                tracker=tracker,
                cache=cache,
                use_cache=cache_enabled,
                cache_request=cache_request,
                cache_scope=cache_scope,
                output=output,
                redaction_note=redaction_note,
                start=state.start,
                started_ns=started_ns,
                first_token_at=state.first_token_at,
                provider_tokens=state.provider_tokens,
                token_split=state.token_split,
            )
        )
    except Exception as exc:
        partial = "".join(state.answer_parts)
        yield _handle_stream_error(
            exc,
            partial=partial,
            stream_ended=state.stream_ended,
            style=style,
            interrupted_ctx=_InterruptedChat(
                partial=partial,
                question=question,
                model=model,
                settings=settings,
                tracker=tracker,
                tenant_id=tenant_id,
                user_id=user_id,
                request_id=request_id,
                start=state.start,
                first_token_at=state.first_token_at,
                provider_tokens=state.provider_tokens,
                token_split=state.token_split,
                history_session=history_session,
            ),
        )


# What a person is told when an answer broke off after they had been sent part of it. The page shows it under the text it kept.
INTERRUPTED_MESSAGE = (
    "The answer was cut off before it finished. What arrived is kept above. "
    "Ask again for a complete answer (it may read differently)."
)


@dataclass(frozen=True)
class _InterruptedChat:
    partial: str
    question: str
    model: str
    settings: Settings
    tracker: TokenBudgetTracker | None
    tenant_id: str | None
    user_id: str
    request_id: str
    start: float
    first_token_at: float | None
    provider_tokens: int | None
    token_split: tuple[int, int] | None
    history_session: ChatHistorySession | None


def _interrupted_chat(
    problem: ProviderProblem | None,
    ctx: _InterruptedChat,
) -> ServerSentEvent:
    """Everything a streamed answer that broke off after output was sent leaves behind, and the event that says so.

    The provider produced (and bills) those tokens whether or not the stream finished, so they are counted where a finished
    answer's are: the daily budget and quota, the usage ledger (as an estimate when the provider reported no usage before it
    broke, which is the usual case), and the chat metrics, under their own outcome ``interrupted`` so that a stream that breaks
    halfway can be told from one that never started (``error``). What the person was sent is saved to the conversation, flagged
    ``interrupted``, so a reload shows what they saw and the next question has it as context. It is not cached and not traced
    as a chat: it is not an answer anyone should be given again.

    The event is the ``error`` event with ``interrupted: true``, not a new event name: a page that has not been updated still
    shows an error, where an unknown event would be ignored and a cut-off answer would look finished. Called from inside the
    ``except`` that caught the failure; the two steps that touch a store (counting the tokens, saving the turn) do not raise."""
    latency_s = time.perf_counter() - ctx.start
    ttft_ms = round((ctx.first_token_at - ctx.start) * 1000, 1) if ctx.first_token_at else -1.0
    split = ctx.token_split if ctx.token_split and any(ctx.token_split) else None
    tokens_estimated = ctx.provider_tokens is None
    tokens = (
        _estimate_tokens(ctx.question) + _estimate_tokens(ctx.partial)
        if ctx.provider_tokens is None
        else ctx.provider_tokens
    )
    status = problem.status if problem else 500
    log_request(
        request_id=ctx.request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=status,
        latency_ms=latency_s * 1000,
        tokens=tokens,
        user_id=ctx.user_id,
    )
    record_tokens(
        ctx.tracker,
        ctx.user_id,
        tokens,
        ctx.request_id,
        ctx.tenant_id,
        usage=event_for_call(
            ctx.settings,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            model=ctx.model,
            source="chat",
            input_tokens=split[0] if split else None,
            output_tokens=split[1] if split else None,
            total_tokens=tokens,
        ),
    )
    record_chat_outcome("interrupted", ctx.model, ctx.settings, tokens=tokens)
    saved: dict[str, Any] = {}
    try:
        saved = _save_turn(
            ctx.history_session,
            ctx.question,
            ctx.partial,
            {
                "model": ctx.model,
                "cached": False,
                "latency_s": round(latency_s, 3),
                "ttft_ms": ttft_ms,
                "input_tokens": split[0] if split else None,
                "output_tokens": split[1] if split else None,
                "total_tokens": tokens,
                "tokens_estimated": tokens_estimated,
                "interrupted": True,
            },
        )
    except Exception as exc:  # the turn is lost, the person is still told what happened
        logger.warning(
            "chat: could not save the interrupted turn (request %s): %s",
            ctx.request_id,
            type(exc).__name__,
        )
        saved = {"history_saved": False} if ctx.history_session is not None else {}
    logger.warning(
        "chat: the answer broke off after %d characters (request %s, ~%d tokens counted)",
        len(ctx.partial),
        ctx.request_id,
        tokens,
    )
    data: dict[str, Any] = {
        "message": INTERRUPTED_MESSAGE,
        "interrupted": True,
        "partial_chars": len(ctx.partial),
        "status": status,
        # What the page's footer shows under an answer, so a cut-off one reads like the others (the tokens may be an estimate).
        "model": ctx.model,
        "total_tokens": tokens,
        "tokens_estimated": tokens_estimated,
        "latency_s": round(latency_s, 3),
        "input_tokens": split[0] if split else None,
        "output_tokens": split[1] if split else None,
        **saved,
    }
    if problem is not None:
        data["retry_after"] = problem.retry_after
    return ServerSentEvent(event="error", data=data)


def _failed_web_chat(
    exc: Exception,
    *,
    endpoint: GatewayEndpoint,
    request_id: str,
    tenant_id: str | None,
    settings: Settings,
    user_id: str,
    start: float,
) -> ServerSentEvent:
    """The ``error`` event for a search call that failed, with its log line, its count and its request log. Called from inside the
    ``except`` that caught ``exc``."""
    model = endpoint.name
    if isinstance(exc, WebSearchNotAvailable):
        status, outcome, data = 422, "refused", {"message": str(exc), "status": 422}
        logger.warning("chat: web search is not available for %s (request %s)", model, request_id)
    elif (problem := provider_problem(exc)) is not None:
        status = problem.status
        outcome = "busy" if status == 429 else "unavailable"
        data = {"message": problem.message, "status": status, "retry_after": problem.retry_after}
        logger.warning(
            "chat: the model is %s (request %s): %s", problem.kind, request_id, type(exc).__name__
        )
    else:
        status, outcome = 500, "error"
        data = {"message": f"The model could not answer. Reference: {request_id}"}
        logger.exception("chat: web search failed (request %s)", request_id)
    record_web_search(
        source="chat",
        endpoint=endpoint,
        outcome=outcome,
        request_id=request_id,
        tenant_id=tenant_id,
        user_id=user_id,
        latency_s=time.perf_counter() - start,
        error=type(exc).__name__,
    )
    log_request(
        request_id=request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=status,
        latency_ms=(time.perf_counter() - start) * 1000,
        tokens=0,
        user_id=user_id,
    )
    record_chat_outcome("error", model, settings)
    return ServerSentEvent(event="error", data=data)


@dataclass(frozen=True)
class _WebChatContext:
    endpoint: GatewayEndpoint
    tenant_id: str | None
    request_id: str
    user_id: str
    settings: Settings
    tracker: TokenBudgetTracker | None
    session_id: str | None
    user_email: str | None
    history: list[dict[str, str]]
    history_session: ChatHistorySession | None
    style: ReplyStyle | None
    output: OutputFilter
    model_question: str | None = None
    model_history: list[dict[str, str]] | None = None
    input_redactions: int = 0


def _apply_web_answer_guards(
    found: Any, ctx: _WebChatContext
) -> tuple[str, bool, list[dict[str, str]]]:
    # The whole answer is in hand before anything is sent, so an unsafe one can be withheld, not only flagged.
    answer = ctx.output.withhold_unsafe(ctx.output.apply(found.text))
    # What came back is content from the web run through a model: one that carries instructions aimed at the assistant is withheld,
    # and a link to a site the search did not return is taken out of what is left (clients/web_search.py: neutralize_links).
    injected = screen_untrusted(
        found.text, ctx.settings, stage="web_answer", request_id=ctx.request_id
    ).blocked
    if injected:
        answer = WITHHELD
    elif not ctx.output.report.withheld:
        answer, links_removed = neutralize_links(answer, hosts_of([*found.sources, *found.returned]))
        count_links_removed("chat", links_removed, request_id=ctx.request_id)
    sources = (
        []
        if (ctx.output.report.withheld or injected)
        else [source.as_dict() for source in found.sources]
    )
    return answer, injected, sources


def _finalize_web_chat(
    question: str,
    ctx: _WebChatContext,
    found: Any,
    answer: str,
    sources: list[dict[str, str]],
    queries: list[str],
    *,
    latency_s: float,
    ttft_ms: float,
    output_cap: int,
    started_ns: int,
) -> ServerSentEvent:
    model = ctx.endpoint.name
    conversation_key = ctx.history_session.key if ctx.history_session is not None else None
    incomplete = _incomplete_reason(answer, found.finish_reason, None, None)
    input_tokens, output_tokens, reported_split = _split_tokens(
        (found.input_tokens, found.output_tokens)
    )
    reported = reported_split is not None
    tokens = found.total_tokens if reported else _estimate_tokens(question) + _estimate_tokens(answer)
    tokens_estimated = not reported
    token_cost = cost_usd(ctx.settings, model, *reported_split) if reported_split else None
    cost = (
        None
        if token_cost is None
        else round(token_cost + search_cost_usd(ctx.settings, model, found.searches), 8)
    )
    log_request(
        request_id=ctx.request_id,
        method="POST",
        path=CHAT_PATH,
        status_code=200,
        latency_ms=latency_s * 1000,
        tokens=tokens,
        user_id=ctx.user_id,
    )
    usage = event_for_call(
        ctx.settings,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        model=model,
        source="chat",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=tokens,
    )
    if cost is not None:
        usage = [replace(event, cost_usd=cost) for event in usage]
    record_tokens(ctx.tracker, ctx.user_id, tokens, ctx.request_id, ctx.tenant_id, usage=usage)
    recorded = _record_chat(
        ctx.settings,
        ctx.tenant_id,
        _ChatRecord(
            model=model,
            question=question,
            answer=answer,
            ttft_ms=ttft_ms,
            latency_s=latency_s,
            total_tokens=tokens,
            tokens_estimated=tokens_estimated,
            token_split=reported_split,
            session_id=conversation_key or ctx.session_id,
            user_email=ctx.user_email,
            history_turns=len(ctx.history),
            style=ctx.style,
            history=ctx.history,
            conversation_id=conversation_key,
            cost=cost,
            sources=sources,
            web_searches=found.searches,
            web_queries=queries,
            web_returned=[page.as_dict() for page in found.returned],
            request_id=ctx.request_id,
            user_id=ctx.user_id,
            started_ns=started_ns,
            ended_ns=time.time_ns(),
        ),
    )
    record_chat_outcome("done", model, ctx.settings, tokens=tokens)
    web_search = {"searches": found.searches, "failed": found.search_failed}
    saved = _save_turn(
        ctx.history_session if incomplete != "empty" else None,
        question,
        answer,
        {
            "model": model,
            "cached": False,
            "latency_s": round(latency_s, 3),
            "ttft_ms": ttft_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": cost,
            "total_tokens": tokens,
            "tokens_estimated": tokens_estimated,
            "web_search": {**web_search, "queries": queries},
            "sources": sources or None,
            **recorded,
            **_guardrail_meta(ctx.output),
        },
    )
    if incomplete == "empty" and ctx.history_session is not None:
        saved = {"history_saved": False}
    extra_redactions = {"input_redactions": ctx.input_redactions} if ctx.input_redactions else {}
    return ServerSentEvent(
        event="done",
        data=_done_payload(
            answer,
            latency_s=round(latency_s, 3),
            ttft_ms=ttft_ms,
            cached=False,
            model=model,
            total_tokens=tokens,
            tokens_estimated=tokens_estimated,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            incomplete=incomplete,
            output_cap=output_cap,
            style=ctx.style.name if ctx.style else None,
            ignored_settings=[],
            history_turns=len(ctx.history),
            web_search=web_search,
            sources=sources,
            **extra_redactions,
            **_guardrail_meta(ctx.output),
            **saved,
        ),
    )


def _stream_web_chat(question: str, ctx: _WebChatContext) -> Iterator[ServerSentEvent]:
    """A chat answer that searched the web (clients/web_search.py), told in the same events as any chat: ``token`` (the whole answer,
    which the screen paces onto the page), ``done`` (with ``sources``, the pages it cites, and ``web_search``) and ``error``. A
    ``status`` event comes first, so the person sees that it is searching: a search takes seconds."""
    model = ctx.endpoint.name
    start = time.perf_counter()
    started_ns = time.time_ns()
    yield ServerSentEvent(event="status", data={"stage": "searching"})
    min_output_tokens = (getattr(ctx.settings, "llm_min_output_tokens", None) or {}).get(model)
    # Only the cap and the wording of the style apply: a current model takes no sampling settings besides its own.
    output_cap = _style_kwargs(ctx.style, min_output_tokens).get("max_tokens") or max(
        getattr(ctx.settings, "chat_max_output_tokens", 4096), min_output_tokens or 0
    )
    try:
        found = web_answer(
            ctx.settings,
            ctx.endpoint,
            # What the model is shown (PII replaced), as in a plain chat; ``question`` and ``history`` are the person's own.
            messages=[
                *(ctx.model_history if ctx.model_history is not None else ctx.history),
                {"role": "user", "content": ctx.model_question if ctx.model_question is not None else question},
            ],
            instructions=ctx.style.instruction if ctx.style and ctx.style.instruction else None,
            max_output_tokens=output_cap,
        )
        latency_s = time.perf_counter() - start
        answer, injected, sources = _apply_web_answer_guards(found, ctx)
        queries = redacted_queries(found)
        record_web_search(
            source="chat",
            endpoint=ctx.endpoint,
            outcome="withheld" if injected else found.outcome,
            answer=found,
            request_id=ctx.request_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            latency_s=latency_s,
        )
        ttft_ms = round(latency_s * 1000, 1)
        yield ServerSentEvent(event="ttft", data={"ttft_ms": ttft_ms})
        if answer:
            yield ServerSentEvent(event="token", data={"content": answer})
        yield _finalize_web_chat(
            question,
            ctx,
            found,
            answer,
            sources,
            queries,
            latency_s=latency_s,
            ttft_ms=ttft_ms,
            output_cap=output_cap,
            started_ns=started_ns,
        )
    except Exception as exc:
        yield _failed_web_chat(
            exc,
            endpoint=ctx.endpoint,
            request_id=ctx.request_id,
            tenant_id=ctx.tenant_id,
            settings=ctx.settings,
            user_id=ctx.user_id,
            start=start,
        )


# Depends() defaults are FastAPI declarations (B008) and keep the existing route call signatures.
@router.get("/chat/models", response_model=ChatModels)
def chat_models(
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    user: Annotated[AuthenticatedUser | None, Depends(require(Action.CHAT_CREATE))] = None,
) -> ChatModels:
    """The gateway endpoints allowed for the caller's organization (``LLM_ENDPOINTS`` narrowed by org limits).

    Uses the same ``model_settings_dependency`` allow-list that ``/chat`` enforces so the picker never offers
    a model the API would refuse.
    """
    models = list(settings.llm_endpoints) or [settings.llm_model]
    if settings.llm_model not in models:
        models.insert(0, settings.llm_model)
    searchable = [e.name for e in searchable_endpoints(settings) if e.name in models]
    return ChatModels(
        default=settings.llm_model,
        models=models,
        labels=model_ids(settings),
        # Nothing is offered while web search is switched off (the setting, or a supervisor's run-time switch).
        web_search=(
            searchable
            if searchable and web_search_enabled(settings)  # no model that may search: no question to the switch
            else []
        ),
    )


def chat_model(
    chat_request: ChatRequest, settings: Settings = Depends(model_settings_dependency)  # noqa: B008
) -> str:
    """The model a chat uses, or a 422. A dependency, not a line in ``chat``: ``chat`` streams, and an error raised inside
    a stream is not a response. Declared after the authorization dependency, so it runs after it."""
    try:
        return resolve_llm_model(chat_request.model, settings)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def chat_web_search(
    chat_request: ChatRequest,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    model: str = Depends(chat_model),
) -> GatewayEndpoint | None:
    """The model's endpoint when the question asks for the web, or a 422 when that model cannot search. A dependency for the same
    reason ``chat_model`` is: an error raised inside the stream is not a response."""
    if not chat_request.web_search:
        return None
    if not web_search_enabled(settings):
        raise HTTPException(status_code=503, detail=SWITCHED_OFF_MESSAGE, headers={"Retry-After": "60"})
    endpoint = next((e for e in searchable_endpoints(settings) if e.name == model), None)
    if endpoint is None:
        raise HTTPException(status_code=422, detail="This model cannot search the web.")
    return endpoint


def chat_limits(
    request: Request, tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency)  # noqa: B008
) -> None:
    """The organization's limits (docs/limits.md), checked before the stream starts so a refusal is a real 429 with a
    Retry-After. Personal chat is in no workspace."""
    enforce_limits(request, None, tracker)


@router.post("/chat", response_class=EventSourceResponse)
def chat(
    chat_request: ChatRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    llm_client: OpenAI = Depends(llm_client_dependency),  # noqa: B008
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
    cache: MultiTierCache | None = Depends(cache_dependency),  # noqa: B008
    user: Annotated[AuthenticatedUser | None, Depends(require(Action.CHAT_CREATE))] = None,
    model: str = Depends(chat_model),
    # Annotated, so a direct call (a test, a script) that passes nothing gets None, not the Depends object.
    web_endpoint: Annotated[GatewayEndpoint | None, Depends(chat_web_search)] = None,
    _limits: None = Depends(chat_limits),
) -> Iterator[ServerSentEvent]:
    request_id = getattr(request.state, "request_id", "unknown")
    user_id = getattr(request.state, "user_id", "anonymous")
    tenant_id = getattr(request.state, "tenant_id", None)
    history = [turn.model_dump() for turn in chat_request.history]
    history_session: ChatHistorySession | None = None
    if chat_request.conversation_id or chat_request.save_history:
        # A saved conversation: what the model remembers comes from the database, and a conversation that is not
        # the caller's is refused before any tokens are spent.
        if user is None:
            record_chat_outcome("error", model, settings)
            yield ServerSentEvent(
                event="error",
                data={"message": SESSION_REQUIRED, "status": 401},
            )
            return
        history_session = ChatHistorySession(
            settings, user, conversation_id=chat_request.conversation_id
        )
        try:
            history = history_session.prepare()
        except ChatHistoryRefused as refusal:
            record_chat_outcome("error", model, settings)
            yield ServerSentEvent(event="error", data={"message": refusal.message})
            return
    try:
        # Resolve (and if need be create) the organization's chat experiment before the model is
        # asked: an answer that cannot be recorded is not given. This runs after the response has
        # started, so a failure must be reported as the stream's own error event.
        with org_experiment(settings, tenant_id, EXPERIMENT_CHAT):
            logger.debug("chat: resolved experiment for request %s", request_id)
    except Exception:
        logger.exception(
            "chat: experiment %r unavailable for tenant %s (request %s)",
            EXPERIMENT_CHAT,
            tenant_id,
            request_id,
        )
        log_request(
            request_id=request_id,
            method="POST",
            path=CHAT_PATH,
            status_code=500,
            latency_ms=0.0,
            tokens=0,
            user_id=user_id,
        )
        record_chat_outcome("error", model, settings)
        # The reason stays in the server log; the client gets a reference to look it up by.
        yield ServerSentEvent(
            event="error",
            data={"message": f"Chat is temporarily unavailable. Reference: {request_id}"},
        )
        return
    yield from _stream_chat(
        chat_request.question,
        tenant_id=tenant_id,
        request_id=request_id,
        user_id=user_id,
        settings=settings,
        llm_client=llm_client,
        tracker=tracker,
        cache=cache,
        use_cache=chat_request.use_cache,
        model=model,
        session_id=chat_request.session_id,
        user_email=user_email(request),
        history=history,
        history_session=history_session,
        style=(
            resolve_style(
                chat_request.style,
                chat_request.custom,
                max_output_tokens=settings.chat_max_output_tokens,
            )
            if chat_request.style  # nothing is read, and nothing sent, for a request that asks for no style
            else None
        ),
        web_search=web_endpoint,
    )


# ── /chat/agent ──────────────────────────────────────────────────────────────

AGENT_RUNNERS = {
    "agent": agent.run_agent,
}


class ChatAgentRequest(StyleSelectionMixin):
    question: str = Field(..., min_length=1)
    # "agent" is the built-in router/tool/answer agent. "auto" lets the supervisor choose among the agents defined
    # in the MLflow registry (src/ai_engineer_lab/agents); a name runs that agent.
    agent: str = Field(default="agent", pattern=r"^(agent|auto|[a-z][a-z0-9-]{1,62})$")
    # Which version of a named registry agent to run: "production" (the default), "staging" (the version added since
    # the last promotion) or a version number. Anything but production is for administrators, to try a version before
    # promoting it.
    agent_version: str | None = Field(
        default=None, pattern=r"^(production|staging|[1-9][0-9]{0,5})$"
    )
    # Accepted for older clients and ignored: the server chooses the experiment (a fixed name per
    # agent inside the caller's organization workspace).
    experiment_name: str | None = None
    model: str | None = None
    session_id: SessionId = None
    # Saved conversations, as for /chat (docs/chat_history.md). With an id the agent is shown the earlier turns
    # of that conversation (the same one /chat uses, so the two can be mixed); ``save_history`` starts a new one.
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    save_history: bool = False


class ChatAgentResponse(BaseModel):
    agent: str
    model: str
    task_type: str
    routing_model: str | None
    routing_source: str
    routing_tokens: int
    final_answer: str
    trace: list[str]
    retry_count: int
    total_tokens: int
    # Wall time of the whole run (routing included), in seconds, rounded as /chat's latency_s is.
    latency_s: float = 0.0
    # The run's cost in US dollars, priced per call from LLM_PRICING; None when any call's model has no price (unknown
    # is not zero) or no call reported usage.
    cost_usd: float | None = None
    # The MLflow trace of this run (the same id the saved answer carries); None when tracing gave none.
    trace_id: str | None = None
    # The registry agents that handled the question, in order (a hand-off adds one); None for the built-in agent.
    agent_chain: list[str] | None = None
    # The version each of those agents ran, by name.
    agent_versions: dict[str, int] | None = None
    # The registry prompts this answer was made with, by name (the agent's own stage prompts: agent_step and the like).
    prompt_versions: dict[str, str] | None = None
    # Only when the turn was saved or a save was asked for.
    conversation_id: str | None = None
    message_seq: int | None = None
    history_saved: bool | None = None
    # True when a better title is being written for a new conversation; the list shows it shortly after.
    title_pending: bool | None = None
    # What the output guardrails did to the answer (PII redacted, or the answer withheld); None when nothing.
    guardrails: dict[str, Any] | None = None
    # The reply style the person asked for, when they asked for one (None: the agent answered as its author made it).
    style: str | None = None
    # The pages the run's web searches cited, and how many searches it made (docs/web_search.md); None when it made none.
    sources: list[dict[str, str]] | None = None
    web_searches: int | None = None
    # How many PII values or secrets in the person's question were replaced before the agent saw it (GUARDRAILS_INPUT_PII); None: none.
    input_redactions: int | None = None
    # Human-in-the-loop approval state when a tool call paused for review.
    status: Literal["completed", "awaiting_approval"] = "completed"
    thread_id: str | None = None
    pending_approval: PendingApproval | None = None


class PendingApproval(BaseModel):
    """Details of a paused tool call or action awaiting a human decision."""

    thread_id: str
    workflow_kind: Literal["standalone", "agent", "supervisor"] = "agent"
    agent: str | None = None
    tool: str | None = None
    tool_input: str = ""
    proposed_action: str
    question: str
    risk_level: str
    risk_explanation: str = ""
    allowed_decisions: list[str] = ["approve", "reject", "edit"]
    tool_input_redacted: bool = False
    allow_empty_edit: bool = False


ChatAgentResponse.model_rebuild()


@router.post("/chat/agent", response_model=ChatAgentResponse)
def chat_agent(
    body: ChatAgentRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
    user: Annotated[AuthenticatedUser | None, Depends(require(Action.AGENT_RUN))] = None,
) -> ChatAgentResponse:
    """Dynamically selects a gateway endpoint, then runs a real LangGraph agent.

    An explicit model bypasses classification. Otherwise a routing graph makes
    one LLM call before the selected agent performs its router/tool/answer
    handoffs. Unlike /chat, this endpoint is blocking rather than streamed.

    The run and the trace are recorded in the caller's organization, in the agent's own
    experiment (``EXPERIMENT_AGENT``). This is a plain sync route, so the whole body runs on one
    worker thread with one context: the organization's workspace can safely stay set from the
    experiment lookup to the end of the trace. The trace's destination is given explicitly rather
    than through ``mlflow.set_experiment()``, which is global and would be shared with every
    concurrent request.
    """
    run = _agent_prepare(body, request, settings, tracker, user)
    return _agent_execute(run)


@dataclass
class _AgentRun:
    """Everything an agent run needs once the request has been checked: what was asked, by whom, and what it may use."""

    body: ChatAgentRequest
    request: Request
    settings: Settings
    tracker: TokenBudgetTracker | None
    tenant_id: str | None
    user_id: str
    request_id: str
    allowed_agents: list[str] | None
    redacted_question: str
    history_session: ChatHistorySession | None
    context: str
    shown: int
    # Who asked. The run asks again what they may do as it goes (agents/policy.py); None for a call made from code.
    user: AuthenticatedUser | None = None


def _agent_prepare(
    body: ChatAgentRequest,
    request: Request,
    settings: Settings,
    tracker: TokenBudgetTracker | None,
    user: AuthenticatedUser | None,
) -> _AgentRun:
    """Everything that can refuse a run, before any model is asked and before anything is streamed: an unknown model or version,
    an agent the caller may not run, a limit, a guardrail, a conversation that is not theirs. Raises ``HTTPException``."""
    if body.model is not None:
        try:
            resolve_llm_model(body.model, settings)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.agent_version is not None:
        if body.agent in {"agent", "auto"}:
            raise HTTPException(
                status_code=422, detail="agent_version needs the name of a registry agent."
            )
        if body.agent_version != "production":
            # An unreleased version is the administrators' to try. This route is a plain sync function on a worker
            # thread, so the (async) authorization call is handed back to the event loop.
            if user is None:
                raise HTTPException(401, SESSION_REQUIRED)
            anyio.from_thread.run(
                authorize,
                user,
                Action.AGENT_MANAGE,
                None,
                AuthzContext(request_id=getattr(request.state, "request_id", None)),
            )
    tenant_id = getattr(request.state, "tenant_id", None)
    user_id = getattr(request.state, "user_id", "anonymous")
    request_id = getattr(request.state, "request_id", "unknown")
    # Before anything else is read or asked: an agent in a workspace the caller has no role on is "not found", and the
    # supervisor may only route or hand off to agents they could have asked directly.
    allowed_agents = _agents_this_user_may_run(user, tenant_id, body.agent)
    # The workspace the named agent belongs to is whose share this run spends; the built-in agent and "auto" are in none.
    enforce_limits(request, _agent_workspace(tenant_id, body.agent), tracker)
    verdict = screen_input(body.question, settings, request_id=request_id)
    if verdict.blocked:
        # Before anything is read or any model is asked: no tokens, no trace, no stored turn.
        raise HTTPException(status_code=422, detail=verdict.detail())
    redacted_question = redact_sensitive_info(body.question).redacted_text
    history_session, context, shown = _agent_history(body, settings, user)
    return _AgentRun(
        body=body,
        request=request,
        settings=settings,
        tracker=tracker,
        tenant_id=tenant_id,
        user_id=user_id,
        request_id=request_id,
        allowed_agents=allowed_agents,
        redacted_question=redacted_question,
        history_session=history_session,
        context=context,
        shown=shown,
        user=user,
    )



class RunStopped(HTTPException):
    """The run ended because its person told it to stop. For a streamed run it is the ``cancelled`` event, not an error."""

    def __init__(self) -> None:
        super().__init__(status_code=409, detail=RUN_CANCELLED)


def _open_hitl_if_needed(
    hitl_stack: ExitStack, run: _AgentRun
) -> tuple[Any, Any, Any, str | None]:
    if run.user is None or not run.user.tenant_id:
        return None, None, None, None
    try:
        checkpointer, store, ledger = hitl_stack.enter_context(
            open_hitl_runtime(run.user.tenant_id, run.settings)
        )
    except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
        raise HTTPException(
            503,
            "Approval checkpointing is temporarily unavailable. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    return checkpointer, store, ledger, str(uuid.uuid4())


def _cleanup_failed_proposal(
    store: Any, checkpointer: Any, ledger: HitlLedger, tenant_id: str, thread_id: str, exc: Exception
) -> None:
    # Nothing has executed yet: clean up partial state so no orphaned unowned row stays behind.
    try:
        forget_thread_owner(store, tenant_id=tenant_id, thread_id=thread_id)
    except Exception:
        logger.exception("hitl: could not remove owner after failed proposal setup")
    try:
        if checkpointer is not None:
            checkpointer.delete_thread(thread_id)
    except Exception:
        logger.exception("hitl: could not delete checkpoints after failed proposal setup")
    setup_error = f"setup failed: {type(exc).__name__}"
    _ledger_best_effort(lambda: ledger.record_failed(thread_id, setup_error))


def _record_hitl_proposal(
    run: _AgentRun,
    response: ChatAgentResponse,
    *,
    ledger: HitlLedger,
    store: Any,
    checkpointer: Any,
    thread_id: str,
    conversation_key: str | None,
    listener: Callable[[str, dict[str, Any]], None] | None,
) -> None:
    assert response.pending_approval is not None and run.user is not None
    # If the person asked to stop while the router/plan ran, do not record a dangling approval thread.
    cancellation_checkpoint("approval")
    pending = response.pending_approval
    actor = Actor(run.user.user_id, run.user.email, run.user.role)
    _ledger_required(
        lambda: ledger.record_proposal(
            thread_id,
            actor,
            run.body.question,
            correlation_id=run.request_id,
            workflow_kind=pending.workflow_kind,
            agent_name=pending.agent,
            tool_name=pending.tool,
            tool_input=pending.tool_input,
            conversation_id=conversation_key,
        )
    )
    try:
        record_thread_owner(
            store,
            tenant_id=run.user.tenant_id,
            thread_id=thread_id,
            owner_id=run.user.user_id,
        )
        grant_sync(
            Resource(
                ResourceType.HITL_THREAD,
                thread_id,
                run.user.tenant_id,
                run.user.user_id,
            ),
            run.user.user_id,
        )
        ledger.record_proposed(
            thread_id,
            proposed_action=pending.proposed_action,
            risk_level=pending.risk_level,
            risk_explanation=pending.risk_explanation,
            status="awaiting_approval",
            agent_name=pending.agent,
            tool_name=pending.tool,
            tool_input=pending.tool_input,
        )
    except Exception as exc:
        _cleanup_failed_proposal(store, checkpointer, ledger, run.user.tenant_id, thread_id, exc)
        raise HTTPException(
            503,
            "The approval thread could not be recorded, so nothing was executed. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    maybe_expire(run.settings, checkpointer=checkpointer, store=store)
    if listener is not None:
        listener("approval_required", pending.model_dump(mode="json"))


def _agent_answer_metadata(
    response: ChatAgentResponse,
    meter: Any,
    web: Any,
    output: OutputFilter,
    *,
    latency_s: float,
    trace_id: Any,
    shown: int,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "agent": response.agent,
        "model": response.model,
        "task_type": response.task_type,
        "routing_source": response.routing_source,
        "retry_count": response.retry_count,
        "latency_s": round(latency_s, 3),
        "total_tokens": response.total_tokens,
        "tokens_estimated": False,
        "cached": False,
        "context_messages": shown,
        **_guardrail_meta(output),
        "trace": bounded_trace(response.trace),
    }
    if meter.calls:
        metadata["input_tokens"] = meter.input_tokens
        metadata["output_tokens"] = meter.output_tokens
    if meter.detail:
        metadata["calls"] = meter.detail
    if meter.total_cost_usd is not None:
        metadata["cost_usd"] = meter.total_cost_usd
    if trace_id:
        metadata["trace_id"] = str(trace_id)
    if response.sources:
        metadata["sources"] = response.sources
    if response.web_searches:
        metadata["web_searches"] = response.web_searches
    if web.queries:
        metadata["web_queries"] = web.queries
    return metadata


def _finalize_agent_answer(
    run: _AgentRun,
    response: ChatAgentResponse,
    *,
    meter: Any,
    web: Any,
    latency_s: float,
    trace_id: Any,
    input_redactions: int,
) -> ChatAgentResponse:
    # What the user is shown, and what is saved, is the filtered answer (and steps): PII is not kept in a conversation.
    paused = response.status == "awaiting_approval"
    output = OutputFilter(run.settings, request_id=run.request_id)
    answer = "" if paused else output.withhold_unsafe(output.apply(response.final_answer))
    if web.calls and not paused:
        # A link in an answer that used the web may only point at a site the searches returned (clients/web_search.py).
        answer, links_removed = neutralize_links(answer, web.hosts)
        count_links_removed("agent", links_removed, request_id=run.request_id)
    update: dict[str, Any] = {
        "final_answer": answer,
        "input_redactions": input_redactions or None,
        "trace": [output.apply(step) for step in response.trace],
        "guardrails": output.report.as_metadata() or None,
        "latency_s": round(latency_s, 3),
        "cost_usd": meter.total_cost_usd,
        "trace_id": str(trace_id) if trace_id else None,
    }
    if paused and run.history_session is not None:
        update["conversation_id"] = run.history_session.key
        update["history_saved"] = False
    response = response.model_copy(update=update)
    record_tokens(
        run.tracker,
        run.user_id,
        response.total_tokens,
        run.request_id,
        run.tenant_id,
        usage=_agent_usage(run.settings, meter, response, run.tenant_id, run.user_id, run.body.agent),
    )
    if run.history_session is not None and not paused:
        saved = run.history_session.save(
            run.body.question,
            response.final_answer,
            source="agent",
            answer_metadata=_agent_answer_metadata(
                response, meter, web, output, latency_s=latency_s, trace_id=trace_id, shown=run.shown
            ),
        )
        response = response.model_copy(update=saved)
    return response


def _agent_execute(
    run: _AgentRun, listener: Callable[[str, dict[str, Any]], None] | None = None
) -> ChatAgentResponse:
    """Run the agent and record it: the trace in the organization's experiment, the tokens in the ledger, the turn in the
    conversation. The whole body runs on one thread with one context, so the organization's workspace can stay set from the
    experiment lookup to the end of the trace. ``listener`` hears the steps as they happen (a streamed run)."""
    body, request, settings, tracker = run.body, run.request, run.settings, run.tracker
    tenant_id, user_id, request_id = run.tenant_id, run.user_id, run.request_id
    run_id = new_run_id()  # the server's own, for each run: the screen is given it, and a stop names it (api/run_control.py)
    allowed_agents, redacted_question = run.allowed_agents, run.redacted_question
    history_session, context = run.history_session, run.context
    # What the person may do is not decided once, at the start: the run asks again at each step and before each tool call
    # (docs/execution_manifest.md), so a role taken away while it is going is felt within AGENT_POLICY_TTL_SECONDS.
    policy = (
        live_run_policy(
            run.user,
            tenant_id,
            ttl_seconds=getattr(settings, "agent_policy_ttl_seconds", 15.0),
            initial_agents=allowed_agents,
        )
        if run.user is not None
        else None
    )
    # What the agent is shown: the question and the conversation so far with PII and secrets replaced (GUARDRAILS_INPUT_PII).
    model_question, input_redactions = redact_input(body.question, settings, request_id=request_id)
    model_context, _ = redact_input(context, settings, stage="history", request_id=request_id)
    with (
        org_experiment(settings, tenant_id, EXPERIMENT_AGENT) as (workspace, experiment_id),
        mlflow.start_span(
            name="chat-agent",
            span_type=SpanType.AGENT,
            attributes={"agent": body.agent, REQUEST_ID_ATTR: request_id},
            trace_destination=MlflowExperimentLocation(experiment_id=experiment_id),
        ) as root,
    ):
        conversation_key = history_session.key if history_session is not None else None
        root.set_inputs(
            {
                "question": redacted_question,
                "agent": body.agent,
                **({"history": redact_sensitive_info(context).redacted_text} if context else {}),
            }
        )
        mlflow.update_current_trace(
            tags={
                "application": "chat-agent",
                **({"workspace": workspace} if workspace else {}),
                **({"conversation_id": conversation_key} if conversation_key else {}),
                **_user_tags(user_email(request)),
            },
            metadata={
                "mlflow.trace.user": user_id,
                **_session_metadata(conversation_key or body.session_id),
            },
            request_preview=redacted_question[:1000],
        )
        started = time.perf_counter()
        with (
            measure() as meter,
            listen_to_agent(listener),
            collect_web_search(
                getattr(settings, "web_search_max_per_run", 3),
                request_id=request_id,
                tenant_id=tenant_id,
                user_id=user_id,
            ) as web,
        ):
            try:
                with (
                    run_deadline(getattr(settings, "agent_run_deadline_seconds", None)),
                    stoppable_run(
                        run_control_or_none(state_redis) if listener is not None else None,
                        run_id,
                        user_id,
                        tenant_id,
                    ) as stoppable,
                    ExitStack() as hitl_stack,
                ):
                    if listener is not None:
                        listener("run", {"run_id": run_id, "cancellable": stoppable})
                    checkpointer, store, ledger, thread_id = _open_hitl_if_needed(hitl_stack, run)
                    response = _run_chat_agent(
                        body,
                        settings,
                        experiment_id,
                        model_context,
                        tenant_id,
                        allowed_agents,
                        question=model_question,
                        policy=policy,
                        checkpointer=checkpointer,
                        store=store,
                        thread_id=thread_id,
                    )
                    if (
                        response.status == "awaiting_approval"
                        and response.pending_approval is not None
                        and ledger is not None
                        and store is not None
                        and run.user is not None
                        and thread_id is not None
                    ):
                        _record_hitl_proposal(
                            run,
                            response,
                            ledger=ledger,
                            store=store,
                            checkpointer=checkpointer,
                            thread_id=thread_id,
                            conversation_key=conversation_key,
                            listener=listener,
                        )
            except RunCancelled as exc:
                AGENT_RUN_CANCELLED.inc()
                logger.info(
                    "chat/agent: the run was stopped by its person (request %s, run %s): %s",
                    request_id,
                    run_id,
                    exc,
                )
                _spend_of_stopped_run(tracker, meter, web, tenant_id, user_id, request_id, body.agent)
                raise RunStopped() from None
            except DeadlineExceeded as exc:
                AGENT_RUN_DEADLINE.inc()
                logger.warning(
                    "chat/agent: the run used up its time (request %s, %s): %s",
                    request_id,
                    getattr(settings, "agent_run_deadline_seconds", None),
                    exc,
                )
                _spend_of_stopped_run(tracker, meter, web, tenant_id, user_id, request_id, body.agent)
                raise HTTPException(status_code=504, detail=RUN_TIMED_OUT) from None
        if web.calls:
            response = response.model_copy(
                update={
                    "total_tokens": response.total_tokens + web.tokens,
                    "sources": web.source_dicts() or None,
                    "web_searches": web.searches,
                }
            )
        latency_s = time.perf_counter() - started
        trace_id = getattr(root, "trace_id", None)
        root.set_attribute(CHAT_TOTAL_TOKENS_ATTR, response.total_tokens)
        if web.calls:
            root.set_attribute("chat.web_searches", web.searches)
            root.set_attribute("chat.web_queries", " | ".join(web.queries)[:1000])
        root.set_outputs(
            {
                "answer": redact_sensitive_info(response.final_answer).redacted_text,
                "model": response.model,
                "total_tokens": response.total_tokens,
            }
        )
    return _finalize_agent_answer(
        run,
        response,
        meter=meter,
        web=web,
        latency_s=latency_s,
        trace_id=trace_id,
        input_redactions=input_redactions,
    )




# ── /chat/agent/stream ───────────────────────────────────────────────────────

_END = object()
TOOL_INPUT_SHOWN = 500
TOOL_OUTPUT_SHOWN = 2000


# Agent runs streaming in this process. Each holds a worker thread for the whole run (the run is blocking code), and those
# threads are the ones every plain ``def`` route shares, so the count is capped (``AGENT_STREAM_MAX_CONCURRENCY``): a
# burst of streams is refused at once rather than left to use the threads up.
_agent_streams = 0
_agent_streams_lock = threading.Lock()
_agent_stream_limiter = AgentStreamLimiter()  # reusable limiter extracted to agent_stream_limiter.py
_stream_runs: set[asyncio.Future[Any]] = set()  # keeps each run's task alive until it has ended


def _agent_streams_full(limit: int) -> bool:
    with _agent_streams_lock:
        return _agent_streams >= limit


def _take_agent_stream(limit: int) -> bool:
    global _agent_streams
    with _agent_streams_lock:
        if _agent_streams >= limit:
            return False
        _agent_streams += 1
        return True


def _give_back_agent_stream() -> None:
    global _agent_streams
    with _agent_streams_lock:
        _agent_streams -= 1


def _agent_run_dependency(
    body: ChatAgentRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
    user: Annotated[AuthenticatedUser | None, Depends(require(Action.AGENT_RUN))] = None,
) -> _AgentRun:
    """Every refusal of /chat/agent, made before the stream starts so it is an ordinary HTTP error. An agent that does not exist
    (or has no such version) is a 404 here, not a failure after the stream has begun."""
    if _agent_streams_full(settings.agent_stream_max_concurrency):
        raise HTTPException(503, AGENT_STREAMS_BUSY, headers={"Retry-After": "5"})
    run = _agent_prepare(body, request, settings, tracker, user)
    if body.agent not in {"agent", "auto"}:
        _require_agent(body.agent, run.tenant_id, body.agent_version)
    return run


def _shown(value: Any, limit: int) -> str:
    """A tool's input or output as the screen shows it: redacted like every other trace, and bounded."""
    text = redact_sensitive_info(str(value)).redacted_text
    return text if len(text) <= limit else text[:limit] + "…"


def _format_stream_event(
    kind: str,
    data: dict[str, Any],
    counter: Iterator[int],
    open_calls: list[int],
) -> tuple[str, dict[str, Any]]:
    if kind == "tool_call":
        call_id = next(counter)
        open_calls.append(call_id)
        return (
            "tool_call",
            {**data, "id": call_id, "input": _shown(data.get("input", ""), TOOL_INPUT_SHOWN)},
        )
    if kind == "tool_result":
        call_id = open_calls.pop() if open_calls else next(counter)
        output = str(data.get("output", ""))
        return (
            "tool_result",
            {
                **data,
                "id": call_id,
                "output": _shown(output, TOOL_OUTPUT_SHOWN),
                # a tool that failed or timed out answers "tool error: ..." (graphs/guards.py: safe_run_tool)
                "ok": not output.startswith("tool error:"),
            },
        )
    return (kind, data)


def _run_stream_worker(
    run: _AgentRun,
    held: Reservation | None,
    send: Callable[[Any], None],
    work_started: threading.Event,
    listener: Callable[[str, dict[str, Any]], None],
) -> None:
    work_started.set()
    try:
        send(("done", _agent_execute(run, listener).model_dump(mode="json")))
    except RunStopped:
        send(("cancelled", {"message": RUN_CANCELLED}))
    except HTTPException as refusal:
        send(("error", {"message": str(refusal.detail), "status": refusal.status_code}))
    except Exception as exc:
        problem = provider_problem(exc)
        if problem is not None:
            logger.warning(
                "chat/agent/stream: the model is %s (request %s): %s",
                problem.kind,
                run.request_id,
                type(exc).__name__,
            )
            send(
                (
                    "error",
                    {
                        "message": problem.message,
                        "status": problem.status,
                        "retry_after": problem.retry_after,
                    },
                )
            )
        else:
            logger.exception("chat/agent/stream: the run failed (request %s)", run.request_id)
            send(("error", {"message": f"The agent could not complete the run. Reference: {run.request_id}"}))
    finally:
        _give_back_agent_stream()  # the thread is free again, whether or not anyone is still listening
        try:
            send(_END)
        finally:
            # After the end of the stream is sent, so a slow Redis never delays the client's last frame. Never raises.
            if held is not None:
                held.release_after_run()


def _on_stream_runner_done(
    done: asyncio.Future[Any],
    work_started: threading.Event,
    send: Callable[[Any], None],
    held: Reservation | None,
) -> None:
    if done.cancelled() or done.exception() is not None:
        # The run's task was cancelled or failed (its thread could not be started, the loop is closing): nothing else will
        # end the stream, and if the run never began nothing will give back this process's slot either.
        if not work_started.is_set():
            _give_back_agent_stream()
        send(_END)
    if held is not None:
        held.release_after_run()  # a no-op when the run's own thread already did: they are given back once


@router.post("/chat/agent/stream", response_class=EventSourceResponse)
async def chat_agent_stream(run: Annotated[_AgentRun, Depends(_agent_run_dependency)]) -> AsyncIterator[ServerSentEvent]:
    """The same run as /chat/agent, with the steps sent as they happen: which agent, which tool with what input and what it
    returned, a hand-off, and at the end the whole reply (the same body /chat/agent returns) as ``done``.

    The run is one blocking block on a worker thread, as it is for /chat/agent (the organization's MLflow workspace is held for
    exactly that block and never across a ``yield``). This generator is ``async`` so that *waiting* for the next step holds
    no thread at all: the steps travel from the run's thread to the event loop through a queue, and a stream costs one
    thread (the run) instead of two (the run, and a pool thread parked in ``queue.get``). A tool's input and output are
    redacted and cut short before they leave. A run that fails after the stream has started is an ``error`` event.
    """
    if not _take_agent_stream(run.settings.agent_stream_max_concurrency):
        # Another stream took the last place between the check in the dependency and here.
        yield ServerSentEvent(event="error", data={"message": AGENT_STREAMS_BUSY, "status": 503})
        return
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[Any] = asyncio.Queue()
    listening = threading.Event()  # cleared when the client has gone: the run still finishes, nobody is sent its steps
    listening.set()
    work_started = threading.Event()  # set by the run's thread as it starts: if the task ends without it, it never ran
    counter = itertools.count(1)
    open_calls: list[int] = []  # a tool call waiting for its result (they run one at a time)

    def send(item: Any) -> None:
        # Called on the run's thread. A client that left (and a loop that is closing with it) is not an error.
        if listening.is_set():
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(events.put_nowait, item)

    def listener(kind: str, data: dict[str, Any]) -> None:
        send(_format_stream_event(kind, data, counter, open_calls))

    held = hold_until_run_ends(
        run.request,
        ttl_seconds=run.settings.inflight_ttl_seconds,
        max_seconds=run.settings.inflight_max_seconds,
    )
    runner = asyncio.ensure_future(
        anyio.to_thread.run_sync(_run_stream_worker, run, held, send, work_started, listener)
    )
    _stream_runs.add(runner)
    runner.add_done_callback(_stream_runs.discard)
    runner.add_done_callback(lambda done: _on_stream_runner_done(done, work_started, send, held))
    try:
        while True:
            item = await events.get()
            if item is _END:
                return
            kind, data = item
            yield ServerSentEvent(event=kind, data=data)
    finally:
        listening.clear()


class StopRunResponse(BaseModel):
    stopping: bool = True


@router.post("/chat/agent/runs/{run_id}/stop", status_code=202)
def stop_agent_run(
    run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")],
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(require(Action.AGENT_READ))] = None,
) -> StopRunResponse:
    """Tell a streamed run to stop before its next step. (Held by everyone who may run an agent; what decides is that the run is theirs.)

    Only the person who started the run may, and the answer is the same for a run that does not exist, is over, or is somebody
    else's. Best effort (core/cancellation.py): a model call already sent is not taken back, and a run that is past its last
    step still answers. The screen learns which from the stream: ``cancelled`` or ``done``."""
    tenant_id = getattr(request.state, "tenant_id", None)
    user_id = getattr(request.state, "user_id", "anonymous")
    try:
        found = RunControl(state_redis()).request_stop(run_id, user_id, tenant_id)
    except Exception as exc:
        logger.warning("stop of run %s was not written (%s)", run_id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="The run could not be told to stop right now. Try again.") from None
    if not found:
        raise HTTPException(status_code=404, detail="No such run.")
    return StopRunResponse()


def _agent_history(
    body: ChatAgentRequest, settings: Settings, user: AuthenticatedUser | None
) -> tuple[ChatHistorySession | None, str, int]:
    """For a saved conversation: refuse what cannot be used (before any model is asked) and render what the agent
    is shown of the earlier turns, and how many messages that is. ``(None, "", 0)`` when the run is not saved."""
    if not (body.conversation_id or body.save_history):
        return None, "", 0
    if user is None:
        raise HTTPException(401, SESSION_REQUIRED)
    session = ChatHistorySession(settings, user, conversation_id=body.conversation_id)
    try:
        history = session.prepare()
    except ChatHistoryRefused as refusal:
        raise HTTPException(refusal.status_code, refusal.message) from None
    for turn in history:
        # Earlier turns reach the model, so each is checked, as /chat checks them: an injection could have been
        # saved as an earlier "assistant" turn.
        if check_prompt_injection(turn["content"]).flagged:
            raise HTTPException(
                422,
                "A saved turn of this conversation was flagged as unsafe, so the agent was not run.",
            )
    lines = select_turns(
        history,
        max_messages=settings.chat_history_agent_messages,
        max_chars=settings.chat_history_agent_chars,
    )
    return session, format_context(lines), len(lines)


def _agent_workspace(tenant_id: str | None, agent: str) -> str | None:
    """The workspace a named registry agent belongs to; None for the built-in agent, "auto", or an agent in none. A
    registry that cannot be read loses the workspace, never the run."""
    if not tenant_id or agent in {"agent", "auto"}:
        return None
    try:
        return get_catalog().get(agent, tenant_id).spec.project_id
    except Exception as exc:
        logger.warning("limits: no workspace for agent %r: %s", agent, type(exc).__name__)
        return None


def _agent_usage(
    settings: Settings,
    meter: Any,
    response: ChatAgentResponse,
    tenant_id: str | None,
    user_id: str,
    agent: str,
) -> list[UsageEvent]:
    """What this run spent, by model, for the usage ledger. The workspace is the one the named agent belongs to; the
    built-in agent and "auto" are not in a workspace. A run whose models reported no usage is counted at its answer's
    estimate, so it is not missing from the report."""
    if not tenant_id:
        return []
    project_id = _agent_workspace(tenant_id, agent)
    if meter.calls:
        return events_from_meter(
            meter, tenant_id=tenant_id, user_id=user_id, source="agent", project_id=project_id
        )
    return event_for_call(
        settings,
        tenant_id=tenant_id,
        user_id=user_id,
        model=response.model,
        source="agent",
        input_tokens=None,
        output_tokens=None,
        total_tokens=response.total_tokens,
        project_id=project_id,
    )


def _spend_of_stopped_run(
    tracker: TokenBudgetTracker | None,
    meter: Any,
    web: Any,
    tenant_id: str | None,
    user_id: str,
    request_id: str,
    agent: str,
) -> None:
    """Count what a run that was stopped (for its time, or by its person) had already used: the model calls that reported usage, and what a web search
    spent. The same two places a finished run is counted in (the daily budget and quota, the usage ledger), so the report does not
    miss the run. Never raises (``record_tokens`` does not); a run that spent nothing records nothing."""
    tokens = meter.total_tokens + getattr(web, "tokens", 0)
    if tokens <= 0:
        return
    usage = (
        events_from_meter(
            meter,
            tenant_id=tenant_id,
            user_id=user_id,
            source="agent",
            project_id=_agent_workspace(tenant_id, agent),
        )
        if tenant_id and meter.calls
        else []
    )
    record_tokens(tracker, user_id, tokens, request_id, tenant_id, usage=usage)


def _require_agent(name: str, tenant_id: str | None, version: str | None = None) -> int | None:
    """Refuse an agent (or the version asked for) that does not exist, or whose definition is broken, before any
    model is asked. Returns the version number to pin, or None to run production."""
    catalog = get_catalog()
    try:
        if version in (None, "production"):
            catalog.get(name, tenant_id)
            return None
        if version.isdigit():
            return catalog.get_version(name, int(version), tenant_id).version
        return catalog.get_alias(name, version, tenant_id).version
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown agent or version.") from None
    except InvalidAgentSpec:
        raise HTTPException(
            status_code=409, detail="This agent's definition is not valid, so it cannot run."
        ) from None


def _agents_this_user_may_run(
    user: AuthenticatedUser | None, tenant_id: str | None, requested: str
) -> list[str] | None:
    """The names of the registry agents the caller may run, or None when nothing is restricted (no agent is placed in a
    workspace, or they administer every agent). Naming a workspace agent they may not run is a 404, like an unknown one.

    A catalog that cannot be read allows nothing: the run then answers that no agent is available."""
    if user is None:  # a direct call from code; every HTTP request has a user
        return None
    try:
        placements = get_catalog().placements(tenant_id)
    except Exception as exc:
        logger.warning("agent catalog unavailable for the access filter: %s", type(exc).__name__)
        return []
    allowed = visible_names(user, placements)
    if allowed is None:
        return None
    if requested not in {"agent", "auto"} and requested not in allowed:
        raise HTTPException(status_code=404, detail="Unknown agent or version.")
    return sorted(allowed)


class _AgentContextKwargs(TypedDict, total=False):
    context: str


class _AgentRunKwargs(_AgentContextKwargs, total=False):
    policy: RunPolicy
    checkpointer: Any
    store: BaseStore | None
    thread_id: str


class _AgentResponseState(TypedDict, total=False):
    chain: list[str]
    agent_versions: dict[str, int]
    prompt_versions: dict[str, str]
    final_answer: str
    trace: list[str]
    retry_count: int
    total_tokens: int
    __interrupt__: tuple[Interrupt, ...]


def _route_agent_request(
    question: str,
    body: ChatAgentRequest,
    settings: Settings,
    extra: _AgentContextKwargs,
) -> Any:
    try:
        with mlflow.start_span(name="model-routing", span_type=SpanType.CHAIN) as routing_span:
            route = route_agent_model(
                question,
                requested_model=body.model,
                settings=settings,
                **extra,
            )
            routing_span.set_outputs(
                {
                    "task_type": route["task_type"],
                    "model": route["selected_model"],
                    "source": route["routing_source"],
                }
            )
            if route["routing_tokens"] > 0:
                routing_span.set_attribute(
                    TOKEN_USAGE_ATTRIBUTE, token_usage(route["routing_tokens"])
                )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    emit_agent_event(
        "route",
        task_type=route["task_type"],
        model=route["selected_model"],
        source=route["routing_source"],
    )
    return route


def _build_chat_agent_response(
    body: ChatAgentRequest,
    route: dict[str, Any],
    result: AgentState | SupervisorState,
    style: ReplyStyle | None,
    thread_id: str | None,
) -> ChatAgentResponse:
    state = cast(_AgentResponseState, result)
    chain = state.get("chain") or None
    interrupts = state.get("__interrupt__") or ()
    pending_approval: PendingApproval | None = None
    if interrupts and thread_id is not None:
        fallback_kind: Literal["agent", "supervisor"] = (
            "agent" if body.agent == "agent" else "supervisor"
        )
        pending_approval = _pending_approval(
            thread_id, interrupts[0].value, fallback_workflow=fallback_kind
        )
    # What this answer was made with, on the trace itself: the stage prompt versions (prompts/provenance.py).
    if stage_tags := stage_prompt_tags(state.get("prompt_versions")):
        mlflow.update_current_trace(tags=stage_tags)

    routing_trace = (
        f"[model_router] task={route['task_type']!r} model={route['selected_model']!r} "
        f"source={route['routing_source']!r} router={route.get('routing_model')!r} "
        f"reason={route['routing_reason']!r}"
    )
    trace = [routing_trace]
    if style:
        trace.append(f"[reply_style] answered in the {style.name!r} style, as the person asked")
    trace.extend(state.get("trace", []))

    return ChatAgentResponse(
        agent=chain[-1] if chain else body.agent,
        agent_chain=chain,
        agent_versions=state.get("agent_versions") or None,
        prompt_versions=state.get("prompt_versions") or None,
        model=route["selected_model"],
        task_type=route["task_type"],
        routing_model=route.get("routing_model"),
        routing_source=route["routing_source"],
        routing_tokens=route["routing_tokens"],
        final_answer="" if pending_approval is not None else state.get("final_answer", ""),
        trace=trace,
        retry_count=state.get("retry_count", 0),
        total_tokens=route["routing_tokens"] + state.get("total_tokens", 0),
        style=style.name if style else None,
        status="awaiting_approval" if pending_approval is not None else "completed",
        thread_id=thread_id if pending_approval is not None else None,
        pending_approval=pending_approval,
    )


def _run_chat_agent(
    body: ChatAgentRequest,
    settings: Settings,
    experiment_id: str,
    context: str = "",
    tenant_id: str | None = None,
    allowed_agents: list[str] | None = None,
    question: str | None = None,
    policy: RunPolicy | None = None,
    checkpointer: Any = None,
    store: Any = None,
    thread_id: str | None = None,
) -> ChatAgentResponse:
    # What the agent is asked: ``question`` (the person's, with PII replaced) when given, else the request's own.
    question = body.question if question is None else question
    # Only passed when there is something to pass: a single question runs exactly as it always did.
    extra: _AgentContextKwargs = {"context": context} if context else {}
    run_kwargs: _AgentRunKwargs = {**extra}
    if policy is not None:
        run_kwargs["policy"] = policy
    if checkpointer is not None and thread_id is not None:
        run_kwargs["checkpointer"] = checkpointer
        run_kwargs["store"] = store
        run_kwargs["thread_id"] = thread_id
    requested = None if body.agent in {"agent", "auto"} else body.agent
    pinned = (
        _require_agent(requested, tenant_id, body.agent_version) if requested is not None else None
    )
    route = _route_agent_request(question, body, settings, extra)

    style = (
        resolve_style(body.style, body.custom, max_output_tokens=settings.chat_max_output_tokens)
        if body.style
        else None
    )
    if style is not None:
        # An answer written in a person's own style is not what the agent was tested with: it is marked on the trace.
        mlflow.update_current_trace(tags={"reply_style": style.name})
    result: AgentState | SupervisorState
    with (
        use_llm_model(route["selected_model"]),
        use_reply_style(style),
        use_redactor(lambda text: redact_sensitive_info(text).redacted_text),
    ):
        if body.agent == "agent":
            result = AGENT_RUNNERS[body.agent](
                question,
                experiment_id=experiment_id,
                redact=lambda text: redact_sensitive_info(text).redacted_text,
                # The classifier already decided: a general or code question needs no tool, so the agent
                # skips its own tool-choosing model call (and the JSON retries that come with it).
                answer_directly=route["task_type"] in {"general", "code"},
                tenant_id=tenant_id,
                **run_kwargs,
            )
        else:
            # An agent that names its own model uses it; the rest use the endpoint chosen for this request.
            result = run_supervisor(
                question,
                tenant_id=tenant_id,
                requested_agent=requested,
                agent_version=pinned,
                allowed_agents=allowed_agents,
                experiment_id=experiment_id,
                redact=lambda text: redact_sensitive_info(text).redacted_text,
                **run_kwargs,
            )
    return _build_chat_agent_response(body, route, result, style, thread_id)


# ── /eval ────────────────────────────────────────────────────────────────────


class EvalScorersRequest(BaseModel):
    data: list[dict] = Field(..., min_length=1)
    # Accepted for older clients and ignored: the server chooses the experiment (a fixed name
    # inside the caller's organization workspace).
    experiment_name: str | None = None


class EvalScorersResponse(BaseModel):
    metrics: dict[str, Any]


class EvalJudgeRequest(BaseModel):
    # Accepted for older clients and ignored: the traces judged are always the caller's own
    # organization's ``experiment-chat``.
    experiment: str | None = None
    run_id: str = Field(..., min_length=1)
    max_results: int = Field(500, ge=1, le=1000)
    baseline_run_id: str | None = None


class DriftInfo(BaseModel):
    drifted: bool
    current_mean: float
    baseline_mean: float
    delta: float
    explanation: str


class EvalJudgeResponse(BaseModel):
    sample_count: int
    mean_score: float
    pass_rate: float
    drift: DriftInfo | None = None


def _resolve_drift(
    store: FeedbackStore,
    run_id: str,
    baseline_run_id: str | None,
    current_scores: list[float],
) -> DriftInfo | None:
    resolved_baseline_run_id = baseline_run_id or store.get_latest_run_id(before=run_id)
    if resolved_baseline_run_id is None:
        return None
    baseline_scores = store.get_scores_for_run(resolved_baseline_run_id)
    return DriftInfo(**asdict(detect_drift(current_scores, baseline_scores)))


def _tenant_id(request: Request) -> str | None:
    return getattr(request.state, "tenant_id", None)


def _sample_chat_traces(settings: Settings, tenant_id: str | None, max_results: int) -> list[dict]:
    """The caller's organization's recorded chats, as judge input (one short read)."""
    with org_experiment(settings, tenant_id, EXPERIMENT_CHAT) as (workspace, experiment_id):
        return sample_production_traces(
            max_results=max_results, experiment_id=experiment_id, workspace=workspace
        )


def _record_judge_summary(
    settings: Settings, tenant_id: str | None, verdicts: list, run_id: str, samples: list[dict]
) -> None:
    # Every sample was judged, in order, so each verdict is its sample's.
    scores = {sample["sample_id"]: verdict.score for sample, verdict in zip(samples, verdicts, strict=False)}
    with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_JUDGE) as (_, experiment_id):
        log_judge_summary(
            verdicts, run_id, experiment_id=experiment_id, samples=samples, scores_by_sample=scores
        )


@router.post(
    "/eval/scorers",
    response_model=EvalScorersResponse,
    dependencies=[Depends(require(Action.EVAL_RUN))],
)
def eval_scorers(
    eval_request: EvalScorersRequest,
    request: Request,
    settings: Settings = Depends(settings_dependency),  # noqa: B008
) -> EvalScorersResponse:
    with org_experiment(settings, _tenant_id(request), EXPERIMENT_EVAL_SCORERS) as (
        workspace,
        experiment_id,
    ):
        result = evaluate_dataset(
            eval_request.data, experiment_id=experiment_id, workspace=workspace
        )
        return EvalScorersResponse(metrics=dict(result.metrics))


@router.post(
    "/eval/judge",
    response_model=EvalJudgeResponse,
    dependencies=[Depends(require(Action.EVAL_RUN))],
)
def eval_judge(
    eval_request: EvalJudgeRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    store: FeedbackStore = Depends(feedback_store_dependency),  # noqa: B008
) -> EvalJudgeResponse:
    tenant_id = _tenant_id(request)
    samples = _sample_chat_traces(settings, tenant_id, eval_request.max_results)
    verdicts = list(judge_samples(samples, eval_request.run_id, store))
    _record_judge_summary(settings, tenant_id, verdicts, eval_request.run_id, samples)

    sample_count = len(verdicts)
    mean_score = sum(v.score for v in verdicts) / sample_count if sample_count else 0.0
    pass_rate = (
        sum(1 for v in verdicts if v.label == "pass") / sample_count if sample_count else 0.0
    )
    drift = _resolve_drift(
        store, eval_request.run_id, eval_request.baseline_run_id, [v.score for v in verdicts]
    )

    return EvalJudgeResponse(
        sample_count=sample_count,
        mean_score=round(mean_score, 3),
        pass_rate=round(pass_rate, 3),
        drift=drift,
    )


@router.post("/eval/judge/stream", response_model=None, dependencies=[Depends(require(Action.EVAL_RUN))])
def eval_judge_stream(
    eval_request: EvalJudgeRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
    store: FeedbackStore = Depends(feedback_store_dependency),  # noqa: B008
) -> Iterator[dict[str, Any]]:
    """Streams one JSON line per judged sample, then one summary line.

    No response_model: verdict lines and the summary line have different
    shapes, and FastAPI's per-item stream validation expects a single shape
    per route — plain dicts still get JSON-encoded automatically.

    MLflow is touched twice, in two short blocks that each end before the next ``yield``: once
    to read the organization's chats, once to record the batch. Nothing is held while judging.
    """
    tenant_id = _tenant_id(request)
    request_id = getattr(request.state, "request_id", "unknown")
    try:
        samples = _sample_chat_traces(settings, tenant_id, eval_request.max_results)
    except Exception:
        logger.exception("eval: could not read the chats to judge (request %s)", request_id)
        yield {"type": "error", "message": f"Evaluation is unavailable. Reference: {request_id}"}
        return

    verdicts = []
    for verdict in judge_samples(samples, eval_request.run_id, store):
        verdicts.append(verdict)
        yield {
            "type": "verdict",
            "score": verdict.score,
            "label": verdict.label,
            "rationale": verdict.rationale,
        }

    try:
        _record_judge_summary(settings, tenant_id, verdicts, eval_request.run_id, samples)
    except Exception:
        # The verdicts are already in the feedback store and with the caller.
        logger.exception("eval: could not record the judge run (request %s)", request_id)

    sample_count = len(verdicts)
    mean_score = sum(v.score for v in verdicts) / sample_count if sample_count else 0.0
    pass_rate = (
        sum(1 for v in verdicts if v.label == "pass") / sample_count if sample_count else 0.0
    )
    drift = _resolve_drift(
        store, eval_request.run_id, eval_request.baseline_run_id, [v.score for v in verdicts]
    )

    yield {
        "type": "summary",
        "sample_count": sample_count,
        "mean_score": round(mean_score, 3),
        "pass_rate": round(pass_rate, 3),
        "drift": drift,
    }


class EvalFeedbackRequest(BaseModel):
    sample_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    label: Literal["approve", "reject"]
    comment: str = ""


class EvalFeedbackResponse(BaseModel):
    sample_id: str
    run_id: str
    label: str


@router.post(
    "/eval/feedback",
    response_model=EvalFeedbackResponse,
    dependencies=[Depends(require(Action.EVAL_FEEDBACK))],
)
def eval_feedback(
    body: EvalFeedbackRequest,
    store: FeedbackStore = Depends(feedback_store_dependency),  # noqa: B008
) -> EvalFeedbackResponse:
    try:
        store.record_human_feedback(body.sample_id, body.run_id, body.label, body.comment)
    except ValueError as exc:
        # record_human_feedback raises this when no judged sample matches
        # (sample_id, run_id) — there's nothing to attach feedback to.
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return EvalFeedbackResponse(sample_id=body.sample_id, run_id=body.run_id, label=body.label)


# ── /eval/retrieval ──────────────────────────────────────────────────────────


class RetrievalQueryRequest(BaseModel):
    query: str = Field(..., min_length=1)
    relevant_chunk_ids: list[str] = Field(..., min_length=1)


class EvalRetrievalRequest(BaseModel):
    queries: list[RetrievalQueryRequest] = Field(..., min_length=1)
    k: int = Field(5, ge=1)
    limit: int = Field(10, ge=1)
    # Accepted for older clients and ignored (see EvalScorersRequest).
    experiment_name: str | None = None


class RetrievalQueryResultResponse(BaseModel):
    query: str
    retrieved_chunk_ids: list[str]
    precision: float
    recall: float
    mrr: float
    ndcg: float
    hit_rate: float


class EvalRetrievalResponse(BaseModel):
    per_query: list[RetrievalQueryResultResponse]
    mean_precision: float
    mean_recall: float
    mean_mrr: float
    mean_ndcg: float
    mean_hit_rate: float
    run_id: str | None


@router.post(
    "/eval/retrieval",
    response_model=EvalRetrievalResponse,
    dependencies=[Depends(require(Action.EVAL_RUN))],
)
def eval_retrieval(
    body: EvalRetrievalRequest,
    request: Request,
    settings: Settings = Depends(settings_dependency),  # noqa: B008
    search: HybridSearch = Depends(eval_search_dependency),  # noqa: B008
) -> EvalRetrievalResponse:
    """Runs real HybridSearch for each query against the live Postgres+pgvector
    store, then scores Precision/Recall/MRR/NDCG/Hit Rate against the caller's
    relevant_chunk_ids. Assumes the corpus is already ingested — this endpoint
    evaluates retrieval quality, it doesn't ingest data."""
    queries = [
        RetrievalQuery(query=q.query, relevant_chunk_ids=set(q.relevant_chunk_ids))
        for q in body.queries
    ]
    with org_experiment(settings, _tenant_id(request), EXPERIMENT_EVAL_RETRIEVAL) as (
        _,
        experiment_id,
    ):
        result = run_retrieval_eval(
            search, queries, k=body.k, limit=body.limit, experiment_id=experiment_id
        )

    return EvalRetrievalResponse(
        per_query=[
            RetrievalQueryResultResponse(
                query=r.query,
                retrieved_chunk_ids=r.retrieved_chunk_ids,
                precision=r.metrics.precision,
                recall=r.metrics.recall,
                mrr=r.metrics.mrr,
                ndcg=r.metrics.ndcg,
                hit_rate=r.metrics.hit_rate,
            )
            for r in result.per_query
        ],
        mean_precision=result.mean_metrics["precision"],
        mean_recall=result.mean_metrics["recall"],
        mean_mrr=result.mean_metrics["mrr"],
        mean_ndcg=result.mean_metrics["ndcg"],
        mean_hit_rate=result.mean_metrics["hit_rate"],
        run_id=result.run_id,
    )


# ── /eval/datasets ───────────────────────────────────────────────────────────


class SyncQaDatasetRequest(BaseModel):
    dataset_version: str = Field(..., min_length=1)
    prompt_name: str = "qa"
    dataset_name: str | None = None
    # Accepted for older clients and ignored (see EvalScorersRequest).
    experiment_name: str | None = None


class SyncDatasetResponse(BaseModel):
    dataset_name: str
    dataset_id: str
    record_count: int


@router.post(
    "/eval/datasets/qa-sync",
    response_model=SyncDatasetResponse,
    dependencies=[Depends(require(Action.EVAL_DATASET_SYNC))],
)
def eval_datasets_qa_sync(
    body: SyncQaDatasetRequest,
    request: Request,
    settings: Settings = Depends(settings_dependency),  # noqa: B008
) -> SyncDatasetResponse:
    """Mirror a local qa_dataset_<version> into a real MLflow Evaluation Dataset."""
    with org_experiment(settings, _tenant_id(request), EXPERIMENT_EVAL_DATASETS) as (
        _,
        experiment_id,
    ):
        try:
            dataset, record_count = sync_qa_dataset(
                dataset_version=body.dataset_version,
                prompt_name=body.prompt_name,
                dataset_name=body.dataset_name,
                experiment_id=experiment_id,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        return SyncDatasetResponse(
            dataset_name=dataset.name, dataset_id=dataset.dataset_id, record_count=record_count
        )


class SyncTraceDatasetRequest(BaseModel):
    # Accepted for older clients and ignored: the traces are the caller's own organization's chats.
    experiment: str | None = None
    dataset_name: str = "production-regression-queue"
    max_results: int = Field(500, ge=1, le=1000)


@router.post(
    "/eval/datasets/trace-sync",
    response_model=SyncDatasetResponse,
    dependencies=[Depends(require(Action.EVAL_DATASET_SYNC))],
)
def eval_datasets_trace_sync(
    body: SyncTraceDatasetRequest,
    request: Request,
    settings: Settings = Depends(model_settings_dependency),  # noqa: B008
) -> SyncDatasetResponse:
    """Judge the organization's recent chats and merge the ones that failed into a review-queue
    MLflow Evaluation Dataset. Calls the configured model once per trace (via the LLM judge), so it
    can be slow for a large batch; MLflow is only touched before and after the judging."""
    tenant_id = _tenant_id(request)
    samples = _sample_chat_traces(settings, tenant_id, body.max_results)
    rows = build_review_rows(samples)

    with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_DATASETS) as (_, experiment_id):
        dataset = get_or_create_dataset(
            body.dataset_name,
            tags={
                "source": "src/ai_engineer_lab/evaluation/judge.py:sample_production_traces",
                "purpose": "production_regression_queue",
            },
            experiment_id=experiment_id,
        )
        if rows:
            dataset.merge_records(rows)
        return SyncDatasetResponse(
            dataset_name=dataset.name, dataset_id=dataset.dataset_id, record_count=len(rows)
        )


# ── /budget ──────────────────────────────────────────────────────────────────


class BudgetResponse(BaseModel):
    user_id: str
    daily_limit: int
    tokens_used_today: int
    daily_cost_usd: float
    monthly_cost_usd: float
    monthly_cost_at_10x_usd: float
    # The caller's organization (docs/guardrails.md): its daily token quota (None = no limit) and what it has used
    # today across all its people. None when the request has no organization.
    organization_daily_limit: int | None = None
    organization_tokens_used_today: int | None = None


@router.get(
    "/budget/{user_id}",
    response_model=BudgetResponse,
    dependencies=[Depends(require(Action.BUDGET_READ, resource=budget_resource))],
)
def get_budget(
    user_id: str,
    request: Request,
    settings: Settings = Depends(settings_dependency),  # noqa: B008
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
) -> BudgetResponse:
    tokens_used_today = tracker.usage_today(user_id) if tracker is not None else 0
    projection: CostProjection = project_monthly_cost(tokens_used_today)
    tenant_id = getattr(request.state, "tenant_id", None)
    tenant_limit, _ = settings.quota_for(tenant_id)
    tenant_used = (
        tracker.tenant_usage_today(tenant_id) if tracker is not None and tenant_id else None
    )

    return BudgetResponse(
        user_id=user_id,
        daily_limit=settings.daily_token_budget,
        tokens_used_today=tokens_used_today,
        daily_cost_usd=projection.daily_cost_usd,
        monthly_cost_usd=projection.monthly_cost_usd,
        monthly_cost_at_10x_usd=projection.monthly_cost_at_10x_usd,
        organization_daily_limit=(tenant_limit or None) if tenant_id else None,
        organization_tokens_used_today=tenant_used,
    )


# ── /agents/hitl ─────────────────────────────────────────────────────────────
#
# Authenticated and tenant-scoped via ``require(...)`` and ``hitl_ledger_dependency``.
# Always uses ``hitl_agent.py``'s default ``DemoActionExecutor`` (a no-op) so no
# caller-supplied payload can execute an arbitrary side effect.


class HitlProposeRequest(BaseModel):
    request: str = Field(..., min_length=1)


class HitlProposeResponse(BaseModel):
    thread_id: str
    status: str
    risk_level: str
    proposed_action: str
    # Populated only when the graph actually paused for a human (medium/high
    # risk); None when risk-based approval auto-approved instead.
    question: str | None = None
    allowed_decisions: list[str] = []
    # Populated only on the auto-approved path, where the action already ran.
    final_answer: str | None = None
    replayed: bool = False


@router.post("/agents/hitl/propose", response_model=HitlProposeResponse)
def hitl_propose(
    body: HitlProposeRequest,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(require(Action.HITL_PROPOSE))],
    checkpointer: Annotated[Any, Depends(hitl_checkpointer_dependency)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> HitlProposeResponse:
    thread_id = str(uuid.uuid4())
    actor = Actor(user.user_id, user.email, user.role)
    # The proposal is on the ledger before anything runs: one that cannot be recorded is not executed.
    _ledger_required(
        lambda: ledger.record_proposal(
            thread_id,
            actor,
            body.request,
            correlation_id=getattr(request.state, "request_id", None),
        )
    )
    # Ownership is recorded before the graph runs, so a crash mid-run can never
    # leave a thread nobody is allowed to resume or inspect.
    try:
        record_thread_owner(store, tenant_id=user.tenant_id, thread_id=thread_id, owner_id=user.user_id)
        grant_sync(
            Resource(ResourceType.HITL_THREAD, thread_id, user.tenant_id, user.user_id),
            user.user_id,
        )
    except BaseException as exc:
        failure_kind = type(exc).__name__
        _ledger_best_effort(lambda: ledger.record_failed(thread_id, failure_kind))
        raise
    graph = build_hitl_graph(checkpointer=checkpointer, store=store)
    config = {"configurable": {"thread_id": thread_id}}

    try:
        result = graph.invoke({"request": body.request}, config=config)
    except ValueError as exc:
        reason = str(exc)
        _ledger_best_effort(lambda: ledger.record_failed(thread_id, reason))
        raise HTTPException(status_code=422, detail=reason) from exc

    interrupts = result.get("__interrupt__", ())
    auto_approved = not interrupts
    _ledger_best_effort(
        lambda: ledger.record_proposed(
            thread_id,
            proposed_action=result.get("proposed_action", body.request),
            risk_level=result.get("risk_level"),
            risk_explanation=result.get("risk_explanation"),
            status=result["status"],
            auto_approved=auto_approved,
            executed_action=result.get("executed_action"),
            result=result.get("final_answer") if auto_approved else None,
        )
    )
    maybe_expire(settings, checkpointer=checkpointer, store=store)
    if interrupts:
        payload = interrupts[0].value
        return HitlProposeResponse(
            thread_id=thread_id,
            status=result["status"],
            risk_level=result.get("risk_level", ""),
            proposed_action=result["proposed_action"],
            question=payload["question"],
            allowed_decisions=payload["allowed_decisions"],
        )

    # Risk-based approval auto-approved a low-risk action — it already
    # ran, with no interrupt() ever called.
    return HitlProposeResponse(
        thread_id=thread_id,
        status=result["status"],
        risk_level=result.get("risk_level", ""),
        proposed_action=result["proposed_action"],
        final_answer=result.get("final_answer", ""),
        replayed=result.get("replayed", False),
    )


def _workflow_kind(row: HitlThread | None) -> Literal["standalone", "agent", "supervisor"]:
    kind = getattr(row, "workflow_kind", "standalone") if row is not None else "standalone"
    if kind in {"agent", "supervisor"}:
        return kind  # type: ignore[return-value]
    return "standalone"


def _pending_approval(
    thread_id: str,
    payload: Any,
    *,
    fallback_workflow: Literal["standalone", "agent", "supervisor"] = "agent",
) -> PendingApproval:
    raw = payload if isinstance(payload, dict) else {}
    kind_raw = raw.get("workflow_kind", fallback_workflow)
    workflow_kind: Literal["standalone", "agent", "supervisor"] = (
        kind_raw if kind_raw in {"standalone", "agent", "supervisor"} else fallback_workflow
    )
    raw_input = str(raw.get("tool_input", ""))
    tool_input = redact_sensitive_info(raw_input).redacted_text
    proposed_action = redact_sensitive_info(str(raw.get("proposed_action", ""))).redacted_text
    tool_name = str(raw["tool"]) if raw.get("tool") else None
    tool_meta = TOOLS.get(tool_name) if tool_name else None
    allow_empty_edit = bool(raw.get("allow_empty_edit")) or (
        tool_meta is not None and tool_meta.example_input == ""
    )
    return PendingApproval(
        thread_id=thread_id,
        workflow_kind=workflow_kind,
        agent=str(raw["agent"]) if raw.get("agent") else None,
        tool=tool_name,
        tool_input=tool_input,
        proposed_action=proposed_action,
        question=str(raw.get("question") or "Approve the proposed action?"),
        risk_level=str(raw.get("risk_level") or "medium"),
        risk_explanation=str(raw.get("risk_explanation") or ""),
        allowed_decisions=list(raw.get("allowed_decisions") or ["approve", "reject", "edit"]),
        tool_input_redacted=tool_input != raw_input,
        allow_empty_edit=allow_empty_edit,
    )


def _allow_empty_edit(row: HitlThread | None) -> bool:
    if row is None or row.workflow_kind not in {"agent", "supervisor"} or not row.tool_name:
        return False
    tool_meta = TOOLS.get(row.tool_name)
    return tool_meta is not None and tool_meta.example_input == ""


def _validate_edit_input(
    body_decision: str | None,
    edited_action: str | None,
    *,
    row: HitlThread | None,
    settings: Settings,
    request_id: str,
) -> str | None:
    """Validate and screen an edited action/tool input before claiming or executing."""
    if body_decision != "edit":
        return None
    raw = "" if edited_action is None else edited_action
    trimmed = raw.strip()
    if not trimmed and not _allow_empty_edit(row):
        raise HTTPException(
            status_code=422, detail="edited_action is required when decision is 'edit'"
        )
    if trimmed:
        verdict = screen_input(trimmed, settings, request_id=request_id)
        if verdict.blocked:
            raise HTTPException(status_code=422, detail=verdict.detail())
    return trimmed


def _restore_agent_context(
    graph: Any, config: dict[str, Any], settings: Settings
) -> tuple[str | None, ReplyStyle | None]:
    """Read the model endpoint and reply style saved on a paused built-in agent checkpoint."""
    try:
        values = graph.get_state(config).values or {}
    except Exception:
        return None, None
    saved_model: str | None = None
    candidate = values.get("model")
    if isinstance(candidate, str) and candidate:
        try:
            saved_model = resolve_llm_model(candidate, settings)
        except ValueError:
            saved_model = None
    saved_style: ReplyStyle | None = None
    raw_style = values.get("reply_style")
    if isinstance(raw_style, dict) and raw_style.get("name"):
        try:
            saved_style = ReplyStyle(
                name=str(raw_style["name"]),
                temperature=raw_style.get("temperature"),
                top_p=raw_style.get("top_p"),
                max_tokens=raw_style.get("max_tokens"),
                instruction=raw_style.get("instruction"),
            )
        except TypeError:
            saved_style = None
    return saved_model, saved_style


def _save_resumed_history(
    settings: Settings,
    user: AuthenticatedUser,
    row: HitlThread | None,
    *,
    answer: str,
    status: str,
    thread_id: str,
    trace_id: str | None,
    total_tokens: int,
) -> tuple[str | None, int | None]:
    """Append the resumed outcome to the thread's saved conversation (best effort)."""
    if row is None or not row.conversation_id:
        return None, None
    try:
        session = ChatHistorySession(settings, user, conversation_id=row.conversation_id)
        saved = session.save(
            row.request,
            answer,
            source="agent",
            answer_metadata={
                "agent": row.agent_name or row.workflow_kind,
                "hitl_thread_id": thread_id,
                "hitl_status": status,
                "total_tokens": total_tokens,
                **({"trace_id": trace_id} if trace_id else {}),
            },
        )
        if saved.get("history_saved"):
            return saved.get("conversation_id"), saved.get("message_seq")
    except Exception:
        logger.exception("hitl: could not save resumed answer to conversation %s", row.conversation_id)
    return row.conversation_id, None


def _build_workflow_graph(
    row: HitlThread | None,
    *,
    checkpointer: Any,
    store: Any,
    policy: RunPolicy | None = None,
) -> Any:
    kind = _workflow_kind(row)
    if kind == "agent":
        return agent.build_graph(checkpointer=checkpointer, store=store)
    if kind == "supervisor":
        return build_supervisor_graph(policy=policy, checkpointer=checkpointer, store=store)
    return build_hitl_graph(checkpointer=checkpointer, store=store)


class HitlResumeRequest(BaseModel):
    thread_id: str = Field(..., min_length=1)
    decision: Literal["approve", "reject", "edit"]
    edited_action: str | None = None
    reason: str = ""


class HitlResumeResponse(BaseModel):
    thread_id: str
    status: str
    final_answer: str
    replayed: bool = False
    risk_level: str | None = None
    workflow_kind: str = "standalone"
    pending_approval: PendingApproval | None = None
    total_tokens: int = 0
    trace_id: str | None = None
    conversation_id: str | None = None
    message_seq: int | None = None


@dataclass(frozen=True)
class _WorkflowContext:
    settings: Settings
    request_id: str
    ledger: HitlLedger
    row: HitlThread | None
    actor: Actor
    user: AuthenticatedUser | None = None
    tracker: TokenBudgetTracker | None = None
    meter: Any = None
    web: Any = None
    trace_id: str | None = None
    is_rewind: bool = False
    from_checkpoint_id: str | None = None
    decision: str | None = None
    reason: str = ""
    edited_action: str | None = None


def _record_workflow_tokens(
    ctx: _WorkflowContext,
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    total_tokens: int,
) -> None:
    if workflow_kind not in {"agent", "supervisor"} or total_tokens <= 0 or ctx.user is None:
        return
    agent_label = ctx.row.agent_name if ctx.row is not None and ctx.row.agent_name else workflow_kind
    usage = (
        events_from_meter(
            ctx.meter,
            tenant_id=ctx.user.tenant_id,
            user_id=ctx.user.user_id,
            source="agent",
            project_id=_agent_workspace(ctx.user.tenant_id, agent_label),
        )
        if ctx.meter is not None and ctx.meter.calls and ctx.user.tenant_id
        else []
    )
    record_tokens(
        ctx.tracker, ctx.user.user_id, total_tokens, ctx.request_id, ctx.user.tenant_id, usage=usage
    )


def _record_workflow_ledger(
    thread_id: str,
    ctx: _WorkflowContext,
    result: dict[str, Any],
    answer: str,
    status: str,
    policy_denied: bool,
) -> None:
    if ctx.row is None:
        return
    if ctx.is_rewind and ctx.from_checkpoint_id is not None:
        checkpoint_id = ctx.from_checkpoint_id
        _ledger_best_effort(
            lambda: ctx.ledger.record_rewind(
                thread_id, ctx.actor, from_checkpoint_id=checkpoint_id, decision=ctx.decision,
                reason=ctx.reason, edited_action=ctx.edited_action if ctx.decision == "edit" else None,
                status=status, executed_action=result.get("executed_action"), result=answer,
            )
        )  # fmt: skip
        return
    _ledger_best_effort(
        lambda: ctx.ledger.record_outcome(
            thread_id,
            status=status,
            executed_action=result.get("executed_action"),
            result=answer,
            actor=None if policy_denied else ctx.actor,
            policy_denied=policy_denied,
        )
    )


def _awaiting_approval_response(
    thread_id: str,
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    pending_payload: Any,
    ctx: _WorkflowContext,
    total_tokens: int,
) -> HitlResumeResponse:
    pending = _pending_approval(thread_id, pending_payload, fallback_workflow=workflow_kind)
    if ctx.row is not None:
        _ledger_best_effort(
            lambda: ctx.ledger.record_proposed(
                thread_id,
                proposed_action=pending.proposed_action,
                risk_level=pending.risk_level,
                risk_explanation=pending.risk_explanation,
                status="awaiting_approval",
                agent_name=pending.agent,
                tool_name=pending.tool,
                tool_input=pending.tool_input,
            )
        )
    return HitlResumeResponse(
        thread_id=thread_id,
        status="awaiting_approval",
        final_answer="",
        replayed=False,
        risk_level=pending.risk_level,
        workflow_kind=workflow_kind,
        pending_approval=pending,
        total_tokens=total_tokens,
        trace_id=ctx.trace_id,
        conversation_id=ctx.row.conversation_id if ctx.row is not None else None,
    )


def _finalize_workflow_response(
    thread_id: str,
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    result: dict[str, Any],
    ctx: _WorkflowContext,
) -> HitlResumeResponse:
    total_tokens = (ctx.meter.total_tokens if ctx.meter is not None else 0) + (
        ctx.web.tokens if ctx.web is not None else 0
    )
    _record_workflow_tokens(ctx, workflow_kind, total_tokens)

    interrupts = result.get("__interrupt__") or ()
    if interrupts:
        return _awaiting_approval_response(
            thread_id, workflow_kind, interrupts[0].value, ctx, total_tokens
        )

    answer = result.get("final_answer", "")
    if workflow_kind in {"agent", "supervisor"} and answer:
        output = OutputFilter(ctx.settings, request_id=ctx.request_id)
        answer = output.withhold_unsafe(output.apply(answer))
        if ctx.web is not None and ctx.web.calls:
            answer, links_removed = neutralize_links(answer, ctx.web.hosts)
            count_links_removed("agent", links_removed, request_id=ctx.request_id)
    policy_denied = bool(result.get("policy_denied"))
    raw_status = result.get("status", "") or "completed"
    status = normalize_status(raw_status) if workflow_kind != "standalone" else raw_status
    _record_workflow_ledger(thread_id, ctx, result, answer, status, policy_denied)

    conv_id: str | None = None
    msg_seq: int | None = None
    if workflow_kind in {"agent", "supervisor"} and ctx.user is not None and not ctx.is_rewind:
        conv_id, msg_seq = _save_resumed_history(
            ctx.settings,
            ctx.user,
            ctx.row,
            answer=answer,
            status=status,
            thread_id=thread_id,
            trace_id=ctx.trace_id,
            total_tokens=total_tokens,
        )
    return HitlResumeResponse(
        thread_id=thread_id,
        status=status,
        final_answer=answer,
        replayed=bool(result.get("replayed", False)),
        risk_level=result.get("risk_level"),
        workflow_kind=workflow_kind,
        total_tokens=total_tokens,
        trace_id=ctx.trace_id,
        conversation_id=conv_id,
        message_seq=msg_seq,
    )


def _workflow_policy(
    user: AuthenticatedUser,
    row: HitlThread | None,
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    settings: Settings,
) -> RunPolicy | None:
    if workflow_kind not in {"agent", "supervisor"}:
        return None
    initial_agents = (
        _agents_this_user_may_run(user, user.tenant_id, row.agent_name or "auto")
        if workflow_kind == "supervisor" and row is not None
        else None
    )
    return live_run_policy(
        user,
        user.tenant_id,
        ttl_seconds=getattr(settings, "agent_policy_ttl_seconds", 15.0),
        initial_agents=initial_agents,
    )


def _claim_resume_decision(
    ledger: HitlLedger,
    thread_id: str,
    actor: Actor,
    decision: str,
    reason: str,
    edited_input: str | None,
) -> None:
    # Atomically claim awaiting_approval -> approved/rejected so concurrent resumes cannot both run.
    claimed: list[bool] = []
    _ledger_required(
        lambda: claimed.append(
            ledger.claim_decision(
                thread_id,
                actor,
                decision,
                reason=reason,
                edited_action=edited_input if decision == "edit" else None,
            )
        )
    )
    if not claimed or not claimed[0]:
        raise HTTPException(
            409,
            "This thread is not waiting for a decision (it was already decided, deleted, or expired).",
        )


def _invoke_agent_workflow(
    span_name: str,
    graph: Any,
    invoke_fn: Callable[[], dict[str, Any]],
    *,
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    thread_id: str,
    settings: Settings,
    user: AuthenticatedUser,
    request_id: str,
    policy: RunPolicy | None,
    config: dict[str, Any],
) -> tuple[dict[str, Any], Any, Any, str | None]:
    if workflow_kind not in {"agent", "supervisor"}:
        return invoke_fn(), None, None, None
    saved_model, saved_style = (
        _restore_agent_context(graph, config, settings)
        if workflow_kind == "agent"
        else (None, None)
    )
    with (
        org_experiment(settings, user.tenant_id, EXPERIMENT_AGENT),
        mlflow.start_span(
            name=span_name,
            span_type=SpanType.AGENT,
            attributes={"thread_id": thread_id, "workflow_kind": workflow_kind, REQUEST_ID_ATTR: request_id},
        ) as root,
        measure() as meter,
        use_llm_model(saved_model) if saved_model else nullcontext(),
        use_reply_style(saved_style) if saved_style is not None else nullcontext(),
        agent.use_run_policy(policy) if workflow_kind == "agent" else nullcontext(),
        use_redactor(lambda text: redact_sensitive_info(text).redacted_text),
        collect_web_search(
            getattr(settings, "web_search_max_per_run", 3),
            request_id=request_id,
            tenant_id=user.tenant_id,
            user_id=user.user_id,
        ) as web,
        run_deadline(getattr(settings, "agent_run_deadline_seconds", None)),
    ):
        result = invoke_fn()
        trace_id = str(getattr(root, "trace_id", "")) or None
        root.set_attribute(CHAT_TOTAL_TOKENS_ATTR, meter.total_tokens + web.tokens)
        root.set_outputs({"status": result.get("status", ""), "workflow_kind": workflow_kind})
    return result, meter, web, trace_id


def _record_workflow_stopped_spend(
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    tracker: TokenBudgetTracker | None,
    meter: Any,
    web: Any,
    user: AuthenticatedUser,
    request_id: str,
    agent_label: str,
) -> None:
    if workflow_kind in {"agent", "supervisor"} and meter is not None:
        _spend_of_stopped_run(tracker, meter, web, user.tenant_id, user.user_id, request_id, agent_label)


def _release_resume_decision(
    ledger: HitlLedger, row: HitlThread | None, thread_id: str, error_text: str
) -> None:
    if row is not None:
        _ledger_best_effort(lambda: ledger.release_decision(thread_id, error=error_text))


def _agent_label_for(row: HitlThread | None, workflow_kind: str) -> str:
    return row.agent_name if row is not None and row.agent_name else workflow_kind


@router.post(
    "/agents/hitl/resume",
    response_model=HitlResumeResponse,
    responses={
        409: {"description": "The thread is not waiting for a decision (it already finished)."},
        410: {
            "description": "The thread's time-travel window ended and its checkpoints were deleted."
        },
    },
)
def hitl_resume(
    body: HitlResumeRequest,
    request: Request,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.HITL_APPROVE, resource=hitl_thread_from_body))
    ],
    checkpointer: Annotated[Any, Depends(hitl_checkpointer_dependency)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    settings: Annotated[Settings, Depends(model_settings_dependency)],
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
) -> HitlResumeResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    row = _ledger_thread(ledger, body.thread_id)
    _refuse_if_expired(row)
    edited_input = _validate_edit_input(
        body.decision, body.edited_action, row=row, settings=settings, request_id=request_id
    )
    workflow_kind = _workflow_kind(row)
    agent_label = _agent_label_for(row, workflow_kind)
    if workflow_kind in {"agent", "supervisor"} and body.decision != "reject":
        enforce_limits(request, _agent_workspace(user.tenant_id, agent_label), tracker)
    policy = _workflow_policy(user, row, workflow_kind, settings)
    graph = _build_workflow_graph(row, checkpointer=checkpointer, store=store, policy=policy)
    config = {"configurable": {"thread_id": body.thread_id}}
    _refuse_if_finished(graph, config, "resume")

    decision: dict[str, str] = {"decision": body.decision, "reason": body.reason}
    if body.decision == "edit":
        decision["edited_action"] = edited_input or ""

    actor = Actor(user.user_id, user.email, user.role)
    if row is not None:
        _claim_resume_decision(ledger, body.thread_id, actor, body.decision, body.reason, edited_input)

    meter: Any = None
    web: Any = None
    trace_id: str | None = None
    try:
        result, meter, web, trace_id = _invoke_agent_workflow(
            "chat-agent-resume",
            graph,
            lambda: graph.invoke(Command(resume=decision), config=config),
            workflow_kind=workflow_kind,
            thread_id=body.thread_id,
            settings=settings,
            user=user,
            request_id=request_id,
            policy=policy,
            config=config,
        )
    except ValueError as exc:
        _release_resume_decision(ledger, row, body.thread_id, str(exc))
        _record_workflow_stopped_spend(workflow_kind, tracker, meter, web, user, request_id, agent_label)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        _release_resume_decision(ledger, row, body.thread_id, f"KeyError:{exc}")
        raise HTTPException(
            status_code=404, detail=f"no pending approval found for thread_id={body.thread_id!r}"
        ) from exc
    except DeadlineExceeded:
        # Do NOT release the decision claim: graph.invoke may already have executed a side effect.
        _record_workflow_stopped_spend(workflow_kind, tracker, meter, web, user, request_id, agent_label)
        raise HTTPException(status_code=504, detail=RUN_TIMED_OUT) from None
    except Exception:
        # Keep the claim held so retries cannot re-execute an action that may already have run.
        _record_workflow_stopped_spend(workflow_kind, tracker, meter, web, user, request_id, agent_label)
        raise

    return _finalize_workflow_response(
        body.thread_id,
        workflow_kind,
        result,
        _WorkflowContext(
            settings=settings,
            request_id=request_id,
            ledger=ledger,
            row=row,
            actor=actor,
            user=user,
            tracker=tracker,
            meter=meter,
            web=web,
            trace_id=trace_id,
        ),
    )


# ── /agents/hitl/history, /agents/hitl/rewind ────────────────────────────────


class HitlCheckpointSummary(BaseModel):
    step: int
    checkpoint_id: str
    # The checkpoint this one followed. Two checkpoints with the same parent are two branches of the thread (a rewind
    # forked it); the first entry of the list is the tip the thread is at now.
    parent_checkpoint_id: str | None = None
    next: list[str]
    status: str | None = None
    risk_level: str | None = None
    # "auto_approved" (risk-based approval) vs "approve"/"reject"/"edit"
    # (a real human decision) — lets a UI tell the two apart in the timeline.
    approval_decision: str | None = None


class HitlHistoryResponse(BaseModel):
    thread_id: str
    checkpoints: list[HitlCheckpointSummary]


@router.get(
    "/agents/hitl/history",
    response_model=HitlHistoryResponse,
    dependencies=[
        Depends(require(Action.HITL_READ, resource=hitl_thread_from_query)),
    ],
    responses={
        410: {
            "description": "The thread's time-travel window ended and its checkpoints were deleted."
        }
    },
)
def hitl_history(
    thread_id: str,
    checkpointer: Annotated[Any, Depends(hitl_checkpointer_dependency)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
) -> HitlHistoryResponse:
    row = _ledger_thread(ledger, thread_id)
    _refuse_if_expired(row)
    graph = _build_workflow_graph(row, checkpointer=checkpointer, store=store)
    checkpoints = list_checkpoints(graph, thread_id)
    if not checkpoints:
        raise HTTPException(
            status_code=404, detail=f"no checkpoints found for thread_id={thread_id!r}"
        )

    return HitlHistoryResponse(
        thread_id=thread_id,
        checkpoints=[
            HitlCheckpointSummary(
                step=entry["step"],
                checkpoint_id=entry["checkpoint_id"],
                parent_checkpoint_id=entry.get("parent_checkpoint_id"),
                next=list(entry["next"]),
                status=entry["values"].get("status"),
                risk_level=entry["values"].get("risk_level"),
                approval_decision=entry["values"].get("approval", {}).get("decision"),
            )
            for entry in checkpoints
        ],
    )


class HitlRewindRequest(BaseModel):
    thread_id: str = Field(..., min_length=1)
    checkpoint_id: str = Field(..., min_length=1)
    # Optional what-if override: replay as though the human had decided
    # differently at this checkpoint, instead of a literal replay.
    decision: Literal["approve", "reject", "edit"] | None = None
    edited_action: str | None = None
    reason: str = ""


def _apply_rewind_edit(
    update: dict[str, Any],
    snap_values: dict[str, Any],
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    edited: str,
) -> None:
    if workflow_kind == "standalone":
        update["proposed_action"] = edited
        return
    if workflow_kind == "agent":
        tool_name = snap_values.get("selected_tool", "")
        update["tool_input"] = edited
    else:
        pending_action = dict(snap_values.get("action") or {})
        tool_name = pending_action.get("tool", "")
        update["action"] = {**pending_action, "input": edited}
    update["proposed_action"] = f"{tool_name}: {edited}" if edited else tool_name


def _prepare_rewind_override(
    body: HitlRewindRequest,
    graph: Any,
    base_config: dict[str, Any],
    workflow_kind: Literal["standalone", "agent", "supervisor"],
    edited_input: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    if not body.decision:
        return None, None
    decision: dict[str, str] = {"decision": body.decision, "reason": body.reason}
    update: dict[str, Any] = {
        "approval": decision,
        "status": "rejected" if body.decision == "reject" else "approved",
    }
    snap = graph.get_state(base_config)
    if not snap.values and not snap.next:
        raise KeyError(body.checkpoint_id)
    if tuple(snap.next) != ("request_approval",):
        raise HTTPException(
            409,
            "A decision override can only be applied at a checkpoint waiting at 'request_approval'.",
        )
    if body.decision == "edit":
        edited = edited_input or ""
        decision["edited_action"] = edited
        _apply_rewind_edit(update, snap.values or {}, workflow_kind, edited)
    return update, "request_approval"


def _record_rewind_failure(
    ledger: HitlLedger,
    row: HitlThread | None,
    actor: Actor,
    body: HitlRewindRequest,
    edited_input: str | None,
    exc: Exception,
) -> None:
    if row is None:
        return
    failure = type(exc).__name__
    _ledger_best_effort(
        lambda: ledger.record_rewind(
            body.thread_id, actor, from_checkpoint_id=body.checkpoint_id, decision=body.decision,
            reason=body.reason, edited_action=edited_input if body.decision == "edit" else None,
            error=failure,
        )
    )  # fmt: skip


@router.post(
    "/agents/hitl/rewind",
    response_model=HitlResumeResponse,
    responses={
        410: {
            "description": "The thread's time-travel window ended and its checkpoints were deleted."
        }
    },
)
def hitl_rewind(
    body: HitlRewindRequest,
    request: Request,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.HITL_REWIND, resource=hitl_thread_from_body))
    ],
    checkpointer: Annotated[Any, Depends(hitl_checkpointer_dependency)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    settings: Annotated[Settings, Depends(model_settings_dependency)],
    tracker: TokenBudgetTracker | None = Depends(budget_tracker_dependency),  # noqa: B008
) -> HitlResumeResponse:
    """Fork a thread from an earlier checkpoint and replay forward — literally
    by default, or with `decision` set to replay as though the human had
    chosen differently at that checkpoint. The what-if path only works because
    request_approval (hitl_agent.py, agent.py, supervisor.py) is a plain node
    that just records the decision; a separate routing node, registered via
    add_conditional_edges, decides execute vs reject — update_state(as_node=...)
    needs that real, static edge to know what to replay next."""
    request_id = getattr(request.state, "request_id", "unknown")
    row = _ledger_thread(ledger, body.thread_id)
    _refuse_if_expired(row)
    edited_input = _validate_edit_input(
        body.decision, body.edited_action, row=row, settings=settings, request_id=request_id
    )
    workflow_kind = _workflow_kind(row)
    agent_label = row.agent_name if row is not None and row.agent_name else workflow_kind
    if workflow_kind in {"agent", "supervisor"} and body.decision != "reject":
        enforce_limits(request, _agent_workspace(user.tenant_id, agent_label), tracker)
    policy = _workflow_policy(user, row, workflow_kind, settings)
    graph = _build_workflow_graph(row, checkpointer=checkpointer, store=store, policy=policy)
    actor = Actor(user.user_id, user.email, user.role)
    meter: Any = None
    web: Any = None
    trace_id: str | None = None
    base_config = {
        "configurable": {
            "thread_id": body.thread_id,
            "checkpoint_ns": "",
            "checkpoint_id": body.checkpoint_id,
        }
    }
    try:
        update, as_node = _prepare_rewind_override(
            body, graph, base_config, workflow_kind, edited_input
        )
        result, meter, web, trace_id = _invoke_agent_workflow(
            "chat-agent-rewind",
            graph,
            lambda: rewind(graph, body.thread_id, body.checkpoint_id, update=update, as_node=as_node),
            workflow_kind=workflow_kind,
            thread_id=body.thread_id,
            settings=settings,
            user=user,
            request_id=request_id,
            policy=policy,
            config=base_config,
        )
    except HTTPException:
        raise
    except (KeyError, EmptyInputError) as exc:
        _record_rewind_failure(ledger, row, actor, body, edited_input, exc)
        raise HTTPException(
            status_code=404,
            detail=f"no checkpoint {body.checkpoint_id!r} found for thread_id={body.thread_id!r}",
        ) from exc
    except DeadlineExceeded:
        if workflow_kind in {"agent", "supervisor"} and meter is not None:
            _spend_of_stopped_run(tracker, meter, web, user.tenant_id, user.user_id, request_id, agent_label)
        raise HTTPException(status_code=504, detail=RUN_TIMED_OUT) from None
    except Exception as exc:
        if workflow_kind in {"agent", "supervisor"} and meter is not None:
            _spend_of_stopped_run(tracker, meter, web, user.tenant_id, user.user_id, request_id, agent_label)
        _record_rewind_failure(ledger, row, actor, body, edited_input, exc)
        raise

    return _finalize_workflow_response(
        body.thread_id,
        workflow_kind,
        result,
        _WorkflowContext(
            settings=settings,
            request_id=request_id,
            ledger=ledger,
            row=row,
            actor=actor,
            user=user,
            tracker=tracker,
            meter=meter,
            web=web,
            trace_id=trace_id,
            is_rewind=True,
            from_checkpoint_id=body.checkpoint_id,
            decision=body.decision,
            reason=body.reason,
            edited_action=edited_input if body.decision == "edit" else None,
        ),
    )


# ── the approval ledger (docs/hitl_time_travel.md) ───────────────────────────


class HitlThreadResponse(BaseModel):
    thread_id: str
    owner_id: str
    owner_email: str | None
    owner_role: str | None
    request: str
    proposed_action: str | None
    executed_action: str | None
    risk_level: str | None
    risk_explanation: str | None
    status: str
    auto_approved: bool
    decision: str | None
    decision_reason: str | None
    edited_action: str | None
    decided_by: str | None
    decided_by_email: str | None
    decided_by_role: str | None
    decided_at: datetime | None
    result: str | None
    rewind_count: int
    # How long time travel (history and rewind) lasts for this thread, and when it ends. The window counts from the
    # thread's last activity; once it ends the checkpoints are deleted and the status is "expired".
    time_travel_days: float
    time_travel_expires_at: datetime
    days_left: float
    created_at: datetime
    updated_at: datetime
    expired_at: datetime | None
    deleted_at: datetime | None = None  # set when the owner deleted the run (only administrators still see it)
    workflow_kind: str = "standalone"
    agent_name: str | None = None
    tool_name: str | None = None
    tool_input: str | None = None
    conversation_id: str | None = None


class HitlEventResponse(BaseModel):
    id: int
    event: str
    actor_id: str | None
    actor_email: str | None
    actor_role: str | None
    detail: dict[str, Any]
    created_at: datetime


class HitlThreadDetailResponse(BaseModel):
    thread: HitlThreadResponse
    events: list[HitlEventResponse]


HitlStatus = Literal[
    "proposed", "awaiting_approval", "approved", "rejected", "completed", "failed", "expired"
]


def _thread_response(thread: HitlThread) -> HitlThreadResponse:
    fields = {
        name: getattr(thread, name)
        for name in HitlThreadResponse.model_fields
        if hasattr(thread, name)
    }
    return HitlThreadResponse(**{**fields, "days_left": thread.days_left()})


def _ledger_required(write: Callable[[], Any]) -> None:
    """A ledger write that must succeed before anything is executed: without it the action would have no record."""
    try:
        write()
    except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
        raise HTTPException(
            503,
            "The approval ledger is temporarily unavailable, so nothing was executed. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc


def _ledger_best_effort(write: Callable[[], Any]) -> None:
    """A ledger write after the fact. The thread's state is in its checkpoints, so a failure here is logged and
    never turned into an error for a decision that has already been applied."""
    try:
        write()
    except Exception:
        logger.exception("hitl ledger: could not record an outcome")


def _ledger_thread(ledger: HitlLedger, thread_id: str) -> HitlThread | None:
    """The thread's ledger row, or None for a thread that predates the ledger."""
    try:
        return ledger.find(thread_id)
    except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
        raise HTTPException(
            503,
            "The approval ledger is temporarily unavailable. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc


def _refuse_if_expired(row: HitlThread | None) -> None:
    if row is not None and row.status == "expired":
        raise HTTPException(
            410,
            f"The time-travel window of this thread ({row.time_travel_days:g} days) has ended and its history was "
            "deleted: it can no longer be resumed or rewound. Propose the action again.",
        )


def _refuse_if_finished(graph: Any, config: dict[str, Any], what: str) -> None:
    """Resuming a thread that already ran to its end used to be a silent no-op that returned the old result,
    as if the new decision had been applied. Say so instead."""
    state = graph.get_state(config)
    if state.values and not state.next:
        raise HTTPException(
            409,
            f"This thread is already {state.values.get('status')}: nothing is waiting for a decision, so your "
            f"{what} was not applied. To go back to an earlier point, use /agents/hitl/rewind.",
        )


@router.get("/agents/hitl/threads/page")
def hitl_thread_page(
    user: Annotated[AuthenticatedUser, Depends(require(Action.HITL_LIST))],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    status: HitlStatus | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    from ai_engineer_lab.api.pagination import decode_cursor, encode_cursor

    context = f"runs:{status}"
    before, before_id = decode_cursor(cursor, context)
    rows = ledger.list_threads(
        owner_id=user.user_id, status=status, before=before, before_id=before_id, limit=limit + 1
    )
    items = rows[:limit]
    more = len(rows) > limit
    return {
        "items": [_thread_response(t) for t in items],
        "has_more": more,
        "next_cursor": encode_cursor(items[-1].created_at, items[-1].thread_id, context)
        if more
        else None,
    }


@router.get("/agents/hitl/threads", response_model=list[HitlThreadResponse])
def hitl_my_threads(
    user: Annotated[AuthenticatedUser, Depends(require(Action.HITL_LIST))],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    status: HitlStatus | None = None,
    risk_level: str | None = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[HitlThreadResponse]:
    """The caller's own approval threads, newest first: what they proposed, how it was decided, and how much time
    travel each has left."""
    threads = ledger.list_threads(
        owner_id=user.user_id, status=status, risk_level=risk_level, before=before, limit=limit
    )
    return [_thread_response(t) for t in threads]


@router.get("/admin/hitl/threads", response_model=list[HitlThreadResponse])
def hitl_tenant_threads(
    _: Annotated[AuthenticatedUser, Depends(require(Action.HITL_LIST_ALL))],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
    status: HitlStatus | None = None,
    risk_level: str | None = None,
    owner_id: str | None = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[HitlThreadResponse]:
    """Every approval thread of the organization, for an administrator: view only. An administrator cannot approve,
    reject or rewind a thread that is not their own."""
    threads = ledger.list_threads(
        owner_id=owner_id,
        status=status,
        risk_level=risk_level,
        before=before,
        limit=limit,
        include_deleted=True,
    )
    return [_thread_response(t) for t in threads]


@router.delete("/agents/hitl/threads/{thread_id}", status_code=204)
def hitl_delete_thread(
    thread_id: str,
    user: Annotated[
        AuthenticatedUser, Depends(require(Action.HITL_DELETE, resource=hitl_thread_from_query))
    ],
    checkpointer: Annotated[Any, Depends(hitl_checkpointer_dependency)],
    store: Annotated[Any, Depends(hitl_store_dependency)],
    ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)],
) -> Response:
    """Delete one of the caller's own runs, whatever its state.

    The checkpoints go first, so the run can no longer be resumed or rewound (a proposal still waiting for approval is
    simply never executed); then the ledger row is marked deleted and the ownership record dropped, so the run is out of
    the owner's list and answers 404. The row itself stays as the organization's record and is shown to administrators
    until ``HITL_LEDGER_RETENTION_DAYS`` removes it. Each step can be repeated, so a failure part-way is fixed by
    trying again."""
    try:
        checkpointer.delete_thread(thread_id)
        forget_idempotency(store, thread_id)
    except Exception:
        logger.exception("hitl: could not delete the checkpoints of thread %s", thread_id)
        raise HTTPException(503, "The run could not be deleted. Try again shortly.") from None
    _ledger_required(lambda: ledger.mark_deleted(thread_id))
    forget_thread_owner(store, tenant_id=user.tenant_id, thread_id=thread_id)
    return Response(status_code=204)


@router.get(
    "/agents/hitl/threads/{thread_id}",
    response_model=HitlThreadDetailResponse,
    dependencies=[Depends(require(Action.HITL_READ, resource=hitl_thread_from_query))],
)
def hitl_thread_detail(
    thread_id: str, ledger: Annotated[HitlLedger, Depends(hitl_ledger_dependency)]
) -> HitlThreadDetailResponse:
    """One thread's ledger row and its events (proposed, decided, rewound, expired), each with who did it."""
    row = _ledger_thread(ledger, thread_id)
    if row is None:
        raise HTTPException(404, "Not found.")
    return HitlThreadDetailResponse(
        thread=_thread_response(row),
        events=[
            HitlEventResponse(
                id=e.id, event=e.event, actor_id=e.actor_id, actor_email=e.actor_email,
                actor_role=e.actor_role, detail=e.detail, created_at=e.created_at,
            )
            for e in ledger.events(thread_id)
        ],
    )  # fmt: skip
