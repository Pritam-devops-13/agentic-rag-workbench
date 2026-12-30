"""MLflow's agent versioning: one LoggedModel per agent version, and traces linked to it.

A registry prompt version is the unit an organization edits and promotes; the LoggedModel is its immutable record
for lineage: the parameters it ran with (prompt version, model, tools, handoffs), the content hash and the code
revision. Traces made by that version carry its ``model_id``, so MLflow can show them, and later evaluations, per
version. The snapshot is made when a version is created or promoted (and by the seed script), never while serving a
request; a request only reads the ``agent.model_id`` tag the snapshot left on the prompt version.
"""

from __future__ import annotations

import re
from typing import Protocol

import mlflow
from mlflow import MlflowClient
from mlflow.tracing.constant import TraceMetadataKey

from ai_engineer_lab.agents.spec import (
    MODEL_ID_TAG,
    NAME_PATTERN,
    SAMPLING_FIELDS,
    AgentDefinition,
    spec_hash,
)
from ai_engineer_lab.tracking.experiments import EXPERIMENT_AGENT
from ai_engineer_lab.tracking.workspaces import workspace_context, workspace_experiment_id

__all__ = [
    "MlflowSnapshotStore",
    "SnapshotStore",
    "ensure_snapshot",
    "link_trace",
    "snapshot_params",
    "spec_hash",
]


def snapshot_params(definition: AgentDefinition) -> dict[str, str]:
    spec = definition.spec
    return {
        "prompt_uri": f"prompts:/{definition.name}/{definition.version}",
        "model": spec.model or "routing",
        "tools": ",".join(spec.tools),
        "handoffs": ",".join(spec.handoffs),
        "handoff_mode": spec.handoff_mode,
        "max_steps": str(spec.max_steps),
        **{
            name: str(value)
            for name in SAMPLING_FIELDS
            if (value := getattr(spec, name)) is not None
        },
    }


class SnapshotStore(Protocol):
    def find(self, workspace: str | None, name: str, version: int) -> str | None:
        """The model id of an existing snapshot of this agent version, if there is one."""
        ...

    def create(self, workspace: str | None, name: str, version: int, params: dict[str, str], tags: dict[str, str]) -> str: ...

    def record(self, workspace: str | None, name: str, version: int, model_id: str) -> None:
        """Remember the snapshot on the prompt version itself, where the catalog finds it."""
        ...


class MlflowSnapshotStore:
    def __init__(self, tracking_uri: str) -> None:
        # The experiment and LoggedModel calls below are MLflow's module-level ones, which use the process-wide URI
        # (the API already sets it, in tracking/workspaces.py); a script has not.
        mlflow.set_tracking_uri(tracking_uri)
        self._client = MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)

    def find(self, workspace: str | None, name: str, version: int) -> str | None:
        if not re.fullmatch(NAME_PATTERN, name):
            raise ValueError(f"Invalid agent name: {name!r}")
        with workspace_context(workspace):
            experiment_id = workspace_experiment_id(EXPERIMENT_AGENT)
            found = mlflow.search_logged_models(
                experiment_ids=[experiment_id],
                filter_string=f"tags.agent = '{name}' AND tags.agent_version = '{int(version)}'",
                max_results=1,
                output_format="list",
            )
            return found[0].model_id if found else None

    def create(self, workspace: str | None, name: str, version: int, params: dict[str, str], tags: dict[str, str]) -> str:
        with workspace_context(workspace):
            model = mlflow.create_external_model(
                name=name,
                experiment_id=workspace_experiment_id(EXPERIMENT_AGENT),
                params=params,
                tags={"agent_version": str(version), **tags},
                model_type="agent",
            )
            return model.model_id

    def record(self, workspace: str | None, name: str, version: int, model_id: str) -> None:
        with workspace_context(workspace):
            self._client.set_prompt_version_tag(name, version, MODEL_ID_TAG, model_id)


def ensure_snapshot(definition: AgentDefinition, store: SnapshotStore, *, git_sha: str = "unknown") -> tuple[str, bool]:
    """The LoggedModel id for this agent version, made if it does not exist: ``(model_id, created)``.

    Safe to repeat. Two processes racing can both create one; the duplicate is harmless, and the tag written last wins.
    """
    if definition.model_id:
        return definition.model_id, False
    name, version, workspace = definition.name, definition.version, definition.workspace
    model_id = store.find(workspace, name, version)
    created = model_id is None
    if model_id is None:
        model_id = store.create(
            workspace,
            name,
            version,
            snapshot_params(definition),
            {
                "agent": name,
                "agent_version": str(version),
                "spec_hash": spec_hash(definition),
                "git_sha": git_sha,
            },
        )
    store.record(workspace, name, version, model_id)
    return model_id, created


def link_trace(definition: AgentDefinition) -> None:
    """Mark the trace being recorded as made by this agent version; nothing happens when no trace is open."""
    if mlflow.get_current_active_span() is None:
        return
    metadata = {TraceMetadataKey.MODEL_ID: definition.model_id} if definition.model_id else {}
    mlflow.update_current_trace(
        tags={"agent": definition.name, "agent_version": str(definition.version)},
        metadata=metadata,
    )
