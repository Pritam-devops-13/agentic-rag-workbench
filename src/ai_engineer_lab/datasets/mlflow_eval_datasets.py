"""MLflow Evaluation Datasets and trace-to-dataset workflow.

``src/ai_engineer_lab/datasets/loader.py`` gives datasets reproducible lineage via a hand-rolled
``ComboMetadata`` dataclass, but that lineage only exists inside this
process — it isn't MLflow's own dataset construct, so nothing outside this
repo (the MLflow UI, ``mlflow.genai.evaluate``'s dataset tracking, another
script) can see it. This module bridges two things into MLflow's native
``mlflow.genai.datasets`` API instead:

  1. The local QA JSONL datasets get mirrored into a real MLflow Evaluation
     Dataset (``sync_qa_dataset``), so they carry an MLflow dataset_id,
     digest, and experiment linkage on top of the existing ComboMetadata.
  2. Production traces already logged by ``/chat`` and judged by
     ``src/ai_engineer_lab/evaluation/judge.py`` get pulled into a review-queue dataset
     (``sync_production_failures``) — only the ones the judge flagged as
     failing, since there's no ground-truth answer for a production
     question yet. This is a curation queue for a human to confirm/write
     the expected answer, not a golden dataset by itself.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import mlflow
from mlflow.exceptions import MlflowException
from mlflow.genai.datasets import EvaluationDataset, create_dataset, get_dataset

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.datasets.loader import DatasetPromptCombo, DatasetRecord, load_dataset_records
from ai_engineer_lab.evaluation.judge import judge_response, sample_production_traces
from ai_engineer_lab.tracking.mlflow_setup import setup_experiment

_QA_SOURCE = "src/ai_engineer_lab/datasets/loader.py"
_QA_VERSION_TAG = "qa.source_version"
_QA_INPUT_KEYS = {"question", "category", "difficulty", "source_id"}


def get_or_create_dataset(
    name: str,
    experiment_name: str | None = None,
    tags: dict[str, Any] | None = None,
    *,
    experiment_id: str | None = None,
) -> EvaluationDataset:
    """Fetch an MLflow Evaluation Dataset by name, creating it (and its
    backing experiment, if needed) the first time it's asked for.

    Sets the tracking URI unconditionally before the lookup — unlike
    ``setup_experiment`` (only reached on the create path), this runs on
    every call, so a fresh process hitting an already-existing dataset
    still queries the right backend instead of MLflow's local-file default.

    A server serving several organizations passes ``experiment_id`` (resolved inside the
    organization's workspace) instead of a name, so the process-wide active experiment is never
    touched; the lookup by dataset name is then also scoped to that workspace.
    """
    mlflow.set_tracking_uri(get_settings().mlflow_tracking_uri)
    try:
        return get_dataset(name=name)
    except MlflowException as exc:
        if exc.error_code != "RESOURCE_DOES_NOT_EXIST":
            raise
        if experiment_id is None:
            if experiment_name is None:
                raise ValueError("an experiment name or id is required") from None
            experiment_id = setup_experiment(experiment_name)
        try:
            return create_dataset(name=name, experiment_id=experiment_id, tags=tags or {})
        except MlflowException as create_exc:
            if create_exc.error_code != "RESOURCE_ALREADY_EXISTS":
                raise
            return get_dataset(name=name)


def _dataset_rows(dataset: EvaluationDataset) -> list[dict[str, Any]]:
    return dataset.to_df().to_dict("records")


# ── local QA dataset → MLflow dataset ───────────────────────────────────────

def combo_records_to_rows(combo: DatasetPromptCombo) -> list[dict[str, Any]]:
    return _qa_records_to_rows(combo.records)


def _qa_records_to_rows(records: list[DatasetRecord]) -> list[dict[str, Any]]:
    """Convert local ``DatasetRecord`` objects into MLflow Evaluation Dataset rows."""
    return [
        {
            "inputs": {
                "question": record.question,
                "category": record.category,
                "difficulty": record.difficulty,
                "source_id": record.id,
            },
            "expectations": {"expected_answer": record.expected_answer},
        }
        for record in records
    ]


def _index_desired_qa_rows(
    rows: list[dict[str, Any]], dataset_version: str
) -> dict[str, dict[str, Any]]:
    desired: dict[str, dict[str, Any]] = {}
    for row in rows:
        inputs = row["inputs"]
        source_id = inputs["source_id"]
        if not isinstance(source_id, str) or not source_id.strip() or source_id in desired:
            raise ValueError("QA dataset must contain unique, nonempty case IDs.")
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (inputs["question"], row["expectations"]["expected_answer"])
        ):
            raise ValueError("Every QA case needs a nonempty question and expected answer.")
        desired[source_id] = row
        row["tags"] = {_QA_VERSION_TAG: dataset_version}
        row["expectations"]["needs_review"] = False
    return desired


def _check_no_qa_id_conflicts(
    existing_rows: list[dict[str, Any]],
    desired: dict[str, dict[str, Any]],
    dataset_version: str,
) -> None:
    for record in existing_rows:
        owner = (record.get("tags") or {}).get(_QA_VERSION_TAG)
        if (
            owner is not None
            and owner != dataset_version
            and record["inputs"].get("source_id") in desired
        ):
            raise ValueError(
                "A QA case ID belongs to a different dataset file. Use a separate MLflow dataset."
            )


def _is_owned_qa_record(
    record: dict[str, Any],
    *,
    dataset_version: str,
    legacy_source: bool,
    desired: dict[str, dict[str, Any]],
) -> bool:
    inputs = record["inputs"]
    owner = (record.get("tags") or {}).get(_QA_VERSION_TAG)
    if owner is not None:
        return owner == dataset_version
    # Older syncs didn't tag records. Recognize their exact input format
    # and IDs, including retired IDs in a dataset created by that sync.
    return set(inputs) == _QA_INPUT_KEYS and (
        legacy_source or inputs["source_id"] in desired
    )


def _retire_obsolete_qa_records(
    dataset: EvaluationDataset,
    post_merge: list[dict[str, Any]],
    *,
    is_owned: Callable[[dict[str, Any]], bool],
    desired: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    obsolete = []
    for record in post_merge:
        if not is_owned(record):
            continue
        replacement = desired.get(record["inputs"]["source_id"])
        if replacement is None or record["inputs"] != replacement["inputs"]:
            obsolete.append(record["dataset_record_id"])
    if not obsolete:
        return post_merge
    dataset.delete_records(obsolete)
    return _dataset_rows(dataset)


def _verify_qa_convergence(
    final_rows: list[dict[str, Any]],
    *,
    is_owned: Callable[[dict[str, Any]], bool],
    desired: dict[str, dict[str, Any]],
) -> None:
    persisted = [record for record in final_rows if is_owned(record)]
    if len(persisted) != len(desired) or any(
        (target := desired.get(record["inputs"]["source_id"])) is None
        or record["inputs"] != target["inputs"]
        or record["expectations"].get("expected_answer") != target["expectations"]["expected_answer"]
        or record["expectations"].get("needs_review") is not False
        for record in persisted
    ):
        raise RuntimeError("QA dataset reconciliation did not converge. Retry the sync.")


def sync_qa_dataset(
    dataset_version: str,
    prompt_name: str = "qa",
    dataset_name: str | None = None,
    experiment_name: str = "qa-eval-datasets",
    experiment_id: str | None = None,
) -> tuple[EvaluationDataset, int]:
    """Reconcile file-owned QA cases by stable source ID, preserving independently added cases."""
    _, records = load_dataset_records(dataset_version)
    rows = _qa_records_to_rows(records)
    desired = _index_desired_qa_rows(rows, dataset_version)

    name = dataset_name or f"qa-{dataset_version}"
    dataset = get_or_create_dataset(
        name,
        experiment_name,
        tags={
            "source": _QA_SOURCE,
            "dataset_version": dataset_version,
            "prompt_name": prompt_name,
        },
        experiment_id=experiment_id,
    )
    if not rows:
        return dataset, 0

    _check_no_qa_id_conflicts(_dataset_rows(dataset), desired, dataset_version)

    # MLflow upserts by the hash of all inputs. An answer-only edit replaces
    # its expectation, but an input edit creates a second record. Merge the
    # desired rows before retiring obsolete ones so a failed write is retryable.
    dataset.merge_records(rows)
    dataset_tags = dataset.tags or {}
    legacy_source = (
        dataset_tags.get("source") == _QA_SOURCE
        and dataset_tags.get("dataset_version") == dataset_version
    )

    def owned_record(record: dict[str, Any]) -> bool:
        return _is_owned_qa_record(
            record,
            dataset_version=dataset_version,
            legacy_source=legacy_source,
            desired=desired,
        )

    final_rows = _retire_obsolete_qa_records(
        dataset,
        _dataset_rows(dataset),
        is_owned=owned_record,
        desired=desired,
    )
    # Confirm the live records, including retries after a partial failure.
    _verify_qa_convergence(final_rows, is_owned=owned_record, desired=desired)
    return dataset, len(rows)


# ── production traces → regression review queue ────────────────────────────

def build_review_rows(samples: list[dict]) -> list[dict[str, Any]]:
    """Judge each sampled production trace and keep only the ones the judge
    flagged as failing. No ground-truth answer exists for these yet — a
    human still has to confirm or write the expected answer before they
    become golden data, so ``expectations`` marks them for review instead of
    guessing at a correct answer."""
    rows = []
    for sample in samples:
        verdict = judge_response(sample["question"], sample["response"])
        if verdict.label != "fail":
            continue
        rows.append(
            {
                "inputs": {"question": sample["question"], "trace_id": sample["sample_id"]},
                "expectations": {
                    "needs_review": True,
                    "production_response": sample["response"],
                    "judge_score": verdict.score,
                    "judge_rationale": verdict.rationale,
                },
            }
        )
    return rows


def sync_production_failures(
    experiment_name: str,
    dataset_name: str = "production-regression-queue",
    max_results: int = 500,
) -> tuple[EvaluationDataset, int]:
    """Pull recent production traces from ``experiment_name``, judge them,
    and merge the ones that failed into a review-queue dataset so each
    production failure becomes a curatable row instead of disappearing after
    one judge run."""
    samples = sample_production_traces(experiment_name, max_results=max_results)
    rows = build_review_rows(samples)

    dataset = get_or_create_dataset(
        dataset_name,
        experiment_name,
        tags={
            "source": "src/ai_engineer_lab/evaluation/judge.py:sample_production_traces",
            "purpose": "production_regression_queue",
        },
    )
    if rows:
        dataset.merge_records(rows)
    return dataset, len(rows)
