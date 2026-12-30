"""Supervisor graph: choose an agent from the organization's catalog, run it, and follow its hand-offs.

    START -> manifest -> supervisor -> plan --(a tool)-----> act ------> plan
                |            |           |  --(a hand-off)--> handoff --> plan (the next agent)
                |            |           |  --(a retry)------> plan
                |            |           '  --(an answer)---> END
                '------------'--> END   (nothing can run, or a permission cannot be verified)

Each node does one kind of thing. ``manifest`` resolves; ``supervisor`` picks the first agent; ``plan`` is one model step of
the current agent and ends in a decision (``action``) that does nothing by itself; ``act`` runs a tool; ``handoff`` passes the
run to another agent. A node that reaches outside itself owns the rules for it: ``act`` checks that the tool is one the
pinned agent has and asks the policy again, ``handoff`` checks the chain's rules (target in the manifest, not already in the
chain, within the cap). Any other node may stop the run (``finish``) with a plain message.

The ``manifest`` node resolves everything the run is made of once (agents/manifest.py): the agents it may use, their
versions and instructions, the stage prompts, each agent's model, the limits. Every later node reads that manifest and
never the registry, so a promotion or an edit made while the run is going cannot change it. What the asker may do is the
opposite kind of fact and is asked again at the boundaries (an agent's step, a tool call) of a ``RunPolicy``
(agents/policy.py): losing a permission mid-run stops the run, whatever version it is on.

The agents come from the MLflow registry (agents/catalog.py); each brings its own instructions, tools, model and
hand-off rules (agents/spec.py). Nothing here names an agent: the supervisor can only pick, and an agent can only
hand off to, names the catalog lists. A hand-off must also be one the agent's spec allows, must not revisit an
agent already in the chain, and the chain is capped at ``MAX_HANDOFFS`` hand-offs.

Hand-off modes: ``none`` answers and finishes; ``model`` lets the agent hand off when it judges another agent fits
better; ``fixed`` passes the agent's answer on to the one agent its spec names.

How a step is asked of the model, and its reply read, is a ``StepProtocol`` (graphs/step_protocol.py): JSON text today,
and a native tool-calling protocol can replace it without touching this module. A reply with no usable action is sent
back with the reason, up to ``MAX_ATTEMPTS`` times per step. This graph is request-scoped, with no checkpointer.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict, cast

import mlflow
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, interrupt
from pydantic import BaseModel, TypeAdapter, ValidationError

from ai_engineer_lab.agents.catalog import AgentCatalog, AgentDefinition, get_catalog
from ai_engineer_lab.agents.manifest import (
    ExecutionManifest,
    Limits,
    build_manifest,
    keep_first,
    link_manifest,
    manifest_from_state,
    summary_line,
)
from ai_engineer_lab.agents.policy import AllowListPolicy, Decision, RunPolicy
from ai_engineer_lab.agents.spec import InvalidAgentSpec
from ai_engineer_lab.agents.versioning import link_trace
from ai_engineer_lab.clients.llm import use_llm_model, use_llm_sampling
from ai_engineer_lab.core.agent_events import emit_agent_event
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.core.reply_style import (
    answer_instruction,
    answer_temperature,
    current_reply_style,
)
from ai_engineer_lab.core.token_allowance import Allowance, token_allowance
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
from ai_engineer_lab.graphs.agent import _chat
from ai_engineer_lab.graphs.guards import TokenBudgetExceeded, guard_token_budget, safe_run_tool
from ai_engineer_lab.graphs.step_protocol import (
    AnswerAction,
    Chat,
    HandoffAction,
    StepProtocol,
    StepRequest,
    ToolAction,
    agent_lines,
    get_protocol,
    one_line,
)
from ai_engineer_lab.graphs.time_travel import idempotency_key, run_once
from ai_engineer_lab.graphs.tools import run_tool, tool_timeout
from ai_engineer_lab.prompts import registry
from ai_engineer_lab.tracking.mlflow_setup import keep_text, setup_experiment
from ai_engineer_lab.tracking.node_spans import traced_node

MAX_HANDOFFS = 3
MAX_ATTEMPTS = 3
MAX_TOKEN_BUDGET = 6000
NOTE_CHARS = 1500
DEFAULT_AGENT = "general-assistant"
CHOICE_PROMPT = "agent_supervisor_select"
UNVERIFIED_ANSWER = "Your permission to run this could not be verified, so the run was stopped."
EXPERIMENT_NAME = "supervisor-agent"
# Far above any honest run (the token budget stops those first); only a model stuck in a loop with no usage reported
# reaches it.
RECURSION_LIMIT = 150

class SupervisorState(TypedDict, total=False):
    """Every key a node returns must be declared here (see graphs/state.py)."""

    user_input: str
    context: str
    tenant_id: str
    requested_agent: str
    pinned_version: int
    # The agents the asker may run (absent: all of them). Routing and hand-offs only ever reach these, so delegating can
    # never take a question to an agent the asker could not have asked directly.
    allowed_agents: list[str]
    current_agent: str
    chain: list[str]
    agent_versions: dict[str, int]
    handoff_note: str
    observations: list[str]
    step: int
    attempt: int
    last_error: str
    last_raw: str
    final_answer: str
    trace: list[str]
    total_tokens: int
    prompt_versions: dict[str, str]
    # What the run is made of, resolved once by the ``manifest`` node (agents/manifest.py). The reducer keeps the first
    # value: no later node can replace it.
    manifest: Annotated[dict, keep_first]
    # What ``plan`` decided and the next node carries out: {"kind": "tool", "tool", "input"} or {"kind": "handoff", "agent",
    # "note"}. Empty once it has been carried out.
    action: dict
    # Human-in-the-loop approval state (populated when the graph runs with a checkpointer).
    approval: dict[str, str]
    proposed_action: str
    executed_action: str
    risk_level: str
    risk_explanation: str
    status: str
    replayed: bool
    policy_denied: bool


class AgentChoice(BaseModel):
    agent: str


_CHOICE = TypeAdapter(AgentChoice)


def _parse(adapter: TypeAdapter[AgentChoice], text: str) -> tuple[AgentChoice | None, str | None]:
    """The validated reply, or None and the reason it was refused."""
    raw = _extract_json(text)
    if raw is None:
        return None, "no valid JSON found"
    try:
        return adapter.validate_python(raw), None
    except ValidationError as exc:
        return None, _summarize_validation_error(exc)


def _fallback_answer(text: str, observations: list[str]) -> str:
    """What to answer when the model never produced a valid reply: its answer if the reply held one, else the last
    tool result it obtained, else its raw text. Never an action it meant as a step (``{"action": "calculator"}``)."""
    raw = _extract_json(text)
    if raw is not None and isinstance(raw.get("answer"), str) and raw["answer"].strip():
        return raw["answer"].strip()
    if observations:
        return f"Result: {observations[-1]}"
    return text.strip() or "I could not produce an answer."


def _descriptions(agents: dict[str, AgentDefinition], names: list[str] | None = None) -> dict[str, str]:
    return {name: one_line(agents[name].spec.description) for name in (names if names is not None else sorted(agents))}


def _manifest(state: SupervisorState) -> ExecutionManifest:
    return manifest_from_state(state)


def _usable(manifest: ExecutionManifest, policy: RunPolicy) -> tuple[dict[str, AgentDefinition], Decision | None]:
    """The agents of the manifest that the asker may run now, and the first decision that could not be made, if any.

    An agent that is not in the manifest is not in the run, whatever the policy says; one that is in it is used only
    while the policy still allows it."""
    found: dict[str, AgentDefinition] = {}
    for name, pin in sorted(manifest.agents.items()):
        decision = policy.authorize_agent(name)
        if not decision.verified:
            return {}, decision
        if decision.allowed:
            found[name] = pin.definition()
    return found, None


def _observation_prefix(tool_name: str, tool_input: str) -> str:
    return f"{tool_name}({tool_input!r}) -> "


def _format_observation(tool_name: str, tool_input: str, result: str) -> str:
    return f"{_observation_prefix(tool_name, tool_input)}{result}"


def _allowance(state: SupervisorState, limits: Limits) -> AbstractContextManager[Allowance]:
    """What the run has left of its token budget, for the model call a node is about to make (core/token_allowance.py)."""
    return token_allowance(
        limits.token_budget - state.get("total_tokens", 0), default_output_tokens=limits.output_estimate
    )


@dataclass(frozen=True)
class _SupervisorDeps:
    agent_catalog: AgentCatalog
    ask: Chat
    step_protocol: StepProtocol
    policy: RunPolicy | None
    idempotency_store: BaseStore | None

    def policy_for(self, state: SupervisorState) -> RunPolicy:
        return self.policy or AllowListPolicy(state.get("allowed_agents"))


def _finish(state: SupervisorState, trace: list[str], answer: str, **extra: Any) -> Command:
    status = extra.pop("status", "completed")
    update = {
        "final_answer": answer,
        "status": status,
        "trace": trace,
        "total_tokens": state.get("total_tokens", 0),
        **extra,
    }
    return Command(update=update, goto=END)


def _stop_unverified(
    state: SupervisorState, trace: list[str], decision: Decision, where: str
) -> Command:
    trace.append(
        f"[policy] {where}: permission could not be verified ({decision.reason or 'no reason given'}); stopping"
    )
    return _finish(state, trace, UNVERIFIED_ANSWER)


def _enter(
    trace: list[str], agents: dict[str, AgentDefinition], name: str, **extra: Any
) -> Command:
    link_trace(agents[name])
    update = {
        "current_agent": name,
        "chain": [name],
        "agent_versions": {name: agents[name].version},
        "step": 0,
        "attempt": 0,
        "observations": [],
        "handoff_note": "",
        "last_error": "",
        "last_raw": "",
        "trace": trace,
        **extra,
    }
    return Command(update=update, goto="plan")


def _tool_denial(
    name: str,
    tool_name: str,
    manifest: ExecutionManifest,
    run_policy: RunPolicy,
) -> tuple[str, str] | None:
    """Return ``(trace_line, final_answer)`` when ``name`` cannot invoke ``tool_name``, else None."""
    pin = manifest.agents.get(name)
    if pin is None or tool_name not in pin.spec.tools:
        return (
            f"[agent] {name}: {tool_name!r} is not one of its tools; stopping",
            f"The tool '{tool_name}' is not available to this agent, so the run was stopped.",
        )
    allowed_tool = run_policy.authorize_tool(name, tool_name)
    if not allowed_tool.verified:
        return (
            f"[policy] tool {tool_name}: permission could not be verified ({allowed_tool.reason or 'no reason given'}); stopping",
            UNVERIFIED_ANSWER,
        )
    if not allowed_tool.allowed:
        return (
            f"[policy] {name} may not use {tool_name}: {allowed_tool.reason or 'not permitted'}; stopping",
            f"The tool '{tool_name}' is not permitted for this request, so the run was stopped.",
        )
    return None


def _collect_manifest_agents(
    state: SupervisorState, trace: list[str], deps: _SupervisorDeps
) -> tuple[dict[str, AgentDefinition] | None, Command | None]:
    tenant_id = state.get("tenant_id")
    run_policy = deps.policy_for(state)
    agents: dict[str, AgentDefinition] = {}
    for definition in deps.agent_catalog.list(tenant_id):
        decision = run_policy.authorize_agent(definition.name)
        if not decision.verified:
            return None, _stop_unverified(state, trace, decision, "start")
        if decision.allowed:
            agents[definition.name] = definition
    if not agents:
        trace.append("[supervisor] the catalog has no agents")
        return None, _finish(state, trace, "No agents are available to answer this question.")
    return agents, None


def _pin_requested_agent(
    state: SupervisorState,
    trace: list[str],
    agents: dict[str, AgentDefinition],
    deps: _SupervisorDeps,
) -> Command | None:
    requested = state.get("requested_agent")
    if not requested:
        return None
    if requested not in agents:
        trace.append(f"[supervisor] requested agent {requested!r} is not in the catalog")
        return _finish(state, trace, f"Agent '{requested}' is not available.")
    pinned = state.get("pinned_version")
    if not pinned:
        return None
    # A version other than production, asked for by name (to try a staged one before promoting it). Only
    # the requested agent is pinned; agents it hands off to run their production versions.
    try:
        agents[requested] = deps.agent_catalog.get_version(requested, pinned, state.get("tenant_id"))
    except (KeyError, InvalidAgentSpec) as exc:
        trace.append(f"[supervisor] {requested!r} version {pinned}: {exc}")
        return _finish(state, trace, f"Agent '{requested}' version {pinned} is not available.")
    return None


def _manifest_node_impl(
    state: SupervisorState, deps: _SupervisorDeps
) -> Command[Literal["supervisor", "__end__"]]:
    """Resolve everything the run is made of, once. Nothing after this node reads the registry or the catalog."""
    trace = list(state.get("trace", []))
    tenant_id = state.get("tenant_id")
    settings = get_settings()

    agents, stopped = _collect_manifest_agents(state, trace, deps)
    if stopped is not None:
        return stopped
    assert agents is not None
    pin_error = _pin_requested_agent(state, trace, agents, deps)
    if pin_error is not None:
        return pin_error

    # The registry prompts this run will use. The supervisor's own choice prompt only when a choice will be made.
    names = list(getattr(deps.step_protocol, "prompts", ()))
    if not state.get("requested_agent") and len(agents) > 1:
        names.append(CHOICE_PROMPT)
    try:
        prompts = [registry.get(name, tenant_id=tenant_id) for name in names]
    except KeyError as exc:
        trace.append(f"[manifest] a stage prompt the run needs is not available: {exc}")
        return _finish(state, trace, "The agents could not start: a prompt they need is not available.")

    manifest, notes = build_manifest(
        tenant_id=tenant_id,
        agents=agents.values(),
        prompts=prompts,
        protocol=settings.agent_step_protocol,
        limits=Limits(
            max_handoffs=MAX_HANDOFFS,
            max_attempts=MAX_ATTEMPTS,
            token_budget=getattr(settings, "agent_run_token_budget", MAX_TOKEN_BUDGET),
            output_estimate=getattr(settings, "agent_output_estimate_tokens", 1024),
        ),
        settings=settings,
    )
    trace.extend(notes)
    trace.append(summary_line(manifest))
    link_manifest(manifest)
    return Command(update={"manifest": manifest.model_dump(mode="json"), "trace": trace}, goto="supervisor")


def _select_agent_with_llm(
    state: SupervisorState,
    trace: list[str],
    agents: dict[str, AgentDefinition],
    limits: Limits,
    fallback: str,
    deps: _SupervisorDeps,
) -> Command[Literal["supervisor", "plan", "__end__"]]:
    try:
        guard_token_budget(state, limits.token_budget)
    except TokenBudgetExceeded as exc:
        trace.append(f"[supervisor] {exc}; using {fallback!r}")
        return _enter(trace, agents, fallback)

    prompt, versions = _render_prompt(
        state,
        CHOICE_PROMPT,
        agents=agent_lines(_descriptions(agents)),
        feedback=_feedback_block(state.get("last_raw"), state.get("last_error")),
    )
    try:
        with _allowance(state, limits):
            text, tokens = deps.ask([{"role": "user", "content": prompt}])
    except TokenBudgetExceeded as exc:  # raised by the model client before the call was sent: nothing was spent
        trace.append(f"[supervisor] {exc}; using {fallback!r}")
        return _enter(trace, agents, fallback)

    total_tokens = state.get("total_tokens", 0) + tokens
    attempt = state.get("attempt", 0) + 1
    choice, reason = _parse(_CHOICE, text)
    if choice is not None and choice.agent not in agents:
        reason = f"agent: '{choice.agent}' is not one of: {', '.join(sorted(agents))}"
        choice = None

    shared = {"total_tokens": total_tokens, "prompt_versions": versions}
    if choice is None:
        trace.append(f"[supervisor] attempt {attempt} failed: {reason}")
        if attempt < limits.max_attempts:
            update = {"attempt": attempt, "last_error": reason, "last_raw": text, "trace": trace, **shared}
            return Command(update=update, goto="supervisor")
        trace.append(f"[supervisor] giving up after {attempt} attempts; using {fallback!r}")
        return _enter(trace, agents, fallback, **shared)

    trace.append(f"[supervisor] chose {choice.agent!r} on attempt {attempt}")
    return _enter(trace, agents, choice.agent, **shared)


def _supervisor_node_impl(
    state: SupervisorState, deps: _SupervisorDeps
) -> Command[Literal["supervisor", "plan", "__end__"]]:
    trace = list(state.get("trace", []))
    manifest = _manifest(state)
    agents, unknown = _usable(manifest, deps.policy_for(state))
    if unknown is not None:
        return _stop_unverified(state, trace, unknown, "supervisor")
    if not agents:
        trace.append("[supervisor] the catalog has no agents")
        return _finish(state, trace, "No agents are available to answer this question.")

    requested = state.get("requested_agent")
    if requested:
        if requested not in agents:
            trace.append(f"[supervisor] requested agent {requested!r} is not in the catalog")
            return _finish(state, trace, f"Agent '{requested}' is not available.")
        pinned = state.get("pinned_version")
        if pinned:
            trace.append(f"[supervisor] agent {requested!r} was requested, pinned to version {pinned}")
        else:
            trace.append(f"[supervisor] agent {requested!r} was requested")
        return _enter(trace, agents, requested)

    fallback = DEFAULT_AGENT if DEFAULT_AGENT in agents else min(agents)
    if len(agents) == 1:
        trace.append(f"[supervisor] only one agent is available: {fallback!r}")
        return _enter(trace, agents, fallback)
    return _select_agent_with_llm(state, trace, agents, manifest.limits, fallback, deps)


def _authorize_step_tools(
    state: SupervisorState,
    trace: list[str],
    name: str,
    offered: list[str],
    run_policy: RunPolicy,
) -> tuple[list[str] | None, Command | None]:
    # Only the tools the asker may use are offered, so a permission they never held does not end the run when the model
    # picks the tool; one lost after this point is caught where the tool is called.
    tools: list[str] = []
    for t in offered:
        tool_decision = run_policy.authorize_tool(name, t)
        if not tool_decision.verified:
            return None, _stop_unverified(state, trace, tool_decision, f"tool {t}")
        if tool_decision.allowed:
            tools.append(t)
    if withheld := [t for t in offered if t not in tools]:
        trace.append(f"[policy] {name}: not offered {', '.join(withheld)} (the asker may not use it)")
    return tools, None


def _authorize_handoff_targets(
    state: SupervisorState,
    trace: list[str],
    spec: Any,
    manifest: ExecutionManifest,
    chain: list[str],
    run_policy: RunPolicy,
) -> tuple[list[str] | None, Command | None]:
    targets: list[str] = []
    for t in spec.handoffs:
        if t not in manifest.agents or t in chain:
            continue
        target_decision = run_policy.authorize_agent(t)
        if not target_decision.verified:
            return None, _stop_unverified(state, trace, target_decision, f"agent {t}")
        if target_decision.allowed:
            targets.append(t)
    return targets, None


def _build_step_request(
    state: SupervisorState,
    definition: AgentDefinition,
    tools: list[str],
    targets: list[str],
    manifest: ExecutionManifest,
    must_answer: bool,
) -> tuple[StepRequest, float | None]:
    # The person's reply style, if they chose one. Every step is told how the final answer should read (it is only wording,
    # so it cannot disturb a step that returns a tool call or a hand-off); the temperature changes only on the step that
    # has to answer, never on one that is choosing a tool or an agent.
    style = current_reply_style()
    instructions = definition.instructions
    if wording := answer_instruction(style):
        instructions = f"{instructions}\n\nWhen you write your final answer: {wording}"
    temperature = definition.spec.temperature
    if not tools and not targets and (own := answer_temperature(style)) is not None:
        temperature = own
    request = StepRequest(
        state=state,
        instructions=instructions,
        tools=tools,
        targets=_descriptions({t: manifest.agents[t].definition() for t in targets}, targets),
        must_answer=must_answer,
        observations=list(state.get("observations", [])),
        handoff_note=state.get("handoff_note", ""),
        last_error=state.get("last_error"),
        last_raw=state.get("last_raw"),
    )
    return request, temperature


def _validate_step_reason(
    action: Any, reason: str | None, tools: list[str], targets: list[str]
) -> str | None:
    # What the protocol cannot know: which tools and targets this step may use.
    if isinstance(action, ToolAction) and action.tool not in tools:
        return f"tool: '{action.tool}' is not one of: {', '.join(tools) or 'none; answer instead'}"
    if isinstance(action, HandoffAction) and action.agent not in targets:
        return f"agent: '{action.agent}' is not one of: {', '.join(targets) or 'none; answer instead'}"
    return reason


def _fixed_handoff_command(
    state: SupervisorState,
    trace: list[str],
    name: str,
    spec: Any,
    manifest: ExecutionManifest,
    chain: list[str],
    run_policy: RunPolicy,
    answer: str,
    shared: dict[str, Any],
) -> Command[Literal["plan", "act", "handoff", "__end__"]] | None:
    target = spec.handoffs[0]
    if target in manifest.agents and target not in chain and len(chain) - 1 < manifest.limits.max_handoffs:
        target_decision = run_policy.authorize_agent(target)
        if not target_decision.verified:
            return _stop_unverified(state, trace, target_decision, f"agent {target}")
        if target_decision.allowed:
            pending = {"kind": "handoff", "agent": target, "note": answer}
            return Command(update={"action": pending, "trace": trace, **shared}, goto="handoff")
    trace.append(f"[agent] {name}: fixed hand-off to {target!r} is not possible; answering instead")
    return None


def _resolve_plan_command(
    state: SupervisorState,
    trace: list[str],
    name: str,
    spec: Any,
    manifest: ExecutionManifest,
    chain: list[str],
    run_policy: RunPolicy,
    *,
    action: Any,
    text: str,
    reason: str | None,
    step: int,
    shared: dict[str, Any],
) -> Command[Literal["plan", "act", "handoff", "__end__"]]:
    if reason is not None:
        attempt = state.get("attempt", 0) + 1
        trace.append(f"[agent] {name} attempt {attempt} failed: {reason}")
        if attempt < manifest.limits.max_attempts:
            update = {"attempt": attempt, "last_error": reason, "last_raw": text, "trace": trace, **shared}
            return Command(update=update, goto="plan")
        answer = _fallback_answer(text, state.get("observations", []))
        trace.append(f"[agent] {name} giving up after {attempt} attempts, falling back to the raw text")
        return _finish(state, trace, answer, **shared)

    if isinstance(action, ToolAction):
        # The same call again would give the same result. A small model that cannot move on repeats it, and
        # asking it nicely to stop did not work; what does work is the last-step prompt, which offers only an
        # answer. So jump to it, with the result already in "What you have done so far".
        done = _observation_prefix(action.tool, action.input)
        if any(o.startswith(done) for o in state.get("observations", [])):
            trace.append(f"[agent] {name} repeated a tool call it had already made; asking for the answer now")
            update = {
                "step": max(step, spec.max_steps - 1),
                "attempt": 0,
                "last_error": "",
                "last_raw": "",
                "trace": trace,
                **shared,
            }
            return Command(update=update, goto="plan")
        pending = {"kind": "tool", "tool": action.tool, "input": action.input}
        return Command(update={"action": pending, "trace": trace, **shared}, goto="act")

    if isinstance(action, HandoffAction):
        pending = {"kind": "handoff", "agent": action.agent, "note": action.note}
        return Command(update={"action": pending, "trace": trace, **shared}, goto="handoff")

    assert isinstance(action, AnswerAction)
    if spec.handoff_mode == "fixed":
        handoff_cmd = _fixed_handoff_command(
            state, trace, name, spec, manifest, chain, run_policy, action.answer, shared
        )
        if handoff_cmd is not None:
            return handoff_cmd
    trace.append(f"[agent] {name} answered ({action.confidence} confidence)")
    return _finish(state, trace, action.answer, **shared)


def _plan_node_impl(
    state: SupervisorState, deps: _SupervisorDeps
) -> Command[Literal["plan", "act", "handoff", "__end__"]]:
    """One model step of the current agent: decide what to do next, and say so in ``action``."""
    trace = list(state.get("trace", []))
    manifest = _manifest(state)
    limits = manifest.limits
    run_policy = deps.policy_for(state)
    name = state["current_agent"]
    chain = list(state.get("chain", [name]))

    decision = run_policy.authorize_agent(name)
    if not decision.verified:
        return _stop_unverified(state, trace, decision, f"agent {name}")
    pin = manifest.agents.get(name)
    if pin is None or not decision.allowed:
        trace.append(f"[agent] {name}: {decision.reason or 'it is not part of this run'}")
        return _finish(state, trace, f"Agent '{name}' is no longer available.")
    definition = pin.definition()
    spec = definition.spec

    step = state.get("step", 0) + 1
    if step == 1:  # an agent starts: the first of its steps
        emit_agent_event("agent", agent=name, version=definition.version)
    must_answer = step >= spec.max_steps
    offered = [] if must_answer else list(spec.tools)
    tools, stopped = _authorize_step_tools(state, trace, name, offered, run_policy)
    if stopped is not None:
        return stopped
    assert tools is not None

    targets: list[str] = []
    if spec.handoff_mode == "model" and not must_answer and len(chain) - 1 < limits.max_handoffs:
        allowed_targets, stopped = _authorize_handoff_targets(
            state, trace, spec, manifest, chain, run_policy
        )
        if stopped is not None:
            return stopped
        assert allowed_targets is not None
        targets = allowed_targets

    try:
        guard_token_budget(state, limits.token_budget)
    except TokenBudgetExceeded as exc:
        trace.append(f"[agent] {name}: {exc}")
        return _finish(state, trace, "Token budget exceeded before an answer could be produced.")

    request, temperature = _build_step_request(state, definition, tools, targets, manifest, must_answer)
    # The agent's own endpoint (checked against the server's when the manifest was made), else the one frozen for the run.
    model = manifest.effective_model(name)
    try:
        with (
            use_llm_model(model) if model else nullcontext(),
            use_llm_sampling(max_tokens=spec.max_tokens, top_p=spec.top_p, temperature=temperature),
            _allowance(state, limits),
        ):
            reply = deps.step_protocol.step(request)
    except TokenBudgetExceeded as exc:  # raised by the model client before the call was sent: nothing was spent
        trace.append(f"[agent] {name}: {exc}")
        return _finish(state, trace, "Token budget exceeded before an answer could be produced.")

    shared = {
        "total_tokens": state.get("total_tokens", 0) + reply.tokens,
        "prompt_versions": {**state.get("prompt_versions", {}), **reply.prompt_versions},
        "agent_versions": {**state.get("agent_versions", {}), name: definition.version},
    }
    reason = _validate_step_reason(reply.action, reply.reason, tools, targets)
    return _resolve_plan_command(
        state,
        trace,
        name,
        spec,
        manifest,
        chain,
        run_policy,
        action=reply.action,
        text=reply.raw,
        reason=reason,
        step=step,
        shared=shared,
    )


def _assess_tool_node_impl(state: SupervisorState, deps: _SupervisorDeps) -> dict[str, Any]:
    """Validate tool membership and live policy, then classify risk before pausing or executing."""
    trace = list(state.get("trace", []))
    manifest = _manifest(state)
    name = state["current_agent"]
    pending = state.get("action") or {}
    tool_name, tool_input = pending.get("tool", ""), pending.get("input", "")

    denied = _tool_denial(name, tool_name, manifest, deps.policy_for(state))
    if denied is not None:
        trace_line, answer = denied
        trace.append(trace_line)
        return {"final_answer": answer, "status": "denied", "policy_denied": True, "trace": trace}

    pin = manifest.agents[name]
    risk, needs_approval, update = assess_tool_for_approval(
        tool_name, tool_input, approval_mode=pin.spec.approval_mode
    )
    if needs_approval:
        trace.append(f"[approval] {name}: awaiting approval for {tool_name} ({risk.level} risk: {risk.explanation})")
    else:
        trace.append(f"[approval] {name}: auto-approved {tool_name} ({risk.level} risk: {risk.explanation})")
    update["trace"] = trace
    return update


def _route_after_assess(state: SupervisorState) -> Literal["request_approval", "act", "__end__"]:
    status = state.get("status")
    if status == "denied":
        return "__end__"
    return "act" if status == "approved" else "request_approval"


def _request_approval_node(state: SupervisorState) -> dict[str, Any]:
    """Collect the human's decision only; routing stays on a separate static edge
    so ``update_state(as_node="request_approval")`` what-if rewind works."""
    name = state["current_agent"]
    pending = state.get("action") or {}
    tool_name, tool_input = pending.get("tool", ""), pending.get("input", "")
    payload, allow_empty_edit = build_tool_approval_payload(
        workflow_kind="supervisor",
        agent_name=name,
        tool_name=tool_name,
        tool_input=tool_input,
        question=f"Approve agent '{name}' running tool '{tool_name}'?",
        proposed_action=state.get("proposed_action"),
        risk_level=state.get("risk_level", "medium"),
        risk_explanation=state.get("risk_explanation", ""),
    )
    response = interrupt(payload)
    pin = _manifest(state).agents.get(name)
    _, update, edited_input = apply_tool_approval_response(
        response,
        tool_name=tool_name,
        allow_empty_edit=allow_empty_edit,
        approval_mode=pin.spec.approval_mode if pin is not None else "risk",
    )
    if edited_input is not None:
        update["action"] = {**pending, "input": edited_input}
    return update


def _route_after_approval(state: SupervisorState) -> Literal["act", "reject"]:
    return "act" if state.get("status") == "approved" else "reject"


def _reject_node(state: SupervisorState) -> Command[Literal["__end__"]]:
    trace = list(state.get("trace", []))
    name = state.get("current_agent", "agent")
    tool_name = (state.get("action") or {}).get("tool", "tool")
    reason = state.get("approval", {}).get("reason") or "No reason provided"
    trace.append(f"[approval] {name}: tool '{tool_name}' rejected: {reason}")
    return _finish(state, trace, f"Action rejected: {reason}", action={}, status="rejected")


def _execute_supervisor_tool(
    deps: _SupervisorDeps,
    state: SupervisorState,
    config: RunnableConfig | None,
    name: str,
    tool_name: str,
    tool_input: str,
) -> tuple[str, bool]:
    thread_id = (config or {}).get("configurable", {}).get("thread_id") if config else None
    if deps.idempotency_store is not None and thread_id:
        key = idempotency_key(str(thread_id), name, tool_name, tool_input, str(state.get("step", 0)))
        return run_once(
            deps.idempotency_store,
            str(thread_id),
            key,
            lambda: safe_run_tool(lambda value: run_tool(tool_name, value), tool_input, timeout_s=tool_timeout(tool_name)),
            should_cache=lambda output: not output.startswith("tool error:"),
        )
    result = safe_run_tool(lambda value: run_tool(tool_name, value), tool_input, timeout_s=tool_timeout(tool_name))
    return result, False


def _act_node_impl(
    state: SupervisorState, deps: _SupervisorDeps, config: RunnableConfig | None = None
) -> Command[Literal["plan", "__end__"]]:
    """Run the tool ``plan`` chose, and keep what it returned as an observation."""
    trace = list(state.get("trace", []))
    manifest = _manifest(state)
    name = state["current_agent"]
    pending = state.get("action") or {}
    tool_name, tool_input = pending.get("tool", ""), pending.get("input", "")

    denied = _tool_denial(name, tool_name, manifest, deps.policy_for(state))
    if denied is not None:
        trace_line, answer = denied
        if answer != UNVERIFIED_ANSWER:
            trace.append(trace_line)
        return _finish(state, trace, answer, status="failed", policy_denied=True)

    step = state.get("step", 0) + 1
    emit_agent_event("tool_call", agent=name, tool=tool_name, input=tool_input)
    result, replayed = _execute_supervisor_tool(deps, state, config, name, tool_name, tool_input)
    emit_agent_event("tool_result", agent=name, tool=tool_name, output=result)
    suffix = " (replayed)" if replayed else ""
    trace.append(f"[agent] {name} used {tool_name}({tool_input!r}) -> {result!r}{suffix}")
    update = {
        "step": step,
        "attempt": 0,
        "last_error": "",
        "last_raw": "",
        "observations": [
            *state.get("observations", []),
            _format_observation(tool_name, tool_input, result),
        ],
        "executed_action": f"{tool_name}: {tool_input}",
        "replayed": replayed,
        "action": {},
        "trace": trace,
    }
    return Command(update=update, goto="plan")


def _handoff_node_impl(state: SupervisorState) -> Command[Literal["plan", "__end__"]]:
    """Pass the run to the agent ``plan`` named (a hand-off the model chose, or the fixed one after an answer)."""
    trace = list(state.get("trace", []))
    manifest = _manifest(state)
    name = state["current_agent"]
    chain = list(state.get("chain", [name]))
    pending = state.get("action") or {}
    target, note = pending.get("agent", ""), pending.get("note", "")

    if target not in manifest.agents or target in chain or len(chain) - 1 >= manifest.limits.max_handoffs:
        trace.append(f"[agent] {name}: a hand-off to {target!r} is not possible; stopping")
        return _finish(state, trace, f"The hand-off to '{target}' could not be made, so the run was stopped.")

    trace.append(f"[agent] {name} hands off to {target!r}")
    emit_agent_event("handoff", source=name, target=target, note=note[:NOTE_CHARS])
    update = {
        "current_agent": target,
        "chain": [*chain, target],
        "step": 0,
        "attempt": 0,
        "observations": [],
        "handoff_note": note[:NOTE_CHARS],
        "last_error": "",
        "last_raw": "",
        "action": {},
        "trace": trace,
    }
    return Command(update=update, goto="plan")


def build_supervisor_graph(
    catalog: AgentCatalog | None = None,
    chat: Chat | None = None,
    protocol: StepProtocol | None = None,
    policy: RunPolicy | None = None,
    *,
    checkpointer: Any = None,
    store: BaseStore | None = None,
) -> CompiledStateGraph[SupervisorState, None, SupervisorState, SupervisorState]:
    """The compiled graph. ``catalog``, ``chat`` and ``protocol`` default to the process's own (the protocol the
    ``AGENT_STEP_PROTOCOL`` setting names, asking through ``chat``); tests pass fakes.

    ``policy`` answers what the asker may do at each boundary of a run. Without one, the run's ``allowed_agents`` list
    is used as it always was (a fixed list, computed by the request).

    When ``checkpointer`` is provided, tool calls are gated through risk-based human-in-the-loop approval
    (``assess_tool`` -> ``request_approval`` -> ``act`` / ``reject``) while keeping the execution ``manifest`` frozen
    across checkpoints and guarding tool execution with ``store`` (defaulting to ``InMemoryStore``).
    """
    ask: Chat = chat or _chat
    hitl_enabled = checkpointer is not None
    deps = _SupervisorDeps(
        agent_catalog=catalog or get_catalog(),
        ask=ask,
        step_protocol=protocol or get_protocol(get_settings().agent_step_protocol, ask),
        policy=policy,
        idempotency_store=store or (InMemoryStore() if hitl_enabled else None),
    )

    @traced_node("manifest")
    def manifest_node(state: SupervisorState) -> Command[Literal["supervisor", "__end__"]]:
        return _manifest_node_impl(state, deps)

    @traced_node("supervisor")
    def supervisor_node(state: SupervisorState) -> Command[Literal["supervisor", "plan", "__end__"]]:
        return _supervisor_node_impl(state, deps)

    @traced_node("agent")
    def plan_node(state: SupervisorState) -> Command[Literal["plan", "act", "handoff", "__end__"]]:
        return _plan_node_impl(state, deps)

    def assess_tool_node(state: SupervisorState) -> dict[str, Any]:
        return _assess_tool_node_impl(state, deps)

    @traced_node("tool")
    def act_node(state: SupervisorState, config: RunnableConfig | None = None) -> Command[Literal["plan", "__end__"]]:
        return _act_node_impl(state, deps, config)

    @traced_node("handoff")
    def handoff_node(state: SupervisorState) -> Command[Literal["plan", "__end__"]]:
        return _handoff_node_impl(state)

    def plan_with_hitl(
        state: SupervisorState,
    ) -> Command[Literal["plan", "assess_tool", "act", "handoff", "__end__"]]:
        cmd = plan_node(state)
        if cmd.goto == "act":
            return Command(update=cmd.update, goto="assess_tool")
        return cmd  # type: ignore[return-value]

    builder: StateGraph[SupervisorState, None, SupervisorState, SupervisorState] = StateGraph(SupervisorState)
    builder.add_node("manifest", manifest_node)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("plan", plan_with_hitl if hitl_enabled else plan_node)
    if hitl_enabled:
        builder.add_node("assess_tool", assess_tool_node)
        builder.add_node("request_approval", _request_approval_node)
        builder.add_node("reject", _reject_node)
    builder.add_node("act", act_node)
    builder.add_node("handoff", handoff_node)
    builder.add_edge(START, "manifest")
    if hitl_enabled:
        builder.add_conditional_edges(
            "assess_tool",
            _route_after_assess,
            {"request_approval": "request_approval", "act": "act", END: END},
        )
        builder.add_conditional_edges(
            "request_approval",
            _route_after_approval,
            {"act": "act", "reject": "reject"},
        )
        return builder.compile(checkpointer=checkpointer)
    return builder.compile()


def _manifest_params(final: SupervisorState) -> dict[str, str]:
    """The run's manifest id and code revision, for the MLflow run; nothing when the run ended before one was made."""
    raw = final.get("manifest") or {}
    return {k: str(raw[k]) for k in ("manifest_id", "code_revision") if k in raw}


def invoke_supervisor(
    question: str,
    *,
    tenant_id: str | None = None,
    requested_agent: str | None = None,
    agent_version: int | None = None,
    context: str = "",
    allowed_agents: Sequence[str] | None = None,
    catalog: AgentCatalog | None = None,
    chat: Chat | None = None,
    policy: RunPolicy | None = None,
    checkpointer: Any = None,
    store: BaseStore | None = None,
    thread_id: str | None = None,
) -> tuple[SupervisorState, float]:
    """Run one question through the supervisor's graph and return the final state and the seconds it took.

    Nothing is recorded in MLflow here: ``run_supervisor`` does that for a chat, and an evaluation records its own run.
    """
    graph = build_supervisor_graph(catalog, chat, policy=policy, checkpointer=checkpointer, store=store)
    initial: SupervisorState = {"user_input": question, "trace": [], "total_tokens": 0}
    if tenant_id:
        initial["tenant_id"] = tenant_id
    if requested_agent:
        initial["requested_agent"] = requested_agent
        if agent_version:
            initial["pinned_version"] = agent_version
    if context:
        initial["context"] = context
    if allowed_agents is not None:
        initial["allowed_agents"] = list(allowed_agents)

    config: RunnableConfig = {"recursion_limit": RECURSION_LIMIT}
    if checkpointer is not None and thread_id:
        config["configurable"] = {"thread_id": thread_id}
    started = time.time()
    try:
        final = cast(SupervisorState, graph.invoke(initial, config))
    except GraphRecursionError:
        final = {**initial, "final_answer": "The agents did not reach an answer within the step limit."}
        final["trace"] = [*initial["trace"], "[supervisor] stopped: step limit reached"]
    return final, time.time() - started


_RUN_SUPERVISOR_OPTIONS = frozenset(
    {
        "tenant_id",
        "requested_agent",
        "agent_version",
        "context",
        "experiment_name",
        "experiment_id",
        "redact",
        "allowed_agents",
        "catalog",
        "chat",
        "policy",
        "checkpointer",
        "store",
        "thread_id",
    }
)


def run_supervisor(question: str, **options: Any) -> SupervisorState:
    """Run one question through the supervisor and record the run in MLflow, as ``run_agent`` does."""
    unexpected = set(options) - _RUN_SUPERVISOR_OPTIONS
    if unexpected:
        names = ", ".join(sorted(unexpected))
        raise TypeError(f"run_supervisor() got unexpected keyword argument(s): {names}")
    requested_agent: str | None = options.get("requested_agent")
    experiment_name: str = options.get("experiment_name", EXPERIMENT_NAME)
    experiment_id: str | None = options.get("experiment_id")
    redact: Callable[[str], str] = options.get("redact", keep_text)
    final, latency = invoke_supervisor(
        question,
        tenant_id=options.get("tenant_id"),
        requested_agent=requested_agent,
        agent_version=options.get("agent_version"),
        context=options.get("context", ""),
        allowed_agents=options.get("allowed_agents"),
        catalog=options.get("catalog"),
        chat=options.get("chat"),
        policy=options.get("policy"),
        checkpointer=options.get("checkpointer"),
        store=options.get("store"),
        thread_id=options.get("thread_id"),
    )

    if experiment_id is None:
        setup_experiment(experiment_name)
    chain = final.get("chain", [])
    interrupted = "__interrupt__" in final
    with mlflow.start_run(experiment_id=experiment_id, run_name="supervisor-agent"):
        mlflow.log_params(
            {
                "model": get_settings().llm_model,
                "question": redact(question),
                "requested_agent": requested_agent or "auto",
                "agent_chain": ",".join(chain),
                **({"status": "awaiting_approval"} if interrupted else {}),
                **_manifest_params(final),
                **{f"agent.{name}": str(version) for name, version in final.get("agent_versions", {}).items()},
                **{f"prompt.{name}": label for name, label in final.get("prompt_versions", {}).items()},
            }
        )
        mlflow.log_metrics(
            {
                "latency_s": round(latency, 3),
                "total_tokens": float(final.get("total_tokens", 0)),
                "handoffs": float(max(len(chain) - 1, 0)),
            }
        )
        mlflow.log_text(redact("\n".join(final.get("trace", []))), "trace.txt")
        mlflow.log_text(
            redact("[awaiting approval]" if interrupted else final.get("final_answer", "")),
            "answer.txt",
        )
    return final
