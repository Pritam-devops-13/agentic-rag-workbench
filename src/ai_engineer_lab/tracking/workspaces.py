"""Map authenticated tenants to isolated MLflow workspaces."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext

import mlflow
from mlflow.exceptions import MlflowException
from mlflow.utils.workspace_context import (
    _WORKSPACE,
)  # the context variable the REST client reads first

from ai_engineer_lab.core.config import Settings

_known_workspaces: set[str] = set()
_workspace_lock = threading.Lock()
_experiment_lock = threading.Lock()
_WORKOS_ORGANIZATION_ID = re.compile(r"^org_[A-Za-z0-9]+$")


def tenant_workspace_name(tenant_id: str) -> str:
    """Normalize a WorkOS organization ID into an MLflow workspace name.

    WorkOS IDs use an underscore and uppercase payload (``org_01ABC...``),
    while MLflow workspace names are DNS-safe lowercase names. Replacing the
    separator and lowercasing keeps the workspace human-readable without
    changing the exact tenant ID used by the database authorization boundary.
    """
    if not _WORKOS_ORGANIZATION_ID.fullmatch(tenant_id):
        raise ValueError("tenant_id must be a WorkOS organization ID beginning with 'org_'")
    return tenant_id.replace("_", "-", 1).lower()


def ensure_tenant_workspace(settings: Settings, tenant_id: str) -> str:
    workspace = tenant_workspace_name(tenant_id)
    uri = settings.mlflow_tracking_uri
    cache_key = f"{uri.rstrip('/')}|{workspace}"
    mlflow.set_tracking_uri(uri)
    with _workspace_lock:
        if cache_key in _known_workspaces:
            return workspace
        existing = {item.name for item in mlflow.list_workspaces()}
        if workspace not in existing:
            try:
                mlflow.create_workspace(
                    workspace,
                    description=f"Application-managed workspace for WorkOS organization {tenant_id}",
                )
            except MlflowException as exc:
                # Another API worker may have created the same deterministic
                # tenant workspace after this worker listed the catalog.
                if exc.error_code != "RESOURCE_ALREADY_EXISTS":
                    raise
        _known_workspaces.add(cache_key)
    return workspace


@contextmanager
def tenant_mlflow_workspace(settings: Settings, tenant_id: str) -> Iterator[str]:
    """Select a tenant workspace for this execution context only, and restore it afterward.

    MLflow's own ``WorkspaceContext`` also writes the process-wide ``MLFLOW_WORKSPACE`` variable and
    restores a saved value on exit. When two requests overlap and finish in the opposite order, the
    process is left holding the earlier organization, and anything in it without a workspace of
    its own (``/health``, a background thread) then runs in that organization. Setting only the
    context variable, which MLflow's REST client reads first, keeps the choice inside the calling
    context: a thread started without a copy of it sees the default workspace, never another
    organization's.
    """
    workspace = ensure_tenant_workspace(settings, tenant_id)
    token = _WORKSPACE.set(workspace)
    try:
        yield workspace
    finally:
        _WORKSPACE.reset(token)


@contextmanager
def named_mlflow_workspace(name: str) -> Iterator[str]:
    """Select an MLflow workspace by its exact name, for this execution context only.

    For the platform's own workspace, which is not a WorkOS organization and so has no tenant ID to map from.
    Same context-variable-only rule as ``tenant_mlflow_workspace``.
    """
    token = _WORKSPACE.set(name)
    try:
        yield name
    finally:
        _WORKSPACE.reset(token)


def workspace_context(workspace: str | None) -> AbstractContextManager[str | None]:
    """Enter ``workspace`` when named, or stay in the current context's workspace when ``None``."""
    return named_mlflow_workspace(workspace) if workspace else nullcontext(None)


def tenant_context(settings: Settings, tenant_id: str | None) -> AbstractContextManager[str | None]:
    """Enter the organization's MLflow workspace when ``tenant_id`` is set, or stay in the current one when ``None``."""
    return tenant_mlflow_workspace(settings, tenant_id) if tenant_id else nullcontext(None)


class ExperimentUnavailableError(RuntimeError):
    """Raised when a required experiment is unavailable for logging (answered 503 by the API).

    Note: ``workspace_experiment_id()`` currently auto-restores deleted experiments (covered by
    ``tests/unit/test_gateway_support.py``); this exception remains the public API/job contract
    when a caller or future fail-closed policy refuses to log to a deleted experiment.
    """


def _is_deleted(experiment: object) -> bool:
    return getattr(experiment, "lifecycle_stage", "active") == "deleted"


def _restore_experiment(experiment_id: str) -> None:
    restore_fn = getattr(mlflow, "restore_experiment", None)
    if callable(restore_fn):
        restore_fn(experiment_id)
    else:
        mlflow.tracking.MlflowClient().restore_experiment(experiment_id)


def _active_experiment_id(experiment: object) -> str:
    experiment_id = str(experiment.experiment_id)  # type: ignore[attr-defined]
    if _is_deleted(experiment):
        _restore_experiment(experiment_id)
    return experiment_id


def workspace_experiment_id(name: str) -> str:
    """Get or create an experiment without mutating MLflow's global active experiment.

    If an experiment exists but is marked deleted, restores it so that logging can proceed.
    """
    with _experiment_lock:
        experiment = mlflow.get_experiment_by_name(name)
        if experiment is not None:
            return _active_experiment_id(experiment)
        try:
            return mlflow.create_experiment(name)
        except MlflowException as exc:
            # The lock above only serializes threads in this process. With more
            # than one API replica another process can create the same
            # experiment between our lookup and our create.
            if exc.error_code != "RESOURCE_ALREADY_EXISTS":
                raise
            created_elsewhere = mlflow.get_experiment_by_name(name)
            if created_elsewhere is None:
                raise
            return _active_experiment_id(created_elsewhere)


def find_experiment_id(name: str) -> str | None:
    """The id of an active experiment, or ``None`` if it is missing or deleted.

    For read paths (SLO reports): looking must not create an experiment as a side effect.
    """
    experiment = mlflow.get_experiment_by_name(name)
    if experiment is None or _is_deleted(experiment):
        return None
    return experiment.experiment_id
