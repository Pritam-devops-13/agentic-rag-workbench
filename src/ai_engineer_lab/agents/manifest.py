"""The execution manifest: what one run is made of, resolved once when it starts and never again.

A supervisor run takes several steps over several agents, and every step used to look its agent and its stage prompts up
again in the registry. A promotion, a rollback or a prompt edit that landed between two steps changed the run under its own
feet: step 1 on version 3, step 2 on version 4, and ``agent_versions`` recording only whichever it saw last. The manifest ends
that. At the start of a run the agents it may use, the stage prompts, the model each agent asks, the limits and the tools are
resolved once and frozen; every later step reads the manifest and nothing else.

Three kinds of information meet in a run, and only the first belongs here:

* **Execution configuration** (this module): agent versions with their instructions and specs, stage prompt texts, resolved
  model endpoints, hand-off definitions (inside each spec), tool fingerprints, limits, the code revision. Fixed at the start.
* **Execution state** (the graph state): the current agent, step count, observations, tokens spent, the answer. Changes at
  every node.
* **Live policy** (agents/policy.py): who may do what. Asked again at sensitive boundaries, so that revoking someone's access
  is felt by a run that is already going. Freezing the version must not freeze the permission.

The manifest lives in the graph state as a plain JSON dict, declared with a keep-first reducer (``keep_first``): once it is
set, no node can replace it. Being in the state it is also what a checkpoint holds, so a run resumed after an approval (a
human-in-the-loop step) is the same run: same versions, same prompts.

This module has no model calls and no registry reads: the caller passes in what was resolved.
(``link_manifest`` writes to the active MLflow trace span when one is open.)
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import mlflow
from pydantic import BaseModel, ConfigDict

from ai_engineer_lab.agents.spec import AgentDefinition, AgentSpec, spec_hash
from ai_engineer_lab.clients.llm import get_llm_model, resolve_llm_model
from ai_engineer_lab.core.config import Settings, current_git_sha
from ai_engineer_lab.graphs.tools import TOOLS
from ai_engineer_lab.prompts.template import PromptTemplate

MANIFEST_KEY = "manifest"


class ManifestMissing(RuntimeError):
    """A node ran before the manifest was resolved: a bug in how the graph is wired, never a user's mistake."""


class ManifestCorrupt(RuntimeError):
    """The manifest in the state no longer matches its own id: it was changed or damaged after it was made."""


class PromptNotPinned(RuntimeError):
    """A run with a manifest asked for a stage prompt the manifest did not freeze.

    Reading it from the registry instead would be exactly the drift the manifest exists to prevent, so it is an error:
    the step protocol must name every prompt it uses (``prompts``) so that it is resolved at the start."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Limits(_Frozen):
    max_handoffs: int
    max_attempts: int
    token_budget: int
    # What an answer is assumed to cost when the agent sets no max_tokens (core/token_allowance.py); the default keeps a manifest
    # built without it valid.
    output_estimate: int = 1024


class AgentPin(_Frozen):
    name: str
    version: int
    instructions: str
    spec: AgentSpec
    spec_hash: str
    workspace: str | None = None
    model_id: str | None = None  # the LoggedModel snapshot (agents/versioning.py)
    # The gateway endpoint this agent's steps ask, already checked against what the server allows; None: the run's own.
    model: str | None = None

    def definition(self) -> AgentDefinition:
        return AgentDefinition(
            name=self.name,
            version=self.version,
            instructions=self.instructions,
            spec=self.spec,
            workspace=self.workspace,
            model_id=self.model_id,
        )


class PromptPin(_Frozen):
    name: str
    version: str
    template: str

    def template_object(self) -> PromptTemplate:
        return PromptTemplate(name=self.name, version=self.version, description="", template=self.template)


class ExecutionManifest(_Frozen):
    manifest_id: str  # a fingerprint of everything below except ``created_at``: equal ids, equal configuration
    created_at: str
    tenant_id: str | None
    protocol: str
    code_revision: str
    # The endpoint a step runs on when its agent names none: the request's own choice or the server's default, frozen here so
    # a changed default mid-run, or a context that lost the request's choice, cannot move a step to another model.
    default_model: str = ""
    limits: Limits
    agents: dict[str, AgentPin]
    prompts: dict[str, PromptPin]
    tools: dict[str, str]  # tool name -> fingerprint of what the model is told about it and how long it may run

    def effective_model(self, agent: str) -> str:
        """The endpoint the agent's steps ask: its own when its spec names an allowed one, else the run's default."""
        pin = self.agents.get(agent)
        return (pin.model if pin else None) or self.default_model


def keep_first(current: dict | None, new: dict | None) -> dict:
    """The state reducer for the manifest: the first value stays. A later node returning another one changes nothing."""
    return current or new or {}


def manifest_from_state(state: Mapping[str, object]) -> ExecutionManifest:
    """The run's manifest, checked against its own id (and tenant when the state carries one).

    Every node reads it from the state as JSON, and a checkpoint of the state (a resumed run) stores it for a long time. The id
    is a fingerprint of the content, so recomputing it shows a manifest that was changed, cut short or damaged in storage:
    such a run is stopped (``ManifestCorrupt``) instead of continuing on a configuration nobody resolved."""
    raw = state.get(MANIFEST_KEY)
    if not raw:
        raise ManifestMissing("the run has no execution manifest; the graph must resolve it first")
    manifest = ExecutionManifest.model_validate(raw)
    found = _fingerprint(_content(manifest))
    if found != manifest.manifest_id:
        raise ManifestCorrupt(
            f"the run's manifest does not match its id (it says {manifest.manifest_id}, its content is {found}); "
            "it was changed or damaged after it was made"
        )
    if "tenant_id" in state and state.get("tenant_id") != manifest.tenant_id:
        raise ManifestCorrupt(
            f"the run's manifest belongs to tenant {manifest.tenant_id!r}, not {state.get('tenant_id')!r}"
        )
    return manifest


def pinned_template(state: Mapping[str, object], name: str) -> PromptTemplate | None:
    """The stage prompt the run froze under ``name``; None when the state has no manifest (a graph that predates it).

    Validates the manifest's id (and tenant when present) before trusting its contents.
    Raises PromptNotPinned when there is a manifest and the prompt is not in it."""
    raw = state.get(MANIFEST_KEY)
    if not isinstance(raw, dict) or not raw:
        return None
    manifest = manifest_from_state(state)
    pin = manifest.prompts.get(name)
    if pin is None:
        raise PromptNotPinned(f"stage prompt {name!r} is not in this run's manifest")
    return pin.template_object()


def tool_fingerprint(name: str) -> str:
    tool = TOOLS[name]
    canonical = json.dumps(
        {"name": tool.name, "description": tool.description, "example": tool.example_input, "timeout": tool.timeout_s},
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def _content(manifest: ExecutionManifest) -> dict[str, Any]:
    """What the manifest's id is a fingerprint of: everything but the id and the time. Built the same way when the manifest is
    made and when it is checked, so the two cannot drift apart."""
    return {
        "tenant_id": manifest.tenant_id,
        "protocol": manifest.protocol,
        "code_revision": manifest.code_revision,
        "default_model": manifest.default_model,
        "limits": manifest.limits.model_dump(),
        "agents": {name: pin.model_dump(mode="json") for name, pin in sorted(manifest.agents.items())},
        "prompts": {name: pin.model_dump(mode="json") for name, pin in sorted(manifest.prompts.items())},
        "tools": dict(manifest.tools),
    }


def current_code_revision() -> str:
    return current_git_sha()


def resolve_agent_model(definition: AgentDefinition, settings: Settings) -> tuple[str | None, str | None]:
    """Resolve an agent spec's requested model endpoint against ``settings``.

    Returns ``(resolved_model, refusal_reason)``: ``(None, None)`` when the spec names no model,
    ``(endpoint, None)`` when allowed, or ``(None, reason)`` when disallowed on this server.
    """
    if not definition.spec.model:
        return None, None
    try:
        return resolve_llm_model(definition.spec.model, settings), None
    except ValueError as exc:
        return None, str(exc)


def agent_config(definition: AgentDefinition, settings: Settings) -> dict[str, Any]:
    """What an agent version's behaviour depends on besides its text, as of now: the endpoint it would run on, its definition's
    fingerprint, each tool it may call (fingerprint), and the code revision.

    An evaluation records this when it runs; comparing it with the same thing computed later says whether the score still
    describes the agent. The endpoint is the agent's own or the server's default (a request's own choice does not apply to an
    evaluation or to the table)."""
    resolved, _ = resolve_agent_model(definition, settings)
    model = resolved or settings.llm_model
    return {
        "model": model,
        "spec": spec_hash(definition),
        "tools": {name: tool_fingerprint(name) for name in sorted(set(definition.spec.tools)) if name in TOOLS},
        "code": current_code_revision(),
    }


def _fingerprint(content: Mapping[str, Any]) -> str:
    canonical = json.dumps(content, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def build_manifest(
    *,
    tenant_id: str | None,
    agents: Iterable[AgentDefinition],
    prompts: Iterable[PromptTemplate],
    protocol: str,
    limits: Limits,
    settings: Settings,
    code_revision: str | None = None,
    now: datetime | None = None,
) -> tuple[ExecutionManifest, list[str]]:
    """The manifest for what was resolved, and trace lines for anything that was adjusted on the way.

    An agent whose spec names a model the server does not allow still runs, on the run's own model, and says so; the
    decision is made here once instead of at every step."""
    notes: list[str] = []
    pins: dict[str, AgentPin] = {}
    for definition in agents:
        model, refusal = resolve_agent_model(definition, settings)
        if refusal is not None:
            notes.append(f"[agent] {definition.name}: {refusal}; using the model chosen for this request")
        pins[definition.name] = AgentPin(
            name=definition.name,
            version=definition.version,
            instructions=definition.instructions,
            spec=definition.spec,
            spec_hash=spec_hash(definition),
            workspace=definition.workspace,
            model_id=definition.model_id,
            model=model,
        )
    prompt_pins = {p.name: PromptPin(name=p.name, version=p.version, template=p.template) for p in prompts}
    used_tools = sorted({tool for pin in pins.values() for tool in pin.spec.tools if tool in TOOLS})
    revision = code_revision if code_revision is not None else current_code_revision()

    manifest = ExecutionManifest(
        manifest_id="",
        created_at=(now or datetime.now(UTC)).isoformat(timespec="seconds"),
        tenant_id=tenant_id,
        protocol=protocol,
        code_revision=revision,
        default_model=get_llm_model(settings),
        limits=limits,
        agents=pins,
        prompts=prompt_pins,
        tools={name: tool_fingerprint(name) for name in used_tools},
    )
    return manifest.model_copy(update={"manifest_id": _fingerprint(_content(manifest))}), notes


def summary_line(manifest: ExecutionManifest) -> str:
    """One trace line saying what the run froze."""
    agents = ", ".join(f"{name}:v{pin.version}" for name, pin in sorted(manifest.agents.items()))
    prompts = ", ".join(f"{name}:{pin.version}" for name, pin in sorted(manifest.prompts.items())) or "none"
    return (
        f"[manifest] {manifest.manifest_id}: agents {agents}; stage prompts {prompts}; "
        f"model {manifest.default_model}; code {manifest.code_revision}"
    )


def link_manifest(manifest: ExecutionManifest) -> None:
    """Put the manifest's id and code revision on the trace being recorded; nothing happens when no trace is open.

    Every agent the run enters is linked to its own version separately (agents/versioning.py ``link_trace``); this says
    which frozen configuration the whole trace ran under."""
    if mlflow.get_current_active_span() is None:
        return
    mlflow.update_current_trace(
        tags={"manifest_id": manifest.manifest_id, "code_revision": manifest.code_revision}
    )
