"""Experiment names, and where an organization's runs and traces are recorded.

Organizations are separated by MLflow *workspace* (one per WorkOS organization, see
``workspaces.py``). Inside a workspace there is one experiment per purpose, with the same fixed
names in every workspace, so an organization's chats, RAG queries and ingestion runs can each be
compared and charted on their own. The server chooses the names; a client never does.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import mlflow

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.tracking.workspaces import tenant_mlflow_workspace, workspace_experiment_id

EXPERIMENT_CHAT = "experiment-chat"
EXPERIMENT_RAG = "experiment-rag"
EXPERIMENT_INGESTION = "experiment-ingestion"
EXPERIMENT_PROMPT_LAB = "experiment-prompt-lab"
EXPERIMENT_EVAL_SCORERS = "experiment-eval-scorers"
EXPERIMENT_EVAL_JUDGE = "experiment-eval-judge"
EXPERIMENT_EVAL_RETRIEVAL = "experiment-eval-retrieval"
EXPERIMENT_EVAL_DATASETS = "experiment-eval-datasets"
EXPERIMENT_AGENT = "experiment-agent"
EXPERIMENT_EVAL_AGENTS = "experiment-eval-agents"


@contextmanager
def org_experiment(
    settings: Settings, tenant_id: str | None, name: str
) -> Iterator[tuple[str | None, str]]:
    """Yield ``(workspace, experiment_id)`` for an organization's experiment.

    ``tenant_id`` is ``None`` only when authentication is off (local development): the default
    workspace is used then. Propagates ``ExperimentUnavailableError`` when raised by the lookup.

    Keep the block short and synchronous, and never ``yield`` to a framework inside it. MLflow
    holds the workspace in a context variable *and* the process-wide ``MLFLOW_WORKSPACE``
    variable, and Starlette runs each step of a sync generator on a different worker thread with
    a copied context. A workspace held open across a streamed response is therefore lost
    between steps and leaks into whatever else the process does meanwhile.
    """
    if tenant_id is None:
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        yield None, workspace_experiment_id(name)
        return
    with tenant_mlflow_workspace(settings, tenant_id) as workspace:
        yield workspace, workspace_experiment_id(name)
