"""Tenant-scoped self-service evaluation dataset management over MLflow GenAI Datasets.

MLflow has no application-level authentication and stays internal behind the API.
Every operation here runs inside the authenticated tenant's own MLflow workspace
(via ``org_experiment`` / ``tenant_mlflow_workspace``), enforces size and row limits,
and keeps unreviewed/imported starter questions marked ``needs_review: true`` until
an organization administrator supplies or approves the expected answer.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import mlflow
from mlflow.exceptions import MlflowException
from mlflow.genai.datasets import EvaluationDataset, create_dataset, get_dataset, search_datasets

from ai_engineer_lab.core._types import is_real_number
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.datasets.loader import load_dataset_records, validate_dataset_version
from ai_engineer_lab.tracking.experiments import EXPERIMENT_EVAL_DATASETS, org_experiment
from ai_engineer_lab.tracking.workspaces import ensure_tenant_workspace

DATASET_NAME_PATTERN = r"^[a-z][a-z0-9_-]{1,62}$"
_NAME_RE = re.compile(DATASET_NAME_PATTERN)
RESERVED_DATASET_NAMES = frozenset({"qa-sync", "trace-sync", "policies", "onboarding", "options"})
REVIEW_QUEUE_NAME = "production-regression-queue"
MAX_IMPORT_BYTES = 1024 * 1024  # 1 MiB
MAX_IMPORT_ROWS = 500
MAX_TEXT_CHARS = 8000
MAX_DATASETS_LISTED = 200


class DatasetError(ValueError):
    """Client-visible dataset validation or lookup error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class DatasetRecordView:
    record_id: str
    question: str
    expected_answer: str
    needs_review: bool
    variables: dict[str, str]
    tags: dict[str, str]
    production_response: str | None = None
    judge_score: float | None = None
    judge_rationale: str | None = None
    source_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True)
class DatasetSummary:
    dataset_id: str
    name: str
    prompt_name: str | None
    purpose: str | None
    total_records: int
    reviewed_records: int
    pending_review: int
    tags: dict[str, str]


@dataclass(frozen=True)
class ParsedCase:
    question: str
    expected_answer: str
    needs_review: bool
    variables: dict[str, str]
    source_id: str | None = None


def validate_dataset_name(name: str) -> str:
    if not _NAME_RE.fullmatch(name) or name in RESERVED_DATASET_NAMES:
        raise DatasetError(
            422,
            "Dataset name must be 2-63 lowercase letters, digits, hyphens, or underscores, "
            "starting with a letter and not reserved.",
        )
    return name


def _clean_text(value: Any, *, field: str, required: bool = False) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise DatasetError(422, f"{field} must be text.")
    if required and not text:
        raise DatasetError(422, f"{field} must not be empty.")
    if len(text) > MAX_TEXT_CHARS:
        raise DatasetError(422, f"{field} must be at most {MAX_TEXT_CHARS} characters.")
    return text


def _clean_variables(raw: Any) -> dict[str, str]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise DatasetError(422, f"variables must be valid JSON: {exc}") from None
    if not isinstance(raw, dict):
        raise DatasetError(422, "variables must be an object of string keys and values.")
    cleaned: dict[str, str] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise DatasetError(422, "variable names must be non-empty strings.")
        cleaned[key.strip()] = _clean_text(str(val) if not isinstance(val, str) else val, field=f"variables.{key}")
    return cleaned


def _extract_record_variables(inputs: dict[str, Any]) -> dict[str, str]:
    reserved = {"question", "source_id", "trace_id", "category", "difficulty", "variables"}
    variables = {str(k): str(v) for k, v in inputs.items() if k not in reserved}
    if isinstance(inputs.get("variables"), dict):
        for k, v in inputs["variables"].items():
            variables[str(k)] = str(v)
    return variables


def _record_view(raw: dict[str, Any]) -> DatasetRecordView:
    raw_inputs = raw.get("inputs")
    inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
    raw_expectations = raw.get("expectations")
    expectations: dict[str, Any] = raw_expectations if isinstance(raw_expectations, dict) else {}
    raw_tags = raw.get("tags")
    tags = {str(k): str(v) for k, v in raw_tags.items()} if isinstance(raw_tags, dict) else {}
    question = str(inputs.get("question") or "")
    expected_answer = str(expectations.get("expected_answer") or expectations.get("expected_response") or "")
    needs_review = bool(expectations.get("needs_review") is True) or not expected_answer.strip()
    variables = _extract_record_variables(inputs)
    raw_score = expectations.get("judge_score")
    score = float(raw_score) if is_real_number(raw_score) and math.isfinite(raw_score) else None
    return DatasetRecordView(
        record_id=str(raw.get("dataset_record_id") or ""),
        question=question,
        expected_answer=expected_answer,
        needs_review=needs_review,
        variables=variables,
        tags=tags,
        production_response=(
            str(expectations["production_response"])
            if expectations.get("production_response") is not None
            else None
        ),
        judge_score=score,
        judge_rationale=(
            str(expectations["judge_rationale"])
            if expectations.get("judge_rationale") is not None
            else None
        ),
        source_id=str(inputs["source_id"]) if inputs.get("source_id") is not None else None,
        trace_id=str(inputs["trace_id"]) if inputs.get("trace_id") is not None else None,
    )


def _rows(dataset: EvaluationDataset) -> list[dict[str, Any]]:
    return dataset.to_df().to_dict("records")


def _summarize(dataset: EvaluationDataset) -> DatasetSummary:
    tags = {str(k): str(v) for k, v in (dataset.tags or {}).items()}
    rows = _rows(dataset)
    pending = 0
    reviewed = 0
    for row in rows:
        view = _record_view(row)
        if view.needs_review:
            pending += 1
        else:
            reviewed += 1
    return DatasetSummary(
        dataset_id=dataset.dataset_id,
        name=dataset.name,
        prompt_name=tags.get("prompt_name"),
        purpose=tags.get("purpose"),
        total_records=len(rows),
        reviewed_records=reviewed,
        pending_review=pending,
        tags=tags,
    )


def _to_mlflow_record(case: ParsedCase) -> dict[str, Any]:
    source_id = case.source_id or f"case-{uuid.uuid4().hex[:12]}"
    inputs: dict[str, Any] = {"question": case.question, "source_id": source_id}
    if case.variables:
        inputs["variables"] = dict(case.variables)
    expectations: dict[str, Any] = {"needs_review": case.needs_review}
    if case.expected_answer:
        expectations["expected_answer"] = case.expected_answer
    return {"inputs": inputs, "expectations": expectations}


def _open_dataset(name: str) -> EvaluationDataset:
    try:
        return get_dataset(name=name)
    except MlflowException as exc:
        if exc.error_code == "RESOURCE_DOES_NOT_EXIST":
            raise DatasetError(404, f"Dataset '{name}' was not found.") from None
        raise


@contextmanager
def _open_tenant_dataset(
    settings: Settings, tenant_id: str | None, name: str
) -> Iterator[EvaluationDataset]:
    with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_DATASETS):
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        yield _open_dataset(name)


_TRUE_FLAGS = frozenset({"1", "true", "yes"})
_FALSE_FLAGS = frozenset({"0", "false", "no"})


def _check_import_size(content: str) -> None:
    if len(content.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise DatasetError(422, f"Import exceeds {MAX_IMPORT_BYTES // 1024} KiB.")


def _build_parsed_case(
    *,
    label: str,
    raw_question: Any,
    raw_expected: Any,
    raw_needs_review: Any,
    raw_variables: Any,
    raw_source_id: Any,
    default_needs_review: bool,
    seen_source_ids: set[str],
    allow_str_flag: bool = False,
) -> ParsedCase:
    question = _clean_text(raw_question, field=f"{label} question", required=True)
    expected = _clean_text(raw_expected, field=f"{label} expected_answer")
    if isinstance(raw_needs_review, bool):
        needs_review = raw_needs_review
    elif allow_str_flag and isinstance(raw_needs_review, str) and raw_needs_review.strip():
        token = raw_needs_review.strip().lower()
        if token in _TRUE_FLAGS:
            needs_review = True
        elif token in _FALSE_FLAGS:
            needs_review = False
        else:
            raise DatasetError(
                422, f"{label}: needs_review must be true/false, yes/no, or 1/0 (got {raw_needs_review!r})."
            )
    else:
        needs_review = default_needs_review or not expected
    if not needs_review and not expected:
        raise DatasetError(422, f"{label}: expected_answer is required for reviewed cases.")
    variables = _clean_variables(raw_variables)
    source_id = _clean_text(raw_source_id, field=f"{label} source_id") or None
    if source_id is not None:
        if source_id in seen_source_ids:
            raise DatasetError(422, f"{label}: duplicate source_id {source_id!r} in import.")
        seen_source_ids.add(source_id)
    return ParsedCase(question, expected, needs_review, variables, source_id)


def parse_csv_cases(content: str, *, default_needs_review: bool = False) -> list[ParsedCase]:
    """Parse CSV text with columns ``question``, optional ``expected_answer``, ``variables``, ``needs_review``."""
    _check_import_size(content)
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames or "question" not in {f.strip() for f in reader.fieldnames if f}:
        raise DatasetError(422, "CSV must include a 'question' column header.")
    cases: list[ParsedCase] = []
    seen_source_ids: set[str] = set()
    for line_no, raw in enumerate(reader, start=2):
        if len(cases) >= MAX_IMPORT_ROWS:
            raise DatasetError(422, f"Import is limited to {MAX_IMPORT_ROWS} rows.")
        row = {str(k).strip(): v for k, v in raw.items() if k is not None}
        cases.append(
            _build_parsed_case(
                label=f"row {line_no}",
                raw_question=row.get("question"),
                raw_expected=row.get("expected_answer") or row.get("expected_response"),
                raw_needs_review=row.get("needs_review"),
                raw_variables=row.get("variables"),
                raw_source_id=row.get("source_id") or row.get("id"),
                default_needs_review=default_needs_review,
                seen_source_ids=seen_source_ids,
                allow_str_flag=True,
            )
        )
    if not cases:
        raise DatasetError(422, "CSV contained no evaluation cases.")
    return cases


def _parse_jsonl_line(
    stripped: str,
    line_no: int,
    *,
    default_needs_review: bool,
    seen_source_ids: set[str],
) -> ParsedCase:
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise DatasetError(422, f"line {line_no}: invalid JSON ({exc.msg}).") from None
    if not isinstance(obj, dict):
        raise DatasetError(422, f"line {line_no}: each line must be a JSON object.")
    raw_inputs = obj.get("inputs")
    inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else obj
    raw_expectations = obj.get("expectations")
    expectations: dict[str, Any] = raw_expectations if isinstance(raw_expectations, dict) else obj
    return _build_parsed_case(
        label=f"line {line_no}",
        raw_question=inputs.get("question"),
        raw_expected=expectations.get("expected_answer") or expectations.get("expected_response"),
        raw_needs_review=expectations.get("needs_review"),
        raw_variables=inputs.get("variables"),
        raw_source_id=inputs.get("source_id") or obj.get("id"),
        default_needs_review=default_needs_review,
        seen_source_ids=seen_source_ids,
    )


def parse_jsonl_cases(content: str, *, default_needs_review: bool = False) -> list[ParsedCase]:
    """Parse JSONL lines with ``question`` (or ``inputs.question``) and optional ``expected_answer``."""
    _check_import_size(content)
    cases: list[ParsedCase] = []
    seen_source_ids: set[str] = set()
    for line_no, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if len(cases) >= MAX_IMPORT_ROWS:
            raise DatasetError(422, f"Import is limited to {MAX_IMPORT_ROWS} rows.")
        cases.append(
            _parse_jsonl_line(
                stripped,
                line_no,
                default_needs_review=default_needs_review,
                seen_source_ids=seen_source_ids,
            )
        )
    if not cases:
        raise DatasetError(422, "JSONL contained no evaluation cases.")
    return cases


def ensure_eval_onboarding(
    settings: Settings,
    tenant_id: str | None,
    *,
    create_review_queue: bool = True,
) -> dict[str, Any]:
    """Idempotently prepare an organization's MLflow workspace and optional review queue."""
    workspace = ensure_tenant_workspace(settings, tenant_id) if tenant_id else "default"
    review_queue_id: str | None = None
    if create_review_queue:
        with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_DATASETS) as (_, experiment_id):
            try:
                queue = get_dataset(name=REVIEW_QUEUE_NAME)
            except MlflowException as exc:
                if exc.error_code != "RESOURCE_DOES_NOT_EXIST":
                    raise
                queue = create_dataset(
                    name=REVIEW_QUEUE_NAME,
                    experiment_id=experiment_id,
                    tags={"purpose": "production_regression_queue", "source": "onboarding"},
                )
            review_queue_id = queue.dataset_id
    return {
        "workspace": workspace,
        "review_queue_name": REVIEW_QUEUE_NAME if create_review_queue else None,
        "review_queue_id": review_queue_id,
    }


def list_tenant_datasets(settings: Settings, tenant_id: str | None) -> list[DatasetSummary]:
    with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_DATASETS) as (_, experiment_id):
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        found = search_datasets(experiment_ids=[experiment_id], max_results=MAX_DATASETS_LISTED)
        return sorted((_summarize(ds) for ds in found), key=lambda d: d.name)


def create_tenant_dataset(
    settings: Settings,
    tenant_id: str | None,
    *,
    name: str,
    prompt_name: str | None = None,
    purpose: str = "prompt_evaluation",
) -> DatasetSummary:
    validate_dataset_name(name)
    tags = {"purpose": purpose, "source": "tenant_self_service"}
    if prompt_name:
        tags["prompt_name"] = prompt_name
    with org_experiment(settings, tenant_id, EXPERIMENT_EVAL_DATASETS) as (_, experiment_id):
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
        try:
            get_dataset(name=name)
        except MlflowException as exc:
            if exc.error_code != "RESOURCE_DOES_NOT_EXIST":
                raise
        else:
            raise DatasetError(409, f"Dataset '{name}' already exists.")
        dataset = create_dataset(name=name, experiment_id=experiment_id, tags=tags)
        return _summarize(dataset)


def get_tenant_dataset(
    settings: Settings, tenant_id: str | None, name: str
) -> tuple[DatasetSummary, list[DatasetRecordView]]:
    with _open_tenant_dataset(settings, tenant_id, name) as dataset:
        summary = _summarize(dataset)
        records = [_record_view(row) for row in _rows(dataset)]
        return summary, records


def _find_record_by_inputs(
    dataset: EvaluationDataset, expected_inputs: dict[str, Any]
) -> DatasetRecordView | None:
    return next(
        (
            _record_view(r)
            for r in _rows(dataset)
            if dict(r.get("inputs") or {}) == expected_inputs
        ),
        None,
    )


def _replace_dataset_record(
    dataset: EvaluationDataset,
    replacing_record_id: str,
    existing: dict[str, Any],
    *,
    q: str,
    ans: str,
    needs_review: bool,
    vars_clean: dict[str, str],
) -> DatasetRecordView:
    old_inputs = dict(existing.get("inputs") or {})
    old_exp = dict(existing.get("expectations") or {})
    new_inputs = {**old_inputs, "question": q}
    if vars_clean:
        new_inputs["variables"] = vars_clean
    else:
        new_inputs.pop("variables", None)
    new_exp = {**old_exp, "needs_review": needs_review}
    if ans:
        new_exp["expected_answer"] = ans
    else:
        new_exp.pop("expected_answer", None)
        new_exp.pop("expected_response", None)
    payload = {"inputs": new_inputs, "expectations": new_exp}
    # Merge before deleting the replaced row so a failed write never drops the case.
    dataset.merge_records([payload])
    if new_inputs != old_inputs:
        dataset.delete_records([replacing_record_id])
    # Re-read to return the persisted record id.
    updated = _find_record_by_inputs(dataset, new_inputs)
    return updated or _record_view({**payload, "dataset_record_id": replacing_record_id})


def add_or_update_record(
    settings: Settings,
    tenant_id: str | None,
    name: str,
    *,
    question: str,
    expected_answer: str,
    needs_review: bool = False,
    variables: dict[str, str] | None = None,
    source_id: str | None = None,
    replacing_record_id: str | None = None,
) -> DatasetRecordView:
    q = _clean_text(question, field="question", required=True)
    ans = _clean_text(expected_answer, field="expected_answer", required=not needs_review)
    vars_clean = _clean_variables(variables)
    with _open_tenant_dataset(settings, tenant_id, name) as dataset:
        if replacing_record_id:
            existing = next(
                (
                    r
                    for r in _rows(dataset)
                    if str(r.get("dataset_record_id")) == replacing_record_id
                ),
                None,
            )
            if existing is None:
                raise DatasetError(404, "Evaluation case was not found.")
            return _replace_dataset_record(
                dataset,
                replacing_record_id,
                existing,
                q=q,
                ans=ans,
                needs_review=needs_review,
                vars_clean=vars_clean,
            )

        case = ParsedCase(q, ans, needs_review, vars_clean, source_id)
        payload = _to_mlflow_record(case)
        dataset.merge_records([payload])
        created = _find_record_by_inputs(dataset, payload["inputs"])
        return created or _record_view(payload)


def delete_record(
    settings: Settings, tenant_id: str | None, name: str, record_id: str
) -> None:
    with _open_tenant_dataset(settings, tenant_id, name) as dataset:
        existing = {str(r.get("dataset_record_id")) for r in _rows(dataset)}
        if record_id not in existing:
            raise DatasetError(404, "Evaluation case was not found.")
        dataset.delete_records([record_id])


def import_cases(
    settings: Settings,
    tenant_id: str | None,
    name: str,
    *,
    fmt: str,
    content: str,
    default_needs_review: bool = False,
) -> tuple[DatasetSummary, int]:
    if fmt == "csv":
        cases = parse_csv_cases(content, default_needs_review=default_needs_review)
    elif fmt == "jsonl":
        cases = parse_jsonl_cases(content, default_needs_review=default_needs_review)
    else:
        raise DatasetError(422, "format must be 'csv' or 'jsonl'.")
    with _open_tenant_dataset(settings, tenant_id, name) as dataset:
        dataset.merge_records([_to_mlflow_record(c) for c in cases])
        return _summarize(dataset), len(cases)


def import_starter_draft_questions(
    settings: Settings,
    tenant_id: str | None,
    name: str,
    *,
    dataset_version: str = "v3",
) -> tuple[DatasetSummary, int]:
    """Import ONLY questions from a packaged QA dataset as ``needs_review: true`` drafts.

    Deliberately does NOT copy platform expected answers into a tenant's reviewed dataset
    so tenants supply or verify their own business-specific ground truth.
    """
    try:
        validate_dataset_version(dataset_version)
    except ValueError as exc:
        raise DatasetError(422, str(exc)) from None
    try:
        _, records = load_dataset_records(dataset_version)
    except FileNotFoundError as exc:
        raise DatasetError(404, str(exc)) from exc
    if not records:
        raise DatasetError(422, f"Starter dataset '{dataset_version}' has no questions.")
    rows = [
        {
            "inputs": {
                "question": record.question,
                "source_id": f"starter-{dataset_version}-{record.id}",
                "category": record.category,
                "difficulty": record.difficulty,
            },
            "expectations": {
                "needs_review": True,
                "judge_rationale": (
                    "Starter question imported without a platform answer — "
                    "add your organization's expected answer and approve before using in evaluations."
                ),
            },
        }
        for record in records[:MAX_IMPORT_ROWS]
    ]
    with _open_tenant_dataset(settings, tenant_id, name) as dataset:
        dataset.merge_records(rows)
        return _summarize(dataset), len(rows)
