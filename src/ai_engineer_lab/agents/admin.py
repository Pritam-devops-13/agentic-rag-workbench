"""Creating, versioning and promoting agents in an organization's own MLflow registry workspace.

An organization writes only to its own workspace; the platform's agents are changed by the seed script, never through
this module. Creating an agent with the name of a platform agent replaces it for that organization alone (the catalog
reads the organization first).

Lifecycle: the first version of a new agent goes live at once (it is ``production``); every later version is put on the
``staging`` alias and runs for nobody until it is promoted; promoting any version, an older one included (a rollback),
moves ``production`` and records the version's LoggedModel snapshot (agents/versioning.py).

Promotion-gate records and rollback rules live in ``agents/promotion.py`` (re-exported here for callers).
"""

from __future__ import annotations

import builtins
import json
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from ai_engineer_lab.agents.catalog import AgentCatalog, AgentDefinition
from ai_engineer_lab.agents.evaluation import (
    SUMMARY_TAG,
    EvaluationView,
    GatePolicy,
    GateResult,
    view_from_tag,
)
from ai_engineer_lab.agents.manifest import agent_config
from ai_engineer_lab.agents.promotion import (
    GATE_RECORD_VERSION,
    GATE_TAG,
    MAX_OVERRIDE_CHARS,
    MIN_OVERRIDE_CHARS,
    NOT_A_ROLLBACK,
    PromotionRecord,
    build_promotion_record,
    gate_result,
    is_rollback,
    promotion_from_tag,
    validate_override_reason,
)
from ai_engineer_lab.agents.spec import (
    KIND,
    NAME_PATTERN,
    SPEC_TAG,
    AgentSpec,
    InvalidAgentSpec,
    parse_spec,
)
from ai_engineer_lab.agents.versioning import SnapshotStore, ensure_snapshot
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.prompts.mlflow_backend import PRODUCTION_ALIAS, STAGING_ALIAS
from ai_engineer_lab.prompts.provenance import current_stage_versions
from ai_engineer_lab.prompts.registry_writer import RegistryWriter
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name

RESERVED_NAMES = frozenset(
    {"agent", "auto", "options", "guardrails"}
)  # what /chat/agent and GET /agents/options and /agents/guardrails already mean
MAX_AGENTS_PER_ORGANIZATION = 50
MAX_INSTRUCTIONS_CHARS = 8000

logger = logging.getLogger(__name__)

__all__ = [
    "GATE_RECORD_VERSION",
    "GATE_TAG",
    "MAX_AGENTS_PER_ORGANIZATION",
    "MAX_INSTRUCTIONS_CHARS",
    "MAX_OVERRIDE_CHARS",
    "MIN_OVERRIDE_CHARS",
    "NOT_A_ROLLBACK",
    "RESERVED_NAMES",
    "AgentAdmin",
    "AgentAdminError",
    "AgentDeleted",
    "AgentDetail",
    "AgentDraft",
    "AgentSummary",
    "AgentVersion",
    "AgentWriter",
    "CreateAgentRequest",
    "GateStatus",
    "MlflowAgentWriter",
    "PromotionRecord",
    "promotion_from_tag",
]


class AgentAdminError(Exception):
    """A request the admin API refuses; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class AgentDraft(AgentSpec):
    """What an administrator writes for a new agent or a new version of one."""

    instructions: str = Field(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)

    def spec_json(self) -> str:
        return json.dumps(
            self.model_dump(exclude={"instructions"}, exclude_none=True), sort_keys=True
        )


class CreateAgentRequest(AgentDraft):
    name: str = Field(pattern=NAME_PATTERN)
    # The approved owner request (``req_...``, docs/access_requests.md) this agent is built for; it is marked done.
    request_id: str | None = Field(default=None, pattern=r"^req_[0-9a-f]{16}$")


class AgentSummary(BaseModel):
    name: str
    description: str
    version: int
    handoff_mode: str
    handoffs: list[str]
    tools: list[str]
    model: str | None
    # "organization" for an agent the caller's organization defined, "platform" for one every organization shares.
    source: str
    model_id: str | None
    # How tool calls are gated for human approval (graphs/risk.py): "risk", "always", or "never".
    approval_mode: str = "risk"
    # The workspace an administrator placed it in (None: every member runs it). ``project_name`` is filled by the route.
    project_id: str | None = None
    project_name: str | None = None
    # The version waiting on staging, if any. Only filled by the list for callers who manage agents.
    staging_version: int | None = None
    # When the version that runs was written (UTC); None when the registry did not say.
    updated_at: datetime | None = None


class GateStatus(BaseModel):
    """Whether a version that is not live yet would pass the gate if it were promoted now."""

    passed: bool
    reasons: list[str] = Field(default_factory=list)


class AgentVersion(BaseModel):
    version: int
    production: bool
    staging: bool
    # The latest evaluation of this version against the one that was live (agents/evaluation.py), if it has had one.
    evaluation: EvaluationView | None = None
    # How it was last promoted, if it ever was by this API.
    promotion: PromotionRecord | None = None
    # Filled only while the gate is on, for a version that promoting would gate (one newer than the live version).
    gate: GateStatus | None = None


class AgentDetail(AgentSummary):
    instructions: str
    max_steps: int
    # Generation settings of the agent; None where it leaves them to the defaults.
    max_tokens: int | None = None
    top_p: float | None = None
    temperature: float | None = None
    editable: bool
    versions: list[AgentVersion]
    warnings: list[str] = Field(default_factory=list)
    # "warn" or "require_eval": whether a promotion has to pass the evaluation gate (the server's setting).
    promotion_gate: str = "warn"


class AgentDeleted(BaseModel):
    name: str
    versions_deleted: int
    # Agents of the organization that still list it as a hand-off target; they skip it until it exists again.
    referenced_by: list[str]
    # True when the organization had replaced a platform agent of this name: the platform's agent is used again.
    platform_agent_now_used: bool


class AgentWriter(Protocol):
    """The registry operations an organization's workspace needs; ``tenant_id`` None is the workspace in use."""

    def prompt_kind(self, tenant_id: str | None, name: str) -> str | None:
        """The ``kind`` of the newest version of prompt ``name`` in the workspace, None if there is no such prompt."""
        ...

    def agent_names(self, tenant_id: str | None) -> list[str]: ...

    def version_numbers(self, tenant_id: str | None, name: str) -> list[int]: ...

    def version_tags(self, tenant_id: str | None, name: str) -> dict[int, dict[str, str]]:
        """Every version's tags in one call: ``{version number: {tag: value}}``."""
        ...

    def register(
        self, tenant_id: str | None, name: str, instructions: str, spec_json: str
    ) -> int: ...

    def alias(self, tenant_id: str | None, name: str, alias: str) -> int | None: ...

    def set_alias(self, tenant_id: str | None, name: str, alias: str, version: int) -> None: ...

    def set_version_tag(
        self, tenant_id: str | None, name: str, version: int, key: str, value: str
    ) -> None:
        """A version's text is immutable but its tags are not: how a measurement or a promotion record is attached to it."""
        ...

    def delete_agent(self, tenant_id: str | None, name: str) -> int:
        """Remove every version and alias of agent ``name`` from the workspace; how many versions there were."""
        ...


class MlflowAgentWriter(RegistryWriter):
    """An agent is a registry prompt tagged ``kind=agent_definition`` whose text is its instructions."""

    def agent_names(self, tenant_id: str | None) -> list[str]:
        return self.names_of_kind(tenant_id, KIND)

    def register(self, tenant_id: str | None, name: str, instructions: str, spec_json: str) -> int:
        return self.register_version(
            tenant_id, name, instructions, {"kind": KIND, SPEC_TAG: spec_json}, "agent version"
        )

    def delete_agent(self, tenant_id: str | None, name: str) -> int:
        return self.delete_prompt(tenant_id, name)


def _project_from_tags(
    tags: Mapping[int, Mapping[str, str]], production: int | None
) -> str | None:
    if not tags:
        return None
    target = production if production is not None and production in tags else max(tags)
    raw = tags.get(target, {}).get(SPEC_TAG)
    try:
        found = json.loads(raw).get("project_id") if raw else None
    except (ValueError, AttributeError):
        return None
    return found if isinstance(found, str) else None


class AgentAdmin:
    def __init__(
        self,
        settings: Settings,
        catalog: AgentCatalog,
        writer: AgentWriter,
        snapshots: SnapshotStore,
        git_sha: str = "unknown",
        stage_versions: Callable[[str | None], Mapping[str, str]] | None = None,
    ) -> None:
        self._settings = settings
        self._catalog = catalog
        self._writer = writer
        self._snapshots = snapshots
        self._git_sha = git_sha
        # Defer lookup of the module-level default so existing tests can monkeypatch ``current_stage_versions``.
        self._stage_versions: Callable[[str | None], Mapping[str, str]] = (
            stage_versions or (lambda tenant_id: current_stage_versions(tenant_id))
        )

    def _own_workspace(self, tenant_id: str | None) -> str | None:
        return tenant_workspace_name(tenant_id) if tenant_id else None

    def _source(self, definition: AgentDefinition, tenant_id: str | None) -> str:
        own = self._own_workspace(tenant_id)
        return "organization" if own is not None and definition.workspace == own else "platform"

    @staticmethod
    def _is_editable(summary: AgentSummary, tenant_id: str | None) -> bool:
        return summary.source == "organization" or tenant_id is None

    def _summary(self, definition: AgentDefinition, tenant_id: str | None) -> AgentSummary:
        spec = definition.spec
        return AgentSummary(
            name=definition.name,
            description=spec.description,
            version=definition.version,
            handoff_mode=spec.handoff_mode,
            handoffs=spec.handoffs,
            tools=spec.tools,
            model=spec.model,
            approval_mode=spec.approval_mode,
            source=self._source(definition, tenant_id),
            model_id=definition.model_id,
            project_id=spec.project_id,
            updated_at=(
                datetime.fromtimestamp(definition.updated_at / 1000, tz=UTC)
                if definition.updated_at is not None
                else None
            ),
        )

    def list(self, tenant_id: str | None, *, with_staging: bool = False) -> list[AgentSummary]:
        found = [self._summary(d, tenant_id) for d in self._catalog.list(tenant_id)]
        if not with_staging:
            return found
        # Only editable agents have versions to stage; a platform agent's registry is not ours to read.
        return [
            a.model_copy(
                update={"staging_version": self._writer.alias(tenant_id, a.name, STAGING_ALIAS)}
            )
            if self._is_editable(a, tenant_id)
            else a
            for a in found
        ]

    def detail(self, tenant_id: str | None, name: str) -> AgentDetail:
        try:
            definition = self._catalog.get(name, tenant_id)
        except KeyError:
            raise AgentAdminError(404, "Unknown agent.") from None
        except InvalidAgentSpec as exc:
            raise AgentAdminError(409, str(exc)) from None
        return self._detail(tenant_id, definition)

    def _evaluate_version(
        self,
        tenant_id: str | None,
        name: str,
        version: int,
        production: int | None,
        version_tags: Mapping[str, str],
        *,
        stage: Mapping[str, str] | None,
        policy: GatePolicy,
        compute_gate: bool,
        definition: AgentDefinition | None = None,
    ) -> tuple[EvaluationView | None, GateResult | None]:
        """Build the ``EvaluationView`` and optional ``GateResult`` for one version."""
        raw = version_tags.get(SUMMARY_TAG)
        if not raw:
            current_cfg = None
        elif definition is not None:
            current_cfg = agent_config(definition, self._settings)
        else:
            current_cfg = self._current_config(tenant_id, name, version)
        evaluation = view_from_tag(
            raw,
            version=version,
            live_version=production,
            current_stage=stage,
            current_config=current_cfg,
        )
        result = (
            gate_result(evaluation, policy, version, production)
            if compute_gate and not is_rollback(version, production, version_tags)
            else None
        )
        return evaluation, result

    def _detail(
        self,
        tenant_id: str | None,
        definition: AgentDefinition,
        warnings: builtins.list[str] | None = None,
    ) -> AgentDetail:
        summary = self._summary(definition, tenant_id)
        editable = self._is_editable(summary, tenant_id)
        versions: list[AgentVersion] = []
        if editable:
            production = self._writer.alias(tenant_id, definition.name, PRODUCTION_ALIAS)
            staging = self._writer.alias(tenant_id, definition.name, STAGING_ALIAS)
            tags = self._writer.version_tags(tenant_id, definition.name)
            # The stage prompts are looked up only when some version has an evaluation to compare them with.
            stage = (
                self._stage_versions(tenant_id)
                if any(SUMMARY_TAG in t for t in tags.values())
                else None
            )
            gated = self._settings.agent_promotion_gate == "require_eval"
            policy = self._gate_policy()
            for n in sorted(tags):
                evaluation, result = self._evaluate_version(
                    tenant_id,
                    definition.name,
                    n,
                    production,
                    tags[n],
                    stage=stage,
                    policy=policy,
                    compute_gate=gated,
                )
                versions.append(
                    AgentVersion(
                        version=n,
                        production=n == production,
                        staging=n == staging,
                        evaluation=evaluation,
                        promotion=promotion_from_tag(tags[n].get(GATE_TAG)),
                        gate=GateStatus(passed=result.passed, reasons=list(result.reasons))
                        if result is not None
                        else None,
                    )
                )
        return AgentDetail(
            **summary.model_dump(),
            instructions=definition.instructions,
            max_steps=definition.spec.max_steps,
            max_tokens=definition.spec.max_tokens,
            top_p=definition.spec.top_p,
            temperature=definition.spec.temperature,
            editable=editable,
            versions=versions,
            warnings=warnings or [],
            promotion_gate=self._settings.agent_promotion_gate,
        )

    @staticmethod
    def _checked(name: str, draft: AgentDraft) -> str:
        spec_json = draft.spec_json()
        try:
            parse_spec(name, spec_json)
        except InvalidAgentSpec as exc:
            raise AgentAdminError(422, str(exc)) from None
        return spec_json

    def _warnings(self, tenant_id: str | None, name: str, draft: AgentDraft) -> builtins.list[str]:
        known = {a.name for a in self._catalog.list(tenant_id)} | {name}
        missing = [t for t in draft.handoffs if t not in known]
        notes = [
            f"hand-off target '{t}' is not an agent yet; it is skipped until it exists"
            for t in missing
        ]
        # A model call is refused before it is sent when its prompt plus max_tokens is more than the run has left
        # (core/token_allowance.py), so a max_tokens at or above the whole budget can never be afforded: every run stops.
        budget = getattr(self._settings, "agent_run_token_budget", None)
        if budget and draft.max_tokens is not None and draft.max_tokens >= budget:
            notes.append(
                f"max_tokens ({draft.max_tokens}) is not below the run's token budget ({budget}), so no model call of this "
                "agent can be afforded and every run of it will stop before answering; lower it, or ask an operator to "
                "raise AGENT_RUN_TOKEN_BUDGET"
            )
        return notes

    def check_creatable(self, tenant_id: str | None, name: str, draft: AgentDraft) -> str:
        """Every refusal ``create`` would make, without writing anything (so a caller can do work that has to come
        first, such as registering the agent's WorkOS resource, knowing the registry write will be attempted)."""
        if name in RESERVED_NAMES:
            raise AgentAdminError(422, f"'{name}' is reserved.")
        spec_json = self._checked(name, draft)
        if self._writer.prompt_kind(tenant_id, name) is not None:
            raise AgentAdminError(
                409, f"'{name}' already exists in this organization; add a version to it."
            )
        if len(self._writer.agent_names(tenant_id)) >= MAX_AGENTS_PER_ORGANIZATION:
            raise AgentAdminError(
                409, f"An organization can define at most {MAX_AGENTS_PER_ORGANIZATION} agents."
            )
        return spec_json

    def project_of(self, tenant_id: str | None, name: str) -> str | None:
        """The workspace the organization's own agent ``name`` was placed in, read from its live version (the newest
        one when none is live), without validating the spec: a broken definition must not lose its scope."""
        if self._writer.prompt_kind(tenant_id, name) != KIND:
            return None
        tags = self._writer.version_tags(tenant_id, name)
        production = self._writer.alias(tenant_id, name, PRODUCTION_ALIAS) if tags else None
        return _project_from_tags(tags, production)

    def create(
        self, tenant_id: str | None, name: str, draft: AgentDraft, *, actor: str | None = None
    ) -> AgentDetail:
        # Always re-checked even if a caller ran ``check_creatable`` before external setup (e.g. WorkOS).
        spec_json = self.check_creatable(tenant_id, name, draft)

        number = self._writer.register(tenant_id, name, draft.instructions, spec_json)
        self._writer.set_alias(tenant_id, name, PRODUCTION_ALIAS, number)
        self._catalog.invalidate(tenant_id)
        # Record the promotion before the snapshot so a tracking outage never deprives v1 of its rollback marker.
        record = build_promotion_record(
            outcome="created",
            mode=self._settings.agent_promotion_gate,
            actor=actor,
        )
        self._record_promotion(tenant_id, name, number, record)
        warnings = self._warnings(tenant_id, name, draft)
        try:
            self._record_snapshot(tenant_id, name, number)
        except Exception:
            logger.warning(
                "agent %s: version %s is live, but its tracking snapshot could not be recorded",
                name,
                number,
                exc_info=True,
            )
            warnings.append(
                f"Version {number} is live, but its tracking snapshot could not be recorded; promoting version {number} again will retry it."
            )
        return self._detail(tenant_id, self._catalog.get(name, tenant_id), warnings)

    def add_version(self, tenant_id: str | None, name: str, draft: AgentDraft) -> AgentDetail:
        kind = self._writer.prompt_kind(tenant_id, name)
        if kind is None:
            raise AgentAdminError(
                404, "This organization has no agent of that name; create one first."
            )
        if kind != KIND:
            raise AgentAdminError(409, f"'{name}' is not an agent.")
        # The workspace is fixed when the agent is created: a version cannot move it, and one that says nothing keeps it.
        tags = self._writer.version_tags(tenant_id, name)
        production = self._writer.alias(tenant_id, name, PRODUCTION_ALIAS) if tags else None
        placed = _project_from_tags(tags, production)
        if draft.project_id is not None and draft.project_id != placed:
            raise AgentAdminError(409, "An agent stays in the workspace it was created in.")
        draft = draft.model_copy(update={"project_id": placed})
        spec_json = self._checked(name, draft)

        number = self._writer.register(tenant_id, name, draft.instructions, spec_json)
        self._writer.set_alias(tenant_id, name, STAGING_ALIAS, number)
        self._catalog.invalidate(tenant_id)
        return self._detail(
            tenant_id, self._catalog.get(name, tenant_id), self._warnings(tenant_id, name, draft)
        )

    def promote(
        self,
        tenant_id: str | None,
        name: str,
        version: int,
        *,
        actor: str | None = None,
        override_reason: str | None = None,
    ) -> AgentDetail:
        """Make ``version`` the one that runs. ``actor`` (who is promoting) goes on the version's promotion record.

        With the gate on (``AGENT_PROMOTION_GATE=require_eval``) a version newer than the live one must have a good evaluation
        (``check_gate``), or ``override_reason`` must say why it is promoted without one (409 without it; 422 if non-blank and
        outside ``MIN_OVERRIDE_CHARS``..``MAX_OVERRIDE_CHARS``). The check is made before anything is moved."""
        if self._writer.prompt_kind(tenant_id, name) != KIND:
            raise AgentAdminError(404, "This organization has no agent of that name.")
        tags = self._writer.version_tags(tenant_id, name)
        if version not in tags:
            raise AgentAdminError(404, f"Agent '{name}' has no version {version}.")
        try:
            candidate = self._catalog.get_version(name, version, tenant_id)
        except InvalidAgentSpec as exc:
            raise AgentAdminError(409, f"Version {version} cannot be promoted: {exc}") from None
        production = self._writer.alias(tenant_id, name, PRODUCTION_ALIAS)
        placed = _project_from_tags(tags, production)
        if candidate.spec.project_id != placed:
            # Whoever can write to the registry directly could otherwise make a workspace agent organization-wide.
            raise AgentAdminError(
                409,
                f"Version {version} is in a different workspace than the agent, so it cannot be promoted.",
            )

        if production is not None and version == production:
            if not candidate.model_id:
                try:
                    self._record_snapshot(tenant_id, name, version, definition=candidate)
                except Exception as exc:
                    logger.warning(
                        "agent %s: no snapshot of version %s, so tracking could not be backfilled",
                        name,
                        version,
                        exc_info=True,
                    )
                    raise AgentAdminError(
                        503,
                        f"Version {version} could not be recorded for tracking. Nothing has changed; try again.",
                    ) from exc
            return self._detail(tenant_id, self._catalog.get(name, tenant_id))

        record = self._gate(
            tenant_id,
            name,
            version,
            production,
            actor,
            override_reason,
            tags=tags,
            candidate=candidate,
        )

        # The snapshot (the LoggedModel the agent's traces link to) is made before anything moves: if the tracking server will
        # not make it, the version is not live and nothing has changed, instead of live without the lineage it should have.
        try:
            self._record_snapshot(tenant_id, name, version, definition=candidate)
        except Exception as exc:
            logger.warning(
                "agent %s: no snapshot of version %s, so it was not made live",
                name,
                version,
                exc_info=True,
            )
            raise AgentAdminError(
                503,
                f"Version {version} could not be recorded for tracking, so it was not made live. Nothing has changed; try again.",
            ) from exc
        self._writer.set_alias(tenant_id, name, PRODUCTION_ALIAS, version)
        self._catalog.invalidate(tenant_id)
        if record is not None:
            self._record_promotion(tenant_id, name, version, record)
        else:
            logger.info(
                "agent %s: version %s made live again (it was %s) by %s; no promotion record is written for a rollback",
                name,
                version,
                production,
                actor,
            )
        return self._detail(tenant_id, self._catalog.get(name, tenant_id))

    def _gate_policy(self) -> GatePolicy:
        s = self._settings
        return GatePolicy(
            min_score=s.agent_gate_min_score,
            max_drop=s.agent_gate_max_drop,
            min_questions=s.agent_gate_min_questions,
        )

    def _current_config(self, tenant_id: str | None, name: str, version: int) -> dict[str, Any] | None:
        """What the version would run under now (``manifest.agent_config``), to compare with what its evaluation recorded.

        None when the version cannot be read: nothing is then compared, which leaves the evaluation as valid as it was
        (the same call fails the promotion itself a few lines later if the version is truly gone)."""
        try:
            return agent_config(self._catalog.get_version(name, version, tenant_id), self._settings)
        except (KeyError, InvalidAgentSpec):
            return None

    def _gate(
        self,
        tenant_id: str | None,
        name: str,
        version: int,
        production: int | None,
        actor: str | None,
        override_reason: str | None,
        *,
        tags: Mapping[int, Mapping[str, str]] | None = None,
        candidate: AgentDefinition | None = None,
    ) -> PromotionRecord | None:
        """Decide whether ``version`` may go live, and what to record. Raises 409 when the gate is on and it may not.

        Returns None for the version that is already live and for a rollback (a return to a version that was live before,
        ``is_rollback``): neither is gated, and no record is written, since it would replace the record of how that version
        first went live, which is the more useful one to keep (the rollback is in the log)."""
        mode = self._settings.agent_promotion_gate
        all_tags = tags if tags is not None else self._writer.version_tags(tenant_id, name)
        version_tags = all_tags.get(version, {})
        if is_rollback(version, production, version_tags):
            return None
        stage = self._stage_versions(tenant_id) if SUMMARY_TAG in version_tags else None
        _, result = self._evaluate_version(
            tenant_id,
            name,
            version,
            production,
            version_tags,
            stage=stage,
            policy=self._gate_policy(),
            compute_gate=True,
            definition=candidate,
        )
        assert result is not None
        if mode != "require_eval":
            return build_promotion_record(
                outcome="ungated", mode=mode, actor=actor, reasons=result.reasons
            )
        if result.passed:
            return build_promotion_record(
                outcome="passed", mode=mode, actor=actor, reasons=result.reasons
            )  # a reason nobody needed is not kept
        try:
            reason = validate_override_reason(override_reason)
        except ValueError as exc:
            raise AgentAdminError(422, str(exc)) from None
        if reason is None:
            raise AgentAdminError(
                409,
                f"Version {version} cannot be promoted yet: {' '.join(result.reasons)} "
                "Run an evaluation on it, or promote it with an override reason (the reason is recorded).",
            )
        logger.warning(
            "agent %s: version %s promoted past the evaluation gate by %s. Reasons: %s. Override: %s",
            name,
            version,
            actor,
            "; ".join(result.reasons),
            reason,
        )
        return build_promotion_record(
            outcome="overridden",
            mode=mode,
            actor=actor,
            reasons=result.reasons,
            override_reason=reason,
        )

    def _record_promotion(
        self, tenant_id: str | None, name: str, version: int, record: PromotionRecord
    ) -> None:
        """Attach the record to the version. The version is already live by now, so a registry that will not take the tag is
        logged and not raised: a person who is told the promotion failed would try again, and it did not."""
        try:
            self._writer.set_version_tag(tenant_id, name, version, GATE_TAG, record.to_tag())
        except Exception:
            logger.warning(
                "agent %s: version %s is live, but its promotion record (%s) could not be written",
                name,
                version,
                record.outcome,
                exc_info=True,
            )

    def delete(self, tenant_id: str | None, name: str) -> AgentDeleted:
        """Erase one of the organization's own agents, all its versions. The LoggedModel snapshots stay, so the
        traces the agent made keep their lineage; the agent itself cannot be brought back."""
        if self._writer.prompt_kind(tenant_id, name) != KIND:
            raise AgentAdminError(404, "This organization has no agent of that name.")
        referenced_by = sorted(
            a.name
            for a in self._catalog.list(tenant_id)
            if name in a.spec.handoffs and a.name != name
        )
        deleted = self._writer.delete_agent(tenant_id, name)
        self._catalog.invalidate(tenant_id)
        try:
            self._catalog.get(name, tenant_id)
            platform_again = True
        except (KeyError, InvalidAgentSpec):
            platform_again = False
        return AgentDeleted(
            name=name,
            versions_deleted=deleted,
            referenced_by=referenced_by,
            platform_agent_now_used=platform_again,
        )

    def _record_snapshot(
        self,
        tenant_id: str | None,
        name: str,
        version: int,
        *,
        definition: AgentDefinition | None = None,
    ) -> None:
        target = definition if definition is not None else self._catalog.get_version(name, version, tenant_id)
        ensure_snapshot(target, self._snapshots, git_sha=self._git_sha)
        self._catalog.invalidate(tenant_id)
