from __future__ import annotations

import json
from types import SimpleNamespace

import mlflow
import pandas as pd
import pytest
from mlflow import MlflowClient
from mlflow.genai.datasets import create_dataset, get_dataset

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation import prompt_drift as drift
from ai_engineer_lab.prompts.admin import MlflowPromptWriter, PromptAdmin, PromptAdminError
from ai_engineer_lab.prompts.mlflow_backend import MlflowPromptStore, StoredPrompt

pytestmark = pytest.mark.unit


def settings(**overrides):
    return Settings(
        _env_file=None,
        llm_model="live-model",
        prompt_drift_judge_model="judge-model",
        prompt_drift_min_cases=2,
        prompt_promotion_datasets={"qa": "reviewed"},
        **overrides,
    )


def row(question, answer="reference", **inputs):
    return {"inputs": {"question": question, **inputs}, "expectations": {"expected_answer": answer}}


def snapshot(rows, config):
    dataset = SimpleNamespace(dataset_id="d-1", name="reviewed", to_df=lambda: pd.DataFrame(rows))
    return drift.snapshot_dataset(dataset, config)


def test_dataset_snapshot_is_order_independent_and_excludes_unreviewed_cases():
    config = settings()
    first, second = row("one"), row("two", context="document")
    unreviewed = {
        "inputs": {"question": "production question"},
        "expectations": {"needs_review": True},
    }
    a = snapshot([first, second, unreviewed, first], config)
    b = snapshot([second, first], config)
    assert a.digest == b.digest
    assert len(a.cases) == 2 and a.pending_review == 1
    assert snapshot([first, row("two", "changed", context="document")], config).digest != a.digest
    assert snapshot([first, row("two", context="different")], config).digest != a.digest
    assert snapshot([first, second, row("three")], config).digest != a.digest


def test_partial_qa_sync_cannot_evaluate_conflicting_file_cases():
    metadata = {"source_id": "q001", "category": "policy", "difficulty": "easy"}
    with pytest.raises(drift.DriftError, match="conflicting versions"):
        snapshot([row("Old question", **metadata), row("New question", **metadata)], settings())


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [row("duplicate"), row("duplicate")],
        [row("one"), row("two", "")],
        [row("one"), row("two", variables="invalid")],
        [row("one"), row("two", variables={"question": "different"})],
        [row("one"), {"inputs": {"question": "no answer"}, "expectations": {}}],
    ],
)
def test_invalid_or_insufficient_reviewed_dataset_fails(rows):
    with pytest.raises(drift.DriftError):
        snapshot(rows, settings())


def test_comparison_uses_only_identical_cases_and_reports_new_query_mix():
    config = settings()
    result = drift.compare_scores(
        {"a": 0.8, "b": 0.8, "new": 0.6}, {"a": 1, "b": 1, "old": 0}, config
    )
    assert result["status"] == "regression"
    assert result["mean_delta"] == pytest.approx(-0.2)
    assert result["paired_cases"] == 2
    assert result["added_cases"] == result["removed_cases"] == 1


def test_first_observation_and_insufficient_overlap_are_distinct():
    config = settings()
    current = {"a": 0.8, "b": 0.8}
    assert drift.compare_scores(current, None, config)["status"] == "baseline"
    assert drift.compare_scores(current, {"a": 0.8, "c": 0.8}, config)["status"] == "inconclusive"
    assert drift.compare_scores({"a": 0.2, "b": 0.2}, None, config)["status"] == "regression"


def test_pass_rate_drop_and_policy_boundary():
    config = settings().model_copy(update={"prompt_drift_max_drop": 0.1})
    # The average improves but one answer crosses below the pass line.
    assert (
        drift.compare_scores({"a": 1.0, "b": 0.4}, {"a": 0.6, "b": 0.6}, config)["status"]
        == "regression"
    )
    assert (
        drift.compare_scores({"a": 0.8, "b": 0.8}, {"a": 1.0, "b": 0.8}, config)["status"] == "pass"
    )


class Model:
    def __init__(self):
        self.calls = []
        self.scores = {"live": 5, "candidate": 5}
        self.bad_judge = False
        self.fail = False
        self.empty = False
        self.judge_identity = "judge-version-1"
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise TimeoutError("provider timed out")
        model = kwargs["model"]
        if model == "judge-model":
            answer = json.loads(kwargs["messages"][1]["content"])["answer"]
            content = (
                "invalid score"
                if self.bad_judge
                else f"SCORE: {self.scores[answer]}\nRATIONALE: grade"
            )
            actual_model = self.judge_identity
        else:
            content = (
                ""
                if self.empty
                else "candidate"
                if model == "new-model" or "candidate" in kwargs["messages"][0]["content"]
                else "live"
            )
            actual_model = model + "-resolved"
        return SimpleNamespace(
            model=actual_model,
            system_fingerprint="revision",
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")
            ],
            usage=SimpleNamespace(total_tokens=12),
        )


def test_model_and_judge_receive_the_rendered_case_and_reference():
    config = settings()
    case = snapshot([row("one"), row("two", variables={"context": "evidence"})], config).cases
    case = next(item for item in case if item.question == "two")
    prompt = StoredPrompt("v1", "", "Answer {{ question }} using {{ context }}")
    model = Model()
    result = drift.evaluate_case(model, "qa", prompt, "live-model", "judge-model", case)
    assert result["score"] == 1.0
    assert model.calls[0]["messages"][0]["content"] == "Answer two using evidence"
    assert json.loads(model.calls[1]["messages"][1]["content"])["reference"] == "reference"
    assert result["generation"]["model"] == "live-model-resolved"
    assert result["judge"]["model"] == "judge-version-1"
    model.bad_judge = True
    with pytest.raises(drift.DriftError, match="valid score"):
        drift.evaluate_case(model, "qa", prompt, "live-model", "judge-model", case)
    model.empty = True
    assert drift.evaluate_case(model, "qa", prompt, "live-model", "judge-model", case)["score"] == 0


@pytest.fixture
def local_registry(tmp_path, monkeypatch):
    """Real MLflow APIs, an isolated SQLite tracking store, and no real model calls."""
    previous_uri = mlflow.get_tracking_uri()
    monkeypatch.chdir(tmp_path)
    uri = f"sqlite:///{tmp_path / 'tracking.db'}"
    mlflow.set_tracking_uri(uri)
    config = settings(mlflow_tracking_uri=uri)
    try:
        client = MlflowClient(uri, uri)
        exp = client.create_experiment(
            "datasets", artifact_location=(tmp_path / "data-artifacts").as_uri()
        )
        dataset = create_dataset(name="reviewed", experiment_id=exp)
        dataset.merge_records([row("one"), row("two")])
        for text in ("live {{ question }}", "candidate {{ question }}", "another {{ question }}"):
            client.register_prompt(name="qa", template=text, tags={"kind": "template"})
        client.set_prompt_alias("qa", "production", 1)
        model = Model()
        monkeypatch.setattr(drift, "get_llm_client", lambda _: model)
        yield config, client, model
    finally:
        mlflow.set_tracking_uri(previous_uri)


def run(config, **kwargs):
    return drift.run_evaluation(
        config, workspace="default", name="qa", dataset_name="reviewed", **kwargs
    )


def test_candidate_run_is_a_real_promotion_gate_and_stale_results_are_refused(local_registry):
    config, client, model = local_registry
    store = MlflowPromptStore(config.mlflow_tracking_uri)
    admin = PromptAdmin(config, store, MlflowPromptWriter(config), lambda _: None)

    with pytest.raises(PromptAdminError, match="passing candidate"):
        admin.promote(None, "qa", 2)
    assert store.load("qa", None, "default").number == 1

    report = run(config, version=2)
    assert report["summary"]["status"] == "pass"
    assert report["summary"]["paired_cases"] == 2
    assert len(model.calls) == 8
    persisted = client.get_run(report["run_id"])
    assert persisted.info.status == "FINISHED"
    assert persisted.data.metrics["mean_score"] == 1
    assert persisted.data.tags["drift_prompt_version"] == "2"

    # A dataset edit invalidates the earlier result; the next run reads the new cases.
    get_dataset(name="reviewed").merge_records([row("three")])
    with pytest.raises(PromptAdminError, match="passing candidate"):
        admin.promote(None, "qa", 2)
    assert run(config, version=2)["summary"]["cases"] == 3
    # An alias move or a result from a different workspace changes the gate signature.
    client.set_prompt_alias("qa", "production", 3)
    with pytest.raises(PromptAdminError, match="passing candidate"):
        admin.promote(None, "qa", 2)
    client.set_prompt_alias("qa", "production", 1)
    with pytest.raises(drift.DriftError):
        drift.require_passing_evaluation(
            config, workspace="other-workspace", name="qa", version=2, store=store
        )
    # Another default model or policy cannot reuse this result.
    with pytest.raises(drift.DriftError):
        drift.require_passing_evaluation(
            config.model_copy(update={"llm_model": "other-model"}),
            workspace="default",
            name="qa",
            version=2,
            store=store,
        )
    assert admin.promote(None, "qa", 2).version == 2
    # A result for a different workspace or candidate cannot authorize this version.
    with pytest.raises(PromptAdminError):
        admin.promote(None, "qa", 3)
    assert store.load("qa", None, "default").number == 2


def test_regression_model_drift_and_failures_are_persisted_and_never_pass(local_registry):
    config, client, model = local_registry
    store = MlflowPromptStore(config.mlflow_tracking_uri)
    first = run(config)
    assert first["summary"]["status"] == "baseline"
    assert first["identity"]["candidate"]["version"] == 1
    # Registering v2 had no effect on the scheduled observation's live version.
    model.scores["candidate"] = 2
    candidate = run(config, version=2)
    assert candidate["summary"]["status"] == "regression"
    with pytest.raises(drift.DriftError):
        drift.require_passing_evaluation(
            config, workspace="default", name="qa", version=2, store=store
        )
    other_model = run(config, model="new-model")
    assert other_model["summary"]["status"] == "regression"
    assert other_model["identity"]["candidate"]["version"] == 1

    model.scores["live"] = 4
    get_dataset(name="reviewed").merge_records([row("new query")])
    observed = run(config)
    assert observed["previous_run_id"] == first["run_id"]
    assert observed["summary"]["status"] == "regression"
    assert observed["summary"]["paired_cases"] == 2
    assert observed["summary"]["added_cases"] == 1
    assert observed["summary"]["current_tokens"] == 72
    assert observed["previous_identity"]["dataset_digest"] == first["identity"]["dataset_digest"]

    model.judge_identity = "judge-version-2"
    assert run(config)["summary"]["status"] == "inconclusive"

    # An incomplete evaluation must not authorize promotion even if a prior
    # candidate evaluation with the same identity had passed.
    model.scores["candidate"] = 5
    assert run(config, version=2)["summary"]["status"] == "pass"
    model.bad_judge = True
    with pytest.raises(drift.DriftError, match="valid score"):
        run(config, version=2)
    with pytest.raises(drift.DriftError, match="passing candidate"):
        drift.require_passing_evaluation(
            config, workspace="default", name="qa", version=2, store=store
        )
    model.bad_judge = False

    model.fail = True
    with pytest.raises(TimeoutError):
        run(config, version=2)
    experiment = client.get_experiment_by_name(drift.EXPERIMENT)
    failed = client.search_runs([experiment.experiment_id], "attributes.status = 'FAILED'")
    assert len(failed) == 2 and all("drift_outcome" not in item.data.tags for item in failed)


def test_cli_reports_regressions_without_uploading_case_contents(tmp_path, monkeypatch):
    import sys

    from scripts import prompt_drift as cli

    report = tmp_path / "summary.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "prompt_drift",
            "--prompt",
            "qa",
            "--dataset",
            "reviewed",
            "--version",
            "2",
            "--report",
            str(report),
        ],
    )
    monkeypatch.setattr(cli, "get_settings", settings)

    def evaluated(config, **kwargs):
        assert kwargs["version"] == 2
        return {
            "run_id": "run",
            "identity": {},
            "summary": {"status": "regression"},
            "previous_run_id": None,
            "previous_identity": None,
            "pending_review": 0,
            "cases": [{"question": "private question"}],
            "current": {"answer": "private answer"},
        }

    monkeypatch.setattr(cli, "run_evaluation", evaluated)
    assert cli.main() == 1
    assert json.loads(report.read_text())["summary"]["status"] == "regression"
    assert "private" not in report.read_text()

    def unavailable(*args, **kwargs):
        raise RuntimeError("credential-like secret from upstream")

    monkeypatch.setattr(cli, "run_evaluation", unavailable)
    assert cli.main() == 2
    assert json.loads(report.read_text())["summary"]["status"] == "error"
    assert "secret" not in report.read_text()
