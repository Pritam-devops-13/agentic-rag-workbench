from __future__ import annotations

import pytest

from ai_engineer_lab.datasets.loader import load_combo, list_available_datasets, DatasetRecord


class TestLoadCombo:
    def test_load_valid_combo(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        assert combo.metadata.prompt_name == "qa"
        assert combo.metadata.dataset_version == "v1"
        assert len(combo.records) > 0

    def test_combo_has_metadata(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        meta = combo.metadata
        assert meta.prompt_name == "qa"
        assert meta.dataset_version == "v1"
        assert meta.num_records == 10
        assert "easy" in meta.difficulties
        assert "mlflow" in meta.categories

    def test_combo_metadata_to_dict(self) -> None:
        combo = load_combo(prompt_name="summarize", dataset_version="v1")
        meta_dict = combo.metadata.to_dict()
        assert meta_dict["prompt_name"] == "summarize"
        assert meta_dict["dataset_version"] == "v1"
        assert isinstance(meta_dict["categories"], dict)

    def test_combo_has_prompt_template(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        assert "question" in combo.prompt_template.variables

    def test_combo_records_are_dataset_record_objects(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        assert all(isinstance(r, DatasetRecord) for r in combo.records)
        assert combo.records[0].id
        assert combo.records[0].question
        assert combo.records[0].expected_answer

    def test_missing_prompt_raises_key_error(self) -> None:
        with pytest.raises(KeyError, match="Prompt"):
            load_combo(prompt_name="nonexistent_xyz", dataset_version="v1")

    def test_missing_dataset_raises_file_not_found(self) -> None:
        with pytest.raises(FileNotFoundError, match="Dataset"):
            load_combo(prompt_name="qa", dataset_version="v99")

    def test_combo_length(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        assert len(combo) == 10

    def test_filter_by_category(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        mlflow_records = combo.filter_by_category("mlflow")
        assert all(r.category == "mlflow" for r in mlflow_records)
        assert len(mlflow_records) == 5

    def test_filter_by_difficulty(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        easy_records = combo.filter_by_difficulty("easy")
        assert all(r.difficulty == "easy" for r in easy_records)
        assert len(easy_records) == 5

    def test_filter_by_nonexistent_category(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        records = combo.filter_by_category("nonexistent")
        assert len(records) == 0

    def test_combo_metadata_categories(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        cats = combo.metadata.categories
        assert cats.get("mlflow", 0) == 5
        assert cats.get("langgraph", 0) == 3
        assert cats.get("rag", 0) == 2

    def test_combo_metadata_difficulties(self) -> None:
        combo = load_combo(prompt_name="qa", dataset_version="v1")
        diffs = combo.metadata.difficulties
        assert diffs.get("easy", 0) == 5
        assert diffs.get("medium", 0) == 4
        assert diffs.get("hard", 0) == 1


class TestDatasetRecord:
    def test_from_dict(self) -> None:
        data = {
            "id": "q001",
            "version": "v1",
            "question": "What?",
            "expected_answer": "Answer",
            "category": "mlflow",
            "difficulty": "easy",
            "question_word_count": 1,
            "answer_word_count": 1,
        }
        record = DatasetRecord.from_dict(data)
        assert record.id == "q001"
        assert record.question == "What?"

    def test_from_dict_ignores_extra_fields(self) -> None:
        data = {
            "id": "q001",
            "version": "v1",
            "question": "What?",
            "expected_answer": "Answer",
            "category": "mlflow",
            "difficulty": "easy",
            "extra_field": "ignored",
        }
        record = DatasetRecord.from_dict(data)
        assert not hasattr(record, "extra_field")

    def test_record_frozen(self) -> None:
        record = DatasetRecord(
            id="q001", version="v1", question="Q", expected_answer="A",
            category="test", difficulty="easy"
        )
        with pytest.raises(AttributeError):
            record.id = "q002"


class TestListAvailableDatasets:
    def test_list_includes_v1_and_v2(self) -> None:
        versions = list_available_datasets()
        assert "v1" in versions
        assert "v2" in versions

    def test_list_returns_sorted(self) -> None:
        versions = list_available_datasets()
        assert versions == sorted(versions)
