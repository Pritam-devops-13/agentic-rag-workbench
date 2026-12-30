"""LangGraph-based task classification and specialist-model selection.

The classifier may suggest only a task category. Endpoint names always come
from trusted settings, so prompt content cannot make the application call an
unmanaged gateway endpoint.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, ValidationError

from ai_engineer_lab.clients.llm import get_llm_client, resolve_llm_model
from ai_engineer_lab.clients.style_call import error_text, is_unsupported_or_deprecated
from ai_engineer_lab.clients.usage import record as record_usage
from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.graphs._helpers import extract_json
from ai_engineer_lab.graphs.context import with_context


class TaskType(StrEnum):
    CODE = "code"
    TOOL = "tool"
    GENERAL = "general"


class RoutingDecision(BaseModel):
    task_type: Literal["code", "tool", "general"]
    reason: str = ""


class ModelRoutingState(TypedDict, total=False):
    question: str
    context: str  # earlier turns of a saved conversation, rendered (graphs/context.py)
    requested_model: str | None
    task_type: str
    selected_model: str
    routing_model: str | None
    routing_source: str
    routing_reason: str
    routing_tokens: int
    dynamic: bool


_CODE_TERMS = re.compile(
    r"\b(code|coding|program|programming|python|javascript|typescript|java|kotlin|rust|golang|"
    r"sql|api|function|class|debug|refactor|compile|exception|stack trace|regex|dockerfile)\b",
    re.IGNORECASE,
)
_TOOL_TERMS = re.compile(
    r"\b(calculate|calculator|arithmetic|multiply|divide|sum|percentage|today|current date|"
    r"what date|lookup)\b",
    re.IGNORECASE,
)
_MATH_EXPRESSION = re.compile(r"^[-+*/().\d\s%^]+$")
_MATH_IN_TEXT = re.compile(r"\b\d+(?:\.\d+)?\s*[+\-*/%^]\s*\d+(?:\.\d+)?\b")
_DIRECT_LOOKUP = re.compile(
    r"\b(?:what is|define|look up)\s+(?:mlflow|langgraph|python|ollama)\b",
    re.IGNORECASE,
)
_GENERAL_TERMS = re.compile(
    r"(?:^\s*(?:hi|hello|hey|thanks?|thank you)\b|"
    r"\b(?:explain|summarize|compare|brainstorm|translate|why does|why is|tell me about)\b|"
    r"\bwrite (?:an? )?(?:email|story|summary|paragraph|outline)\b)",
    re.IGNORECASE,
)


def _deterministic_task(question: str) -> TaskType | None:
    """Return a task only when an inexpensive rule is sufficiently specific."""
    if _DIRECT_LOOKUP.search(question):
        return TaskType.TOOL
    if _CODE_TERMS.search(question):
        return TaskType.CODE
    if (
        _TOOL_TERMS.search(question)
        or _MATH_EXPRESSION.fullmatch(question)
        or _MATH_IN_TEXT.search(question)
    ):
        return TaskType.TOOL
    if _GENERAL_TERMS.search(question):
        return TaskType.GENERAL
    return None


def _parse_decision(text: str, question: str) -> RoutingDecision:
    parsed = extract_json(text)
    if parsed is not None:
        try:
            return RoutingDecision.model_validate(parsed)
        except (ValidationError, TypeError):
            pass
    fallback = _deterministic_task(question) or TaskType.GENERAL
    return RoutingDecision(
        task_type=fallback.value,
        reason="router response was invalid; used deterministic fallback",
    )


def _model_for_task(task_type: TaskType, settings: Settings) -> str:
    configured = {
        TaskType.CODE: settings.llm_code_model,
        TaskType.TOOL: settings.llm_tool_model,
        TaskType.GENERAL: settings.llm_general_model,
    }[task_type]
    return resolve_llm_model(configured or settings.llm_model, settings)


def _invoke_router_llm(
    client: OpenAI, router_model: str, messages: list[ChatCompletionMessageParam]
) -> Any:
    try:
        return client.chat.completions.create(
            model=router_model,
            messages=messages,
            temperature=0,
        )
    except Exception as exc:
        if is_unsupported_or_deprecated(error_text(exc), "temperature"):
            return client.chat.completions.create(
                model=router_model,
                messages=messages,
            )
        raise


def _select_routing_model(
    state: ModelRoutingState, resolved_settings: Settings, resolved_client: OpenAI
) -> ModelRoutingState:
    requested = state.get("requested_model")
    if requested:
        selected = resolve_llm_model(requested, resolved_settings)
        return {
            "task_type": "explicit",
            "selected_model": selected,
            "routing_model": None,
            "routing_source": "explicit",
            "routing_reason": "client supplied an explicit model endpoint",
            "routing_tokens": 0,
            "dynamic": False,
        }

    deterministic = _deterministic_task(state["question"])
    if deterministic is not None:
        return {
            "task_type": deterministic.value,
            "selected_model": _model_for_task(deterministic, resolved_settings),
            "routing_model": None,
            "routing_source": "rule",
            "routing_reason": "matched a deterministic task rule",
            "routing_tokens": 0,
            "dynamic": True,
        }

    router_model = resolve_llm_model(
        resolved_settings.llm_router_model or resolved_settings.llm_model,
        resolved_settings,
    )
    messages: list[ChatCompletionMessageParam] = [
        {
            "role": "system",
            "content": (
                "Classify the user's request for model routing. "
                "Use code for writing, explaining, or debugging software; "
                "tool for arithmetic, the current date, or a direct lookup; "
                "general for conversation, explanation, summarization, or reasoning. "
                'Return only JSON: {"task_type":"code|tool|general","reason":"brief reason"}.'
            ),
        },
        {
            "role": "user",
            # A follow-up ("and for hostels?") can only be classified from the thread it belongs to.
            "content": with_context(state["question"], state),
        },
    ]
    response = _invoke_router_llm(resolved_client, router_model, messages)
    choices = getattr(response, "choices", None) or ()
    text = (choices[0].message.content or "") if choices else ""
    decision = _parse_decision(text, state["question"])
    task_type = TaskType(decision.task_type)
    record_usage(response.usage, model=router_model, stage="model-routing")
    tokens = response.usage.total_tokens if response.usage else 0
    return {
        "task_type": task_type.value,
        "selected_model": _model_for_task(task_type, resolved_settings),
        "routing_model": router_model,
        "routing_source": "llm",
        "routing_reason": decision.reason,
        "routing_tokens": tokens,
        "dynamic": True,
    }


def build_model_routing_graph(
    *,
    settings: Settings | None = None,
    client: OpenAI | None = None,
) -> Any:
    """Compile the one-node routing graph used before the specialist agent."""
    resolved_settings = settings or get_settings()
    resolved_client = client or get_llm_client(resolved_settings)

    def select_model(state: ModelRoutingState) -> ModelRoutingState:
        return _select_routing_model(state, resolved_settings, resolved_client)

    builder = StateGraph(ModelRoutingState)
    builder.add_node("select_model", select_model)
    builder.add_edge(START, "select_model")
    builder.add_edge("select_model", END)
    return builder.compile()


def route_agent_model(
    question: str,
    *,
    requested_model: str | None = None,
    settings: Settings | None = None,
    client: OpenAI | None = None,
    context: str = "",
) -> ModelRoutingState:
    """Run model selection and return the endpoint plus routing metadata.

    ``context`` is the rendered earlier turns of a saved conversation: only the model classifier sees it; the
    deterministic rules keep looking at the question alone.
    """
    graph = build_model_routing_graph(settings=settings, client=client)
    initial: ModelRoutingState = {"question": question, "requested_model": requested_model}
    if context:
        initial["context"] = context
    return graph.invoke(initial)
