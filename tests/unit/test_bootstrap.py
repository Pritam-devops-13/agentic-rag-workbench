"""The bootstrap command: which steps ``all`` runs, and what a failing prompt-seeding step does."""

from __future__ import annotations

import sys

import pytest
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core.config import QADatasetSyncTarget, get_settings
from ai_engineer_lab.prompts import seeding
from ai_engineer_lab.prompts.seeding import SeedReport
from ai_engineer_lab.services import bootstrap


def run_main(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr(sys, "argv", ["bootstrap", *argv])
    bootstrap.main()


@pytest.fixture
def steps(monkeypatch) -> list[str]:
    called: list[str] = []
    monkeypatch.setattr(bootstrap, "initialize_database", lambda settings: called.append("database"))
    monkeypatch.setattr(bootstrap, "provision_gateway", lambda settings: called.append("gateway"))
    monkeypatch.setattr(bootstrap, "seed_prompts", lambda settings: called.append("prompts"))
    monkeypatch.setattr(bootstrap, "sync_qa_datasets", lambda settings: called.append("datasets"))
    return called


def test_all_runs_the_database_the_gateway_and_then_the_prompts(steps, monkeypatch) -> None:
    run_main(monkeypatch)

    assert steps == ["database", "gateway", "prompts", "datasets"]


@pytest.mark.parametrize("component", ["database", "gateway", "prompts", "datasets"])
def test_each_step_can_run_alone(steps, monkeypatch, component) -> None:
    run_main(monkeypatch, component)

    assert steps == [component]


def test_a_failing_step_ends_the_command_non_zero_with_its_reason_and_the_steps_after_it_do_not_run(steps, monkeypatch, capsys) -> None:
    def broken(settings):
        raise RuntimeError("Prompt registry seeding failed (MlflowException). Check that MLflow is reachable.")

    monkeypatch.setattr(bootstrap, "seed_prompts", broken)

    with pytest.raises(SystemExit) as caught:
        run_main(monkeypatch)

    assert caught.value.code == 1
    assert "Setup failed: Prompt registry seeding failed" in capsys.readouterr().err
    assert steps == ["database", "gateway"]


def test_seeding_reports_what_it_did(monkeypatch, capsys) -> None:
    seen: dict = {}

    def fake(settings, **kwargs):
        seen.update(kwargs)
        return SeedReport(registered=["a:v1", "b:v1"], skipped=["c:v1"], promoted=["agent_step"])

    monkeypatch.setattr(seeding, "seed_registry", fake)

    bootstrap.seed_prompts(get_settings())

    assert capsys.readouterr().out.strip() == "Prompt registry ready: 2 registered, 1 already there, 1 promoted by this release."
    assert seen["promote_on_release"] == seeding.promote_names(get_settings())


def test_a_seeding_failure_is_explained_without_the_upstream_text(monkeypatch) -> None:
    def fake(settings, **kwargs):
        raise MlflowException("secret upstream detail http://internal:5000")

    monkeypatch.setattr(seeding, "seed_registry", fake)

    with pytest.raises(RuntimeError) as caught:
        bootstrap.seed_prompts(get_settings())

    message = str(caught.value)
    assert "Prompt registry seeding failed (MlflowException)" in message and "workspace 'default'" in message
    assert "secret upstream detail" not in message and "internal:5000" not in message


def test_configured_qa_sync_targets_use_their_exact_workspace(monkeypatch):
    from types import SimpleNamespace

    from mlflow.utils.workspace_context import get_request_workspace

    from ai_engineer_lab.datasets import mlflow_eval_datasets

    config = get_settings().model_copy(update={
        "qa_dataset_sync_targets": [
            QADatasetSyncTarget(workspace="org-example", dataset_version="v3", dataset_name="refunds")
        ]
    })
    calls = []

    def sync(**kwargs):
        calls.append((get_request_workspace(), kwargs))
        return SimpleNamespace(name="refunds"), 3

    monkeypatch.setattr(mlflow_eval_datasets, "sync_qa_dataset", sync)
    bootstrap.sync_qa_datasets(config)
    assert calls == [("org-example", {"dataset_version": "v3", "prompt_name": "qa", "dataset_name": "refunds"})]
