"""Canonical tool-using agent with bounded validation-feedback retries.

When structured model output fails validation, the retry prompt includes the
previous response and the validation error. Router and answer stages have
independent retry budgets so one stage cannot consume the other's attempts.

Both stages that emit JSON (router and answer) now self-correct this way,
each with its own 3-attempt budget:

    START -> router --(ValidationError, feedback, attempts left)--> router
              |                                                        ^
              | (valid ToolChoice)                                     | (loop)
              v
         execute_tool -> answer --(ValidationError, feedback, attempts left)--> answer
                            |                                                     ^
                            | (valid StructuredAnswer, or gave up after 3)        | (loop)
                            v
                           END

Nodes return ``Command`` objects that carry both state updates and routing.
This request-scoped graph intentionally has no checkpointer; saved conversation
history is supplied by the API through the bounded context block.
"""
from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from typing import Any, Literal, TypeVar, cast

import mlflow
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph import END as _END
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, interrupt
from mlflow.entities import SpanType
from pydantic import BaseModel, ValidationError

from ai_engineer_lab.agents.policy import BUILTIN_AGENT, RunPolicy
from ai_engineer_lab.clients.llm import (
    get_llm_client,
    get_llm_model,
    llm_sampling_kwargs,
    use_llm_sampling,
)
from ai_engineer_lab.clients.usage import record as record_usage
from ai_engineer_lab.core.agent_events import emit_agent_event
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.reply_style import (
    answer_instruction,
    answer_temperature,
    current_reply_style,
)
from ai_engineer_lab.core.token_allowance import Allowance, token_allowance
from ai_engineer_lab.graphs._helpers import (
    chat_completion,
)
from ai_engineer_lab.graphs._helpers import (
    extract_json as _extract_json,
)
from ai_engineer_lab.graphs._helpers import (
    feedback_block as _feedback_block,
)
from ai_engineer_lab.graphs._helpers import (
    render_prompt as _render_prompt,
)
from ai_engineer_lab.graphs._helpers import (
    summarize_validation_error as _summarize_validation_error,
)
from ai_engineer_lab.graphs._hitl import (
    apply_tool_approval_response,
    assess_tool_for_approval,
    build_tool_approval_payload,
)
from ai_engineer_lab.graphs.guards import TokenBudgetExceeded, guard_token_budget, safe_run_tool
from ai_engineer_lab.graphs.state import AgentState
from ai_engineer_lab.graphs.time_travel import idempotency_key, run_once
from ai_engineer_lab.graphs.tools import TOOLS, run_tool, tool_catalog, tool_timeout
from ai_engineer_lab.prompts import registry
from ai_engineer_lab.tracking.mlflow_setup import keep_text, setup_experiment
from ai_engineer_lab.tracking.node_spans import traced_node

MAX_RETRIES = 3
EXPERIMENT_NAME = "agent"

# Per-run ceiling, distinct from the API's per-user daily budget. Two
# self-correcting stages x up to 3 attempts
# each means this agent can make more LLM calls per run than any other graph
# here, so it's the clearest candidate for an explicit spend ceiling.
MAX_TOKEN_BUDGET = 4000
BUDGET_STOP_ANSWER = "Token budget exceeded before a validated answer could be produced."
UNVERIFIED_ANSWER = "Your permission to run this could not be verified, so the run was stopped."

# What the asker may do, asked again before the tool is chosen and before it is called (agents/policy.py). The graph is a
# module of plain node functions, so the run's policy travels as context, like the model and the reply style; a run started
# without one (the command line, an evaluation) enforces no tool permission, as before.
_run_policy: ContextVar[RunPolicy | None] = ContextVar("agent_run_policy", default=None)


@contextmanager
def use_run_policy(policy: RunPolicy | None) -> Iterator[None]:
    token = _run_policy.set(policy)
    try:
        yield
    finally:
        _run_policy.reset(token)


def _token_budget() -> int:
    """One number for the run: the same ceiling the supervisor's agents have (``AGENT_RUN_TOKEN_BUDGET``). It stops a run
    that has spent it (``guard_token_budget``) and, before each model call, one whose next call would not fit (the allowance)."""
    return getattr(get_settings(), "agent_run_token_budget", MAX_TOKEN_BUDGET)


def _allowance(state: AgentState) -> AbstractContextManager[Allowance]:
    settings = get_settings()
    return token_allowance(
        _token_budget() - state.get("total_tokens", 0),
        default_output_tokens=getattr(settings, "agent_output_estimate_tokens", 1024),
    )


def _offered_tools(policy: RunPolicy | None) -> list[str] | None:
    """The tools the asker may use now, in the registry's order; None when the run has no policy (every tool is offered).

    A permission that cannot be verified is not held: the tool is not offered."""
    if policy is None:
        return None
    return [name for name in TOOLS if policy.authorize_tool(BUILTIN_AGENT, name).allowed]


# ── structured response schemas ─────────────────────────────────────────────

class ToolChoice(BaseModel):
    """What the router must emit. The Literal must mirror the TOOLS registry."""

    tool: Literal["calculator", "date", "lookup", "web_search", "none"]
    input: str = ""


class StructuredAnswer(BaseModel):
    """What the answer step must emit."""

    answer: str
    confidence: Literal["low", "medium", "high"]


# ── LLM helper ────────────────────────────

def _chat(messages: list[dict]) -> tuple[str, int]:
    model = get_llm_model(get_settings())
    return chat_completion(
        messages,
        client=get_llm_client(),
        model=model,
        sampling_kwargs=llm_sampling_kwargs(),
        on_usage=lambda usage, m: record_usage(usage, model=m),
    )


def _plain_answer(state: AgentState) -> tuple[str, int]:
    """One last attempt without the JSON format, for a model that answers it with nothing at all
    (seen with a small code model asked to put code inside a JSON string)."""
    prompt, _ = _render_prompt(state, "agent_answer_plain", tool_result=state.get("tool_result"))
    text, tokens = _chat([{"role": "user", "content": prompt}])
    return text.strip(), tokens


END = cast(Literal["__end__"], _END)


# ── nodes ─────────────────────────────────────────────────────────────────────

_ModelT = TypeVar("_ModelT", bound=BaseModel)


def _parse_json_model(text: str, schema: type[_ModelT]) -> tuple[_ModelT | None, str | None]:
    raw = _extract_json(text)
    if raw is None:
        return None, "no valid JSON found"
    try:
        return schema.model_validate(raw), None
    except ValidationError as exc:
        return None, _summarize_validation_error(exc)


@traced_node("router")
def router_node(state: AgentState) -> Command[Literal["router", "execute_tool", "answer"]]:
    """Validate a tool choice, self-correcting via feedback for up to MAX_RETRIES attempts.

    Uses `retry_count` / `last_error` / `last_raw` — router-only fields, never
    touched by the answer stage (which has its own answer_retry_count /
    answer_last_error / answer_last_raw below, so the two self-correction
    loops can't interfere with each other).
    """
    trace = list(state.get("trace", []))
    if state.get("answer_directly"):
        trace.append("[router] skipped: the question needs no tool, answering directly")
        return Command(update={"selected_tool": "none", "trace": trace}, goto="answer")
    # Only the tools the asker may use are offered, so a permission they never held does not end the run when the model
    # picks the tool; one lost after this point is caught where the tool is called.
    offered = _offered_tools(_run_policy.get())
    if offered is not None and not offered:
        trace.append("[policy] no tool is offered (the asker may use none of them); answering directly")
        return Command(update={"selected_tool": "none", "trace": trace}, goto="answer")
    if offered is not None and (withheld := [t for t in TOOLS if t not in offered]):
        trace.append(f"[policy] not offered {', '.join(withheld)} (the asker may not use them)")
    try:
        guard_token_budget(state, _token_budget())
    except TokenBudgetExceeded as exc:
        trace.append(f"[router] {exc}")
        return Command(update={"trace": trace}, goto="answer")

    last_error = state.get("last_error")
    last_raw = state.get("last_raw")
    if not last_error:  # the first attempt, not a retry
        emit_agent_event("stage", stage="choosing_tool")

    prompt, versions = _render_prompt(
        state,
        "agent_router",
        tool_catalog=tool_catalog(offered),
        feedback=_feedback_block(last_raw, last_error),
    )
    try:
        with _allowance(state):
            text, tokens = _chat([{"role": "user", "content": prompt}])
    except TokenBudgetExceeded as exc:  # the next call would not fit: answer with what there is
        trace.append(f"[router] {exc}")
        return Command(update={"trace": trace}, goto="answer")

    total_tokens = state.get("total_tokens", 0) + tokens
    attempt = state.get("retry_count", 0) + 1

    choice, reason = _parse_json_model(text, ToolChoice)

    if choice is None:
        trace.append(f"[router] attempt {attempt} failed: {reason}")
        if attempt < MAX_RETRIES:
            update = {
                "retry_count": attempt,
                "last_error": reason,
                "last_raw": text,
                "trace": trace,
                "total_tokens": total_tokens,
                "prompt_versions": versions,
            }
            return Command(update=update, goto="router")

        trace.append(f"[router] giving up after {attempt} attempts")
        update = {
            "retry_count": attempt,
            "trace": trace,
            "total_tokens": total_tokens,
            "prompt_versions": versions,
        }
        return Command(update=update, goto="answer")

    trace.append(f"[router] validated ToolChoice on attempt {attempt}: {choice.model_dump()}")
    update = {
        "selected_tool": choice.tool,
        "tool_input": choice.input,
        "retry_count": attempt,
        "trace": trace,
        "total_tokens": total_tokens,
        "prompt_versions": versions,
    }
    next_node: Literal["execute_tool", "answer"] = "execute_tool" if choice.tool in TOOLS else "answer"
    return Command(update=update, goto=next_node)


@traced_node("execute_tool", SpanType.TOOL)
def execute_tool_node(
    state: AgentState,
    config: RunnableConfig | None = None,
    *,
    store: BaseStore | None = None,
) -> Command[Literal["answer", "__end__"]]:
    name = state["selected_tool"]
    tool_input = state.get("tool_input", "")
    # The permission is asked again here, after the model spent its time choosing (and after any human approval pause):
    # this is where the run reaches outside itself.
    policy = _run_policy.get()
    if policy is not None:
        decision = policy.authorize_tool(BUILTIN_AGENT, name)
        if not decision.allowed:
            trace = list(state.get("trace", []))
            if not decision.verified:
                trace.append(f"[policy] tool {name}: permission could not be verified ({decision.reason or 'no reason given'}); stopping")
                answer = UNVERIFIED_ANSWER
            else:
                trace.append(f"[policy] the asker may not use {name}: {decision.reason or 'not permitted'}; stopping")
                answer = f"The tool '{name}' is not permitted for this request, so the run was stopped."
            return Command(
                update={
                    "final_answer": answer,
                    "status": "failed",
                    "policy_denied": True,
                    "trace": trace,
                    "total_tokens": state.get("total_tokens", 0),
                },
                goto=END,
            )
    emit_agent_event("tool_call", tool=name, input=tool_input)
    thread_id = (config or {}).get("configurable", {}).get("thread_id") if config else None
    replayed = False
    if store is not None and thread_id:
        key = idempotency_key(thread_id, BUILTIN_AGENT, name, tool_input)
        result, replayed = run_once(
            store,
            str(thread_id),
            key,
            lambda: safe_run_tool(lambda value: run_tool(name, value), tool_input, timeout_s=tool_timeout(name)),
            should_cache=lambda output: not output.startswith("tool error:"),
        )
    else:
        result = safe_run_tool(lambda value: run_tool(name, value), tool_input, timeout_s=tool_timeout(name))
    emit_agent_event("tool_result", tool=name, output=result)

    trace = list(state.get("trace", []))
    suffix = " (replayed)" if replayed else ""
    trace.append(f"[execute_tool] {name}({tool_input!r}) -> {result!r}{suffix}")
    return Command(
        update={
            "tool_result": result,
            "executed_action": f"{name}: {tool_input}",
            "replayed": replayed,
            "trace": trace,
        },
        goto="answer",
    )


def _budget_stop(state: AgentState, trace: list[str], exc: TokenBudgetExceeded) -> Command:
    trace.append(f"[answer] {exc}")
    update = {
        "final_answer": BUDGET_STOP_ANSWER,
        "status": "completed",
        "trace": trace,
        "total_tokens": state.get("total_tokens", 0),
    }
    return Command(update=update, goto=END)


@traced_node("answer")
def answer_node(state: AgentState) -> Command[Literal["answer", "__end__"]]:
    """Validate a structured answer, self-correcting via feedback for up to MAX_RETRIES.

    The answer stage gets the same validation-feedback loop as the router
    before finally falling back, using its own retry counter and error state.
    """
    trace = list(state.get("trace", []))
    try:
        guard_token_budget(state, _token_budget())
    except TokenBudgetExceeded as exc:
        return _budget_stop(state, trace, exc)

    tool_result = state.get("tool_result")
    last_error = state.get("answer_last_error")
    last_raw = state.get("answer_last_raw")
    feedback = _feedback_block(last_raw, last_error)
    if not last_error:  # the first attempt, not a retry
        emit_agent_event("stage", stage="answering")

    if tool_result is None:
        prompt, versions = _render_prompt(state, "agent_answer", feedback=feedback)
    else:
        prompt, versions = _render_prompt(state, "agent_answer_tool", feedback=feedback, tool_result=tool_result)
    # The person's reply style, if they chose one, reaches this step only: the router and the tool step keep their own settings.
    style = current_reply_style()
    if wording := answer_instruction(style):
        prompt = f"{prompt}\n\nHow to write the answer text: {wording}"
    try:
        with use_llm_sampling(temperature=answer_temperature(style)), _allowance(state):
            text, tokens = _chat([{"role": "user", "content": prompt}])
    except TokenBudgetExceeded as exc:  # the call would not fit: there is nothing left to answer with
        return _budget_stop(state, trace, exc)

    total_tokens = state.get("total_tokens", 0) + tokens
    attempt = state.get("answer_retry_count", 0) + 1

    structured, reason = _parse_json_model(text, StructuredAnswer)

    if structured is None:
        trace.append(f"[answer] attempt {attempt} failed: {reason}")
        if attempt < MAX_RETRIES:
            update = {
                "answer_retry_count": attempt,
                "answer_last_error": reason,
                "answer_last_raw": text,
                "trace": trace,
                "total_tokens": total_tokens,
                "prompt_versions": versions,
            }
            return Command(update=update, goto="answer")

        trace.append(f"[answer] giving up after {attempt} attempts, falling back to raw text: {text.strip()!r}")
        final_answer = text.strip()
        if not final_answer:
            try:
                with _allowance({**state, "total_tokens": total_tokens}):
                    final_answer, extra = _plain_answer(state)
            except TokenBudgetExceeded as exc:
                return _budget_stop({**state, "total_tokens": total_tokens}, trace, exc)
            total_tokens += extra
            trace.append(f"[answer] the model returned nothing; asked again without the JSON format: {final_answer!r}")
        update = {
            "final_answer": final_answer,
            "status": "completed",
            "answer_retry_count": attempt,
            "trace": trace,
            "total_tokens": total_tokens,
            "prompt_versions": versions,
        }
        return Command(update=update, goto=END)

    trace.append(f"[answer] validated StructuredAnswer on attempt {attempt}: {structured.model_dump()}")
    update = {
        "final_answer": structured.answer,
        "status": "completed",
        "answer_retry_count": attempt,
        "trace": trace,
        "total_tokens": total_tokens,
        "prompt_versions": versions,
    }
    return Command(update=update, goto=END)


# ── graph assembly ─────────────────────────────────────────────────────────────

def _pin_answer_prompts(tenant_id: str | None) -> dict[str, dict[str, str]]:
    pinned_prompts: dict[str, dict[str, str]] = {}
    for prompt_name in ("agent_answer", "agent_answer_tool", "agent_answer_plain"):
        try:
            tpl = registry.get(prompt_name, tenant_id=tenant_id)
            pinned_prompts[prompt_name] = {"version": tpl.version, "template": tpl.template}
        except KeyError:
            pass
    return pinned_prompts


def _assess_tool_node(state: AgentState) -> dict[str, Any]:
    name = state["selected_tool"]
    tool_input = state.get("tool_input", "")
    trace = list(state.get("trace", []))
    policy = _run_policy.get()
    if policy is not None:
        decision = policy.authorize_tool(BUILTIN_AGENT, name)
        if not decision.allowed:
            if not decision.verified:
                trace.append(
                    f"[policy] tool {name}: permission could not be verified ({decision.reason or 'no reason given'}); stopping"
                )
                answer = UNVERIFIED_ANSWER
            else:
                trace.append(
                    f"[policy] the asker may not use {name}: {decision.reason or 'not permitted'}; stopping"
                )
                answer = f"The tool '{name}' is not permitted for this request, so the run was stopped."
            return {"final_answer": answer, "status": "denied", "policy_denied": True, "trace": trace}

    risk, needs_approval, update = assess_tool_for_approval(name, tool_input)
    if needs_approval:
        trace.append(f"[approval] awaiting approval for {name} ({risk.level} risk: {risk.explanation})")
        # Freeze answer prompts before pausing so a prompt edit during approval cannot drift the resumed answer.
        pinned_prompts = _pin_answer_prompts(state.get("tenant_id"))
        if pinned_prompts:
            update["pinned_prompts"] = pinned_prompts
    else:
        trace.append(f"[approval] auto-approved {name} ({risk.level} risk: {risk.explanation})")
    update["trace"] = trace
    return update


def _route_after_assess(state: AgentState) -> Literal["request_approval", "execute_tool", "__end__"]:
    status = state.get("status")
    if status == "denied":
        return "__end__"
    return "execute_tool" if status == "approved" else "request_approval"


def _request_approval_node(state: AgentState) -> dict[str, Any]:
    """Collect the human's decision only; routing stays on a separate static edge
    so ``update_state(as_node="request_approval")`` what-if rewind works."""
    name = state["selected_tool"]
    tool_input = state.get("tool_input", "")
    payload, allow_empty_edit = build_tool_approval_payload(
        workflow_kind="agent",
        agent_name=BUILTIN_AGENT,
        tool_name=name,
        tool_input=tool_input,
        question=f"Approve running tool '{name}'?",
        proposed_action=state.get("proposed_action"),
        risk_level=state.get("risk_level", "medium"),
        risk_explanation=state.get("risk_explanation", ""),
    )
    response = interrupt(payload)
    _, update, edited_input = apply_tool_approval_response(
        response, tool_name=name, allow_empty_edit=allow_empty_edit
    )
    if edited_input is not None:
        update["tool_input"] = edited_input
    return update


def _route_after_approval(state: AgentState) -> Literal["execute_tool", "reject_tool"]:
    return "execute_tool" if state.get("status") == "approved" else "reject_tool"


def _reject_tool_node(state: AgentState) -> dict[str, Any]:
    reason = state.get("approval", {}).get("reason") or "No reason provided"
    name = state.get("selected_tool", "tool")
    trace = list(state.get("trace", []))
    trace.append(f"[approval] tool '{name}' rejected: {reason}")
    return {
        "final_answer": f"Action rejected: {reason}",
        "status": "rejected",
        "trace": trace,
    }


def _router_with_hitl(state: AgentState) -> Command[Literal["router", "assess_tool", "answer"]]:
    cmd = router_node(state)
    if cmd.goto == "execute_tool":
        return Command(update=cmd.update, goto="assess_tool")
    return cmd  # type: ignore[return-value]


def build_graph(checkpointer: Any = None, store: BaseStore | None = None) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
    """Build the command-routed graph; router and answer can each retry themselves.

    When ``checkpointer`` is provided, tool calls are gated through risk-based
    human-in-the-loop approval (``assess_tool`` -> ``request_approval`` ->
    ``execute_tool`` / ``reject_tool``) with idempotent execution via ``store``
    (defaulting to an in-process ``InMemoryStore``).
    """
    builder: StateGraph[AgentState, None, AgentState, AgentState] = StateGraph(AgentState)

    if checkpointer is None:
        builder.add_node("router", router_node)
        builder.add_node("execute_tool", execute_tool_node)
        builder.add_node("answer", answer_node)
        builder.add_edge(START, "router")
        return builder.compile()

    idempotency_store = store or InMemoryStore()

    def execute_with_store(state: AgentState, config: RunnableConfig) -> Command[Literal["answer", "__end__"]]:
        return execute_tool_node(state, config=config, store=idempotency_store)

    builder.add_node("router", _router_with_hitl)
    builder.add_node("assess_tool", _assess_tool_node)
    builder.add_node("request_approval", _request_approval_node)
    builder.add_node("execute_tool", execute_with_store)
    builder.add_node("reject_tool", _reject_tool_node)
    builder.add_node("answer", answer_node)

    builder.add_edge(START, "router")
    builder.add_conditional_edges(
        "assess_tool",
        _route_after_assess,
        {"request_approval": "request_approval", "execute_tool": "execute_tool", END: END},
    )
    builder.add_conditional_edges(
        "request_approval",
        _route_after_approval,
        {"execute_tool": "execute_tool", "reject_tool": "reject_tool"},
    )
    builder.add_edge("reject_tool", END)

    return builder.compile(checkpointer=checkpointer)


# ── run + MLflow logging ─────────────────────────────────────────────────────

def _initial_agent_state(
    question: str,
    *,
    answer_directly: bool,
    context: str,
    tenant_id: str | None,
    checkpointer: Any,
) -> AgentState:
    initial: AgentState = {"user_input": question, "retry_count": 0, "trace": [], "total_tokens": 0}
    if answer_directly:
        initial["answer_directly"] = True
    if context:
        initial["context"] = context
    if tenant_id:
        initial["tenant_id"] = tenant_id
    if checkpointer is not None:
        settings = get_settings()
        initial["model"] = get_llm_model(settings)
        active_style = current_reply_style()
        if active_style is not None:
            initial["reply_style"] = asdict(active_style)
    return initial


def run_agent(
    question: str,
    experiment_name: str = EXPERIMENT_NAME,
    experiment_id: str | None = None,
    redact: Callable[[str], str] = keep_text,
    answer_directly: bool = False,
    context: str = "",
    tenant_id: str | None = None,
    policy: RunPolicy | None = None,
    checkpointer: Any = None,
    store: BaseStore | None = None,
    thread_id: str | None = None,
) -> AgentState:
    graph = (
        build_graph(checkpointer=checkpointer, store=store)
        if checkpointer is not None or store is not None
        else build_graph()
    )
    initial = _initial_agent_state(
        question,
        answer_directly=answer_directly,
        context=context,
        tenant_id=tenant_id,
        checkpointer=checkpointer,
    )

    config: RunnableConfig | None = (
        {"configurable": {"thread_id": thread_id}} if checkpointer is not None and thread_id else None
    )
    start = time.time()
    with use_run_policy(policy):
        try:
            final_state = cast(
                AgentState,
                graph.invoke(initial, config=config) if config is not None else graph.invoke(initial),
            )
        except GraphRecursionError:
            final_state = {
                **initial,
                "final_answer": "The agent did not reach an answer within the step limit.",
                "status": "failed",
                "trace": [*initial["trace"], "[agent] stopped: step limit reached"],
            }
    latency = time.time() - start

    trace = final_state.get("trace", [])
    interrupted = "__interrupt__" in final_state
    answer_schema_validated = (not interrupted) and bool(trace) and "validated StructuredAnswer" in trace[-1]

    if experiment_id is None:
        # CLI use: select the experiment by name for the whole process. A server serving several
        # organizations passes the id of the organization's experiment instead, because
        # set_experiment() is global and would be shared between concurrent requests.
        setup_experiment(experiment_name)
    settings = get_settings()
    with mlflow.start_run(experiment_id=experiment_id, run_name="self-correcting-agent"):
        mlflow.log_params(
            {
                "model": get_llm_model(settings),
                "question": redact(question),
                "selected_tool": final_state.get("selected_tool", "none"),
                "tool_input": redact(final_state.get("tool_input", "")),
                **({"status": "awaiting_approval"} if interrupted else {}),
                **{f"prompt.{name}": label for name, label in final_state.get("prompt_versions", {}).items()},
            }
        )
        mlflow.log_metrics(
            {
                "latency_s": round(latency, 3),
                "total_tokens": float(final_state.get("total_tokens", 0)),
                "router_attempts": float(final_state.get("retry_count", 0)),
                "answer_attempts": float(final_state.get("answer_retry_count", 0)),
                "answer_schema_validated": float(answer_schema_validated),
            }
        )
        mlflow.log_text(redact("\n".join(trace)), "trace.txt")
        mlflow.log_text(
            redact("[awaiting approval]" if interrupted else final_state.get("final_answer", "")),
            "answer.txt",
        )

    return final_state


# ── CLI ────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Run the canonical LangGraph agent")
    parser.add_argument("question", help="The question to ask the agent")
    parser.add_argument("--experiment", default=EXPERIMENT_NAME, help="MLflow experiment name")
    args = parser.parse_args()

    print(f"[info] question: {args.question}")
    final_state = run_agent(args.question, experiment_name=args.experiment)

    print("\n── trace ──────────────────────────────────────────────")
    for step in final_state.get("trace", []):
        print(step)
    print("───────────────────────────────────────────────────────")
    print(f"\nAnswer: {final_state.get('final_answer', '(none)')}")
    print(f"\n[ok] logged to MLflow experiment '{args.experiment}' — run `mlflow ui` to view")


if __name__ == "__main__":

    main()
