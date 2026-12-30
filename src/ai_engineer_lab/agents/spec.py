"""What an agent definition says, and the checks that make it safe to run.

An agent is one MLflow registry prompt: its text is the agent's instructions, and the version tag ``agent.spec``
holds this spec as JSON. Anyone who can write to the registry can write a spec, so every field is checked before the
agent is used: tools come only from the server's own registry, and handoff targets are plain agent names.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ai_engineer_lab.graphs.tools import TOOLS

KIND = "agent_definition"
SPEC_TAG = "agent.spec"
MODEL_ID_TAG = "agent.model_id"  # the LoggedModel snapshot of this version (agents/versioning.py)
NAME_PATTERN = r"^[a-z][a-z0-9-]{1,62}$"
MAX_STEPS_LIMIT = 10
MAX_TOKENS_LIMIT = 32768
# Sampling fields shared by spec hashing and LoggedModel snapshots.
SAMPLING_FIELDS: tuple[str, ...] = ("max_tokens", "top_p", "temperature")
# Optional fields dropped from ``spec_hash`` when None so specs created before those fields existed keep their hash.
_HASH_OPTIONAL_WHEN_NONE: tuple[str, ...] = ("project_id", *SAMPLING_FIELDS)


class InvalidAgentSpec(ValueError):
    """The agent's spec is missing, not JSON, or breaks a rule below."""


class AgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # What the supervisor reads to decide whether this agent fits a question, so it has to say something.
    description: str = Field(min_length=10, max_length=500)
    # A gateway endpoint name; None means the one model routing picks.
    model: str | None = None
    tools: list[str] = Field(default_factory=list)
    # "none": answers and finishes. "model": may hand off to any of ``handoffs``, as it decides.
    # "fixed": always passes to the single agent in ``handoffs``.
    handoffs: list[str] = Field(default_factory=list)
    handoff_mode: Literal["none", "model", "fixed"] = "none"
    max_steps: int = Field(default=4, ge=1, le=MAX_STEPS_LIMIT)
    # How the model is sampled on each of this agent's steps (clients/llm.py ``use_llm_sampling``). None sends nothing and
    # keeps what the code does today (temperature 0, the provider's own max_tokens and top_p). No top_k: it is
    # provider-specific, and the RAG ``top_k`` is retrieval, not sampling.
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_TOKENS_LIMIT)
    top_p: float | None = Field(default=None, gt=0, le=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    # Whether tool calls require human approval before executing (graphs/risk.py).
    # "risk": auto-approve low-risk local tools; pause on external, medium-, or high-risk calls.
    # "always": pause before every tool call. "never": skip human approval checks for this agent.
    approval_mode: Literal["risk", "always", "never"] = "risk"
    # The workspace an administrator placed the agent in (docs/access_requests.md): only the people with a role on it, and
    # administrators, may see or run it. None: an organization-wide agent every member runs. Set when the agent is
    # created and never changed by a later version.
    project_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{1,64}$")

    @model_validator(mode="after")
    def _check(self) -> AgentSpec:
        unknown = sorted(set(self.tools) - set(TOOLS))
        if unknown:
            raise ValueError(f"unknown tools: {', '.join(unknown)}")
        if len(set(self.tools)) != len(self.tools) or len(set(self.handoffs)) != len(self.handoffs):
            raise ValueError("tools and handoffs must not repeat")
        bad = [name for name in self.handoffs if not re.fullmatch(NAME_PATTERN, name)]
        if bad:
            raise ValueError(f"invalid handoff names: {', '.join(bad)}")
        if self.handoff_mode == "none" and self.handoffs:
            raise ValueError("handoff_mode 'none' takes no handoffs")
        if self.handoff_mode == "model" and not self.handoffs:
            raise ValueError("handoff_mode 'model' needs at least one handoff")
        if self.handoff_mode == "fixed" and len(self.handoffs) != 1:
            raise ValueError("handoff_mode 'fixed' needs exactly one handoff")
        return self


def parse_spec(name: str, raw: str | None) -> AgentSpec:
    """The validated spec for agent ``name`` from its ``agent.spec`` tag value."""
    if not raw:
        raise InvalidAgentSpec(f"agent '{name}' has no {SPEC_TAG} tag")
    try:
        spec = AgentSpec.model_validate(json.loads(raw))
    except json.JSONDecodeError as exc:
        raise InvalidAgentSpec(f"agent '{name}': {SPEC_TAG} is not JSON ({exc.msg})") from exc
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'spec'}: {e['msg']}" for e in exc.errors())
        raise InvalidAgentSpec(f"agent '{name}': {problems}") from exc
    if name in spec.handoffs:
        raise InvalidAgentSpec(f"agent '{name}' cannot hand off to itself")
    return spec


@dataclass(frozen=True)
class AgentDefinition:
    name: str
    version: int
    instructions: str
    spec: AgentSpec
    # The workspace it was read from (None: the one MLflow was already using) and its LoggedModel snapshot, if one
    # has been made.
    workspace: str | None = None
    model_id: str | None = None
    # When the version that runs was written (milliseconds since the epoch); None when the registry did not say.
    updated_at: int | None = None


def spec_hash(definition: AgentDefinition) -> str:
    """A short fingerprint of everything that makes this version behave as it does."""
    spec = definition.spec.model_dump()
    for field in _HASH_OPTIONAL_WHEN_NONE:
        if spec.get(field) is None:
            spec.pop(field, None)
    canonical = json.dumps({"instructions": definition.instructions, "spec": spec}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]
