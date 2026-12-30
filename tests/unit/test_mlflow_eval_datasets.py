from __future__ import annotations

import pandas as pd
import pytest
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST

from ai_engineer_lab.datasets.loader import DatasetPromptCombo, DatasetRecord
import ai_engineer_lab.datasets.mlflow_eval_datasets as module
from ai_engineer_lab.datasets.mlflow_eval_datasets import (
    build_review_rows,
    combo_records_to_rows,
    get_or_create_dataset,
    sync_production_failures,
    sync_qa_dataset,
)
from ai_engineer_lab.evaluation.judge import JudgeVerdict


class _FakeDataset:
    def __init__(self, name: str) -> None:
        self.name = name
        self.dataset_id = f"d-{name}"
        self.merged: list[dict] = []
        self.tags = {}

    def to_df(self):
        return pd.DataFrame(self.merged)

    def merge_records(self, records):
        self.merged.extend(records)
        return self


class TestGetOrCreateDataset:
    def test_lookup_failure_does_not_attempt_to_create_a_dataset(self, monkeypatch):
        def unavailable(name):
            raise module.MlflowException("tracking server unavailable")

        monkeypatch.setattr(module, "get_dataset", unavailable)
        monkeypatch.setattr(module, "create_dataset", lambda **kwargs: pytest.fail("unexpected create"))
        with pytest.raises(module.MlflowException, match="unavailable"):
            get_or_create_dataset("qa-v3", "exp")

    def test_returns_existing_dataset_without_creating(self, monkeypatch) -> None:
        existing = _FakeDataset("qa-v1")
        monkeypatch.setattr(module, "get_dataset", lambda name: existing)
        monkeypatch.setattr(
            module, "create_dataset", lambda **kw: pytest.fail("should not create when dataset exists")
        )

        result = get_or_create_dataset("qa-v1", "some-experiment")
        assert result is existing

    def test_creates_when_missing(self, monkeypatch) -> None:
        def fake_get_dataset(name):
            raise module.MlflowException(f"Dataset with name '{name}' not found.", error_code=RESOURCE_DOES_NOT_EXIST)

        created = _FakeDataset("qa-v2")
        monkeypatch.setattr(module, "get_dataset", fake_get_dataset)
        monkeypatch.setattr(module, "setup_experiment", lambda name: "exp-123")
        captured = {}

        def fake_create_dataset(**kwargs):
            captured.update(kwargs)
            return created

        monkeypatch.setattr(module, "create_dataset", fake_create_dataset)

        result = get_or_create_dataset("qa-v2", "some-experiment", tags={"a": "b"})
        assert result is created
        assert captured["name"] == "qa-v2"
        assert captured["experiment_id"] == "exp-123"
        assert captured["tags"] == {"a": "b"}

    def test_an_experiment_id_is_used_without_touching_the_active_experiment(
        self, monkeypatch
    ) -> None:
        def missing(name):
            raise module.MlflowException(f"Dataset with name '{name}' not found.", error_code=RESOURCE_DOES_NOT_EXIST)

        captured = {}
        monkeypatch.setattr(module, "get_dataset", missing)
        monkeypatch.setattr(
            module, "setup_experiment", lambda name: pytest.fail("set_experiment is process-wide")
        )
        monkeypatch.setattr(
            module, "create_dataset", lambda **kwargs: captured.update(kwargs) or _FakeDataset("d")
        )

        get_or_create_dataset("d", experiment_id="exp-org-9")

        assert captured["experiment_id"] == "exp-org-9"

    def test_a_name_or_an_id_is_required_to_create(self, monkeypatch) -> None:
        def missing(name):
            raise module.MlflowException("not found", error_code=RESOURCE_DOES_NOT_EXIST)

        monkeypatch.setattr(module, "get_dataset", missing)

        with pytest.raises(ValueError, match="experiment name or id"):
            get_or_create_dataset("d")


class TestComboRecordsToRows:
    def test_maps_fields_correctly(self) -> None:
        combo = DatasetPromptCombo(
            prompt_template="unused",
            records=[
                DatasetRecord(
                    id="q001", version="v1", question="What is MLflow?",
                    expected_answer="A platform.", category="mlflow", difficulty="easy",
                )
            ],
            metadata=None,
        )
        rows = combo_records_to_rows(combo)
        assert rows == [
            {
                "inputs": {
                    "question": "What is MLflow?",
                    "category": "mlflow",
                    "difficulty": "easy",
                    "source_id": "q001",
                },
                "expectations": {"expected_answer": "A platform."},
            }
        ]


class TestSyncQaDataset:
    def test_loads_combo_and_merges_rows(self, monkeypatch) -> None:
        combo = DatasetPromptCombo(
            prompt_template="unused",
            records=[
                DatasetRecord(
                    id="q001", version="v3", question="Q?", expected_answer="A.",
                    category="mlflow", difficulty="easy",
                )
            ],
            metadata=None,
        )
        monkeypatch.setattr(
            module, "load_dataset_records",
            lambda dataset_version: (None, combo.records) if dataset_version == "v3" else pytest.fail("wrong version"),
        )
        fake_dataset = _FakeDataset("qa-v3")
        monkeypatch.setattr(module, "get_or_create_dataset", lambda name, exp, tags=None, **kw: fake_dataset)

        result, record_count = sync_qa_dataset(dataset_version="v3")

        assert result is fake_dataset
        assert record_count == 1
        assert len(fake_dataset.merged) == 1
        assert fake_dataset.merged[0]["inputs"]["question"] == "Q?"

    def test_default_dataset_name_uses_version(self, monkeypatch) -> None:
        combo = DatasetPromptCombo(prompt_template="unused", records=[], metadata=None)
        monkeypatch.setattr(module, "load_dataset_records", lambda dataset_version: (None, combo.records))
        captured_name = {}

        def fake_get_or_create(name, exp, tags=None, **kw):
            captured_name["name"] = name
            return _FakeDataset(name)

        monkeypatch.setattr(module, "get_or_create_dataset", fake_get_or_create)

        sync_qa_dataset(dataset_version="v3")
        assert captured_name["name"] == "qa-v3"


class TestBuildReviewRows:
    def test_keeps_only_failing_verdicts(self, monkeypatch) -> None:
        samples = [
            {"sample_id": "t1", "question": "Q1", "response": "good answer"},
            {"sample_id": "t2", "question": "Q2", "response": "bad answer"},
        ]
        verdicts = {
            "Q1": JudgeVerdict(score=0.8, label="pass", rationale="Correct."),
            "Q2": JudgeVerdict(score=0.2, label="fail", rationale="Wrong."),
        }
        monkeypatch.setattr(module, "judge_response", lambda q, r, reference=None: verdicts[q])

        rows = build_review_rows(samples)

        assert len(rows) == 1
        assert rows[0]["inputs"] == {"question": "Q2", "trace_id": "t2"}
        assert rows[0]["expectations"] == {
            "needs_review": True,
            "production_response": "bad answer",
            "judge_score": 0.2,
            "judge_rationale": "Wrong.",
        }

    def test_no_failures_returns_empty(self, monkeypatch) -> None:
        samples = [{"sample_id": "t1", "question": "Q1", "response": "good"}]
        monkeypatch.setattr(
            module, "judge_response",
            lambda q, r, reference=None: JudgeVerdict(score=1.0, label="pass", rationale="Great."),
        )
        assert build_review_rows(samples) == []


class TestSyncProductionFailures:
    def test_merges_only_when_rows_exist(self, monkeypatch) -> None:
        monkeypatch.setattr(module, "sample_production_traces", lambda experiment_name, max_results: [])
        monkeypatch.setattr(module, "build_review_rows", lambda samples: [])
        fake_dataset = _FakeDataset("production-regression-queue")
        monkeypatch.setattr(module, "get_or_create_dataset", lambda name, exp, tags=None, **kw: fake_dataset)

        dataset, count = sync_production_failures(experiment_name="api-chat")

        assert dataset is fake_dataset
        assert count == 0
        assert fake_dataset.merged == []

    def test_merges_flagged_rows(self, monkeypatch) -> None:
        monkeypatch.setattr(module, "sample_production_traces", lambda experiment_name, max_results: ["sample"])
        flagged_rows = [{"inputs": {"question": "Q2", "trace_id": "t2"}, "expectations": {"needs_review": True}}]
        monkeypatch.setattr(module, "build_review_rows", lambda samples: flagged_rows)
        fake_dataset = _FakeDataset("production-regression-queue")
        monkeypatch.setattr(module, "get_or_create_dataset", lambda name, exp, tags=None, **kw: fake_dataset)

        dataset, count = sync_production_failures(experiment_name="api-chat")

        assert count == 1
        assert fake_dataset.merged == flagged_rows


def test_file_edits_replace_live_cases_and_preserve_manual_cases(tmp_path, monkeypatch):
    """Exercise MLflow's real input-hash upserts and deletion, including pre-change rows."""
    import mlflow
    from mlflow.genai.datasets import create_dataset, get_dataset
    from types import SimpleNamespace

    previous_uri = mlflow.get_tracking_uri()
    monkeypatch.chdir(tmp_path)
    uri = f"sqlite:///{tmp_path / 'tracking.db'}"
    mlflow.set_tracking_uri(uri)
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(mlflow_tracking_uri=uri))

    def record(case_id, question, answer, difficulty="easy"):
        return DatasetRecord(case_id, "v3", question, answer, "policy", difficulty)

    records = [
        record("q1", "Refund period?", "14 days"),
        record("q2", "Support hours?", "9–5"),
        record("q3", "Old policy?", "Old answer"),
    ]
    monkeypatch.setattr(
        module, "load_dataset_records", lambda version: (None, records)
    )
    try:
        experiment_id = mlflow.create_experiment("qa-seed", artifact_location=(tmp_path / "artifacts").as_uri())
        dataset = create_dataset(
            name="qa-v3",
            experiment_id=experiment_id,
            tags={"source": module._QA_SOURCE, "dataset_version": "v3"},
        )
        old_rows = combo_records_to_rows(DatasetPromptCombo("unused", records, None))
        dataset.merge_records(old_rows + [{
            "inputs": {"question": "Reviewed customer example"},
            "expectations": {"expected_answer": "Manual reference"},
        }])
        dataset_id = dataset.dataset_id
        # A question/metadata edit changes the MLflow input hash, an answer edit does not.
        records[:] = [
            record("q1", "Refund period?", "30 days"),
            record("q2", "When is support open?", "24/7", "medium"),
            record("q4", "New policy?", "New answer"),
        ]
        # Inserting the replacement succeeds, then removing the outdated record fails.
        # A repeat must reconcile the partial state without losing manual cases.
        def failed_delete(self, record_ids):
            raise RuntimeError("delete unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(type(dataset), "delete_records", failed_delete)
            with pytest.raises(RuntimeError, match="delete unavailable"):
                sync_qa_dataset("v3")
        assert len(get_dataset(name="qa-v3").to_df()) == 6
        for _ in range(2):
            synced, count = sync_qa_dataset("v3")
            assert synced.dataset_id == dataset_id
            assert count == 3
            live = get_dataset(name="qa-v3").to_df().to_dict("records")
            assert len(live) == 4
            by_id = {row["inputs"].get("source_id"): row for row in live}
            assert by_id["q1"]["expectations"]["expected_answer"] == "30 days"
            assert by_id["q2"]["inputs"]["question"] == "When is support open?"
            assert by_id["q2"]["expectations"]["expected_answer"] == "24/7"
            assert "q3" not in by_id
            assert by_id[None]["expectations"]["expected_answer"] == "Manual reference"

        records.append(record("q1", "Duplicate?", "Other"))
        with pytest.raises(ValueError, match="unique"):
            sync_qa_dataset("v3")
        assert len(get_dataset(name="qa-v3").to_df()) == 4
        records.pop()
        created, count = sync_qa_dataset("v3", dataset_name="new-dataset", experiment_id=experiment_id)
        assert count == 3 and len(created.to_df()) == 3
    finally:
        mlflow.set_tracking_uri(previous_uri)
