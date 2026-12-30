"""org_experiment: an organization's experiment, resolved inside its workspace."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import ai_engineer_lab.tracking.experiments as experiments
from ai_engineer_lab.tracking.experiments import (
    EXPERIMENT_CHAT,
    EXPERIMENT_INGESTION,
    EXPERIMENT_PROMPT_LAB,
    EXPERIMENT_RAG,
    org_experiment,
)
from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError

pytestmark = pytest.mark.unit

SETTINGS = SimpleNamespace(mlflow_tracking_uri="http://mlflow:5000")


@pytest.fixture
def calls(monkeypatch) -> list[str]:
    log: list[str] = []

    @contextmanager
    def fake_workspace(settings, tenant_id):
        log.append(f"enter {tenant_id}")
        try:
            yield "org-workspace"
        finally:
            log.append(f"exit {tenant_id}")

    def fake_experiment_id(name):
        log.append(f"resolve {name}")
        return "42"

    monkeypatch.setattr(experiments, "tenant_mlflow_workspace", fake_workspace)
    monkeypatch.setattr(experiments, "workspace_experiment_id", fake_experiment_id)
    monkeypatch.setattr(experiments.mlflow, "set_tracking_uri", lambda uri: log.append("uri"))
    return log


def test_names_are_fixed_and_prefixed() -> None:
    assert (EXPERIMENT_CHAT, EXPERIMENT_RAG, EXPERIMENT_INGESTION, EXPERIMENT_PROMPT_LAB) == (
        "experiment-chat",
        "experiment-rag",
        "experiment-ingestion",
        "experiment-prompt-lab",
    )


def test_the_experiment_is_resolved_inside_the_organizations_workspace(calls) -> None:
    with org_experiment(SETTINGS, "org_01ABC", EXPERIMENT_CHAT) as (workspace, experiment_id):
        assert (workspace, experiment_id) == ("org-workspace", "42")
        assert calls == ["enter org_01ABC", "resolve experiment-chat"]

    assert calls[-1] == "exit org_01ABC"  # the workspace is released when the block ends


def test_the_workspace_is_released_even_if_the_block_fails(calls) -> None:
    with pytest.raises(ValueError), org_experiment(SETTINGS, "org_01ABC", EXPERIMENT_RAG):
        raise ValueError("boom")

    assert calls[-1] == "exit org_01ABC"


def test_without_a_tenant_the_default_workspace_is_used(calls) -> None:
    with org_experiment(SETTINGS, None, EXPERIMENT_CHAT) as (workspace, experiment_id):
        assert (workspace, experiment_id) == (None, "42")

    assert calls == ["uri", "resolve experiment-chat"]  # no workspace was entered


def test_a_deleted_experiment_propagates_and_still_releases_the_workspace(
    monkeypatch, calls
) -> None:
    def deleted(name):
        raise ExperimentUnavailableError(f"experiment {name!r} exists but is deleted")

    monkeypatch.setattr(experiments, "workspace_experiment_id", deleted)

    with (
        pytest.raises(ExperimentUnavailableError, match="experiment-chat"),
        org_experiment(SETTINGS, "org_01ABC", EXPERIMENT_CHAT),
    ):
        pass

    assert calls == ["enter org_01ABC", "exit org_01ABC"]
