"""How one agent step is asked of the model and read back: the one part of the supervisor that depends on how capable
the model is.

The supervisor (graphs/supervisor.py) decides everything that does not depend on the model: which tools and hand-off
targets a step may use, the step and hand-off limits, the token budget, repeated calls, what to do with each action. It
asks a ``StepProtocol`` for one step and gets back a ``StepReply``: an action, or the reason there is none.

``JsonTextProtocol`` is the text-only protocol: a registry prompt asks for one JSON object and the reply is parsed. It
works with any model, and it is where the workarounds for weak ones live (a tool's name written as the action, a vague
validation error). A model that supports native tool calling can have a protocol of its own that sends the allowed
tools and hand-offs as function definitions and maps a tool call back to the same actions; nothing else changes. To add
one: write the class, register it in ``PROTOCOLS``, and set ``AGENT_STEP_PROTOCOL``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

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
from ai_engineer_lab.graphs.tools import TOOLS, tool_catalog

Chat = Callable[[list[dict]], tuple[str, int]]


class AnswerAction(BaseModel):
    action: Literal["answer"]
    answer: str
    confidence: Literal["low", "medium", "high"] = "medium"


class ToolAction(BaseModel):
    action: Literal["tool"]
    tool: str
    input: str = ""


class HandoffAction(BaseModel):
    action: Literal["handoff"]
    agent: str
    note: str = ""


StepAction = AnswerAction | ToolAction | HandoffAction
_ACTION: TypeAdapter[StepAction] = TypeAdapter(Annotated[StepAction, Field(discriminator="action")])


@dataclass(frozen=True)
class StepRequest:
    """Everything a protocol needs to ask for one step; none of it says how to ask."""

    state: Mapping[str, Any]  # the run's state: the question, the conversation context, the tenant, prompt versions
    instructions: str  # the agent's own instructions
    tools: list[str]  # tools offered on this step (none on the last step)
    targets: dict[str, str]  # agents it may hand off to on this step: name -> one-line description (none on the last)
    must_answer: bool
    observations: list[str]  # "tool(input) -> result" for each tool this agent has used so far
    handoff_note: str  # what the previous agent passed on, if there was one
    last_error: str | None = None  # why the previous reply to this step was refused, if it was
    last_raw: str | None = None


@dataclass(frozen=True)
class StepReply:
    action: StepAction | None  # None when the reply held no usable action
    reason: str | None  # then, why not: shown to the model when the step is asked again
    raw: str  # what the model said
    tokens: int
    prompt_versions: dict[str, str] = field(default_factory=dict)


class StepProtocol(Protocol):
    def step(self, request: StepRequest) -> StepReply: ...


def one_line(text: str) -> str:
    return " ".join(text.split())


def agent_lines(descriptions: Mapping[str, str]) -> str:
    """``- name: description`` for each agent, for a prompt."""
    return "\n".join(f"- {name}: {one_line(text)}" for name, text in descriptions.items())


def _parse_action(text: str, tools: list[str], targets: list[str]) -> tuple[StepAction | None, str | None]:
    """The validated reply of an agent step, or None and a reason the model can act on.

    A small model often writes the tool's name where the action belongs (``{"action": "calculator", ...}``); that is
    unambiguous, so it is read as using that tool. Any other unknown action gets a message that says what is allowed.
    """
    raw = _extract_json(text)
    if raw is None:
        return None, "no valid JSON found"
    if isinstance(raw.get("action"), str) and raw["action"] in tools:
        raw = {"action": "tool", "tool": raw["action"], "input": str(raw.get("input", ""))}
    try:
        return _ACTION.validate_python(raw), None
    except ValidationError as exc:
        if any(error["type"] in {"union_tag_invalid", "union_tag_not_found"} for error in exc.errors()):
            allowed = ["answer"] + (["tool"] if tools else []) + (["handoff"] if targets else [])
            reason = f'action: {raw.get("action")!r} is not valid; "action" must be exactly one of: {", ".join(allowed)}'
            if tools:
                reason += f'. To use a tool, set "action" to "tool" and put its name ({", ".join(tools)}) in "tool"'
            return None, reason
        return None, _summarize_validation_error(exc)


def _tool_example(tools: list[str]) -> str:
    """One valid tool call, built from the agent's first tool, to show the model the exact shape."""
    if not tools:
        return ""
    first = TOOLS[tools[0]]
    return json.dumps({"action": "tool", "tool": first.name, "input": first.example_input})


class JsonTextProtocol:
    """Ask for one JSON object in plain text (registry prompt ``agent_step``) and parse it."""

    # The registry prompts this protocol reads. The supervisor freezes them in the run's manifest when it starts, so a
    # protocol that uses another prompt must list it here.
    prompts = ("agent_step",)

    def __init__(self, ask: Chat) -> None:
        self._ask = ask

    def step(self, request: StepRequest) -> StepReply:
        prompt, versions = _render_prompt(
            request.state,  # type: ignore[arg-type]
            "agent_step",
            instructions=request.instructions,
            tools=tool_catalog(request.tools) if request.tools else "",
            tool_example=_tool_example(request.tools),
            targets=agent_lines(request.targets) if request.targets else "",
            must_answer=request.must_answer,
            handoff_note=request.handoff_note,
            observations="\n".join(request.observations),
            feedback=_feedback_block(request.last_raw, request.last_error),
        )
        text, tokens = self._ask([{"role": "user", "content": prompt}])
        action, reason = _parse_action(text, request.tools, list(request.targets))
        return StepReply(action=action, reason=reason, raw=text, tokens=tokens, prompt_versions=versions)


PROTOCOLS: dict[str, Callable[[Chat], StepProtocol]] = {"json": JsonTextProtocol}


def get_protocol(name: str, ask: Chat) -> StepProtocol:
    try:
        factory = PROTOCOLS[name]
    except KeyError:
        raise ValueError(f"unknown agent step protocol {name!r}; known: {', '.join(PROTOCOLS)}") from None
    return factory(ask)
