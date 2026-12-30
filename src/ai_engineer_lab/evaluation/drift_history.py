"""Read-only MLflow evaluation metrics for the platform supervisor console.

Enforces the ``PlatformAction.OBSERVABILITY_READ`` privacy boundary from
``authz/platform.py``: **never prompts, answers, rationales, traces, or documents**.

* ``experiment-prompt-drift`` returns run metadata, aggregate metrics, and numeric-only
  per-case score diffs (``case_id``, ``match``, ``current_score``, ``baseline_score``,
  ``delta``) without reading or exposing question/answer/rationale text.
* ``experiment-eval-agents``, ``experiment-eval-judge``, ``experiment-eval-scorers``,
  and ``experiment-eval-retrieval`` read **only** allow-listed numeric MLflow metrics,
  params, and non-content tags — never artifacts, traces, or free-text fields.
"""

from __future__ import annotations

import json
import math
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from mlflow import MlflowClient
from mlflow.entities import Run
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core._types import is_real_int, is_real_number
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation.prompt_drift import EXPERIMENT, REPORT_ARTIFACT
from ai_engineer_lab.tracking.experiments import (
    EXPERIMENT_EVAL_AGENTS,
    EXPERIMENT_EVAL_JUDGE,
    EXPERIMENT_EVAL_RETRIEVAL,
    EXPERIMENT_EVAL_SCORERS,
)
from ai_engineer_lab.tracking.workspaces import named_mlflow_workspace, tenant_workspace_name

PLATFORM_ORG_SENTINEL = "platform"
RUN_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
_RUN_ID_RE = re.compile(RUN_ID_PATTERN)
MAX_RUNS_LIMIT = 200
MAX_FETCH_RUNS = 500
MAX_REPORT_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_METRICS_PER_RUN = 60

OrgEvalKind = Literal["agents", "judge", "scorers", "retrieval"]
EVAL_EXPERIMENT_BY_KIND: dict[str, str] = {
    "agents": EXPERIMENT_EVAL_AGENTS,
    "judge": EXPERIMENT_EVAL_JUDGE,
    "scorers": EXPERIMENT_EVAL_SCORERS,
    "retrieval": EXPERIMENT_EVAL_RETRIEVAL,
}

_AGENT_SIDES = ("candidate", "baseline")
_AGENT_SIDE_METRICS = ("n", "scored", "failures", "mean_score", "pass_rate", "mean_tokens", "mean_steps")
_AGENT_ALLOWED_METRICS = frozenset(
    {
        *(f"{side}.{key}" for side in _AGENT_SIDES for key in _AGENT_SIDE_METRICS),
        "delta",
        "wins",
        "losses",
        "ties",
    }
)
_AGENT_ALLOWED_PARAMS = frozenset({"agent", "version", "questions"})
_AGENT_ALLOWED_TAGS = frozenset({"eval.kind", "eval.baseline", "async_job_id", "model", "workspace"})

_JUDGE_CORE_METRICS = ("mean_score", "pass_rate", "sample_count")
_JUDGE_BREAKDOWN_METRIC_RE = re.compile(r"^(mean_score|sample_count)\.[A-Za-z0-9_.:-]{1,80}$")
_JUDGE_PROMPT_TAG_RE = re.compile(r"^prompt\.[a-z][a-z0-9_-]{1,62}$")
_VERSION_LIST_RE = re.compile(r"^v\d+(?:,v\d+)*$")

_SCORER_METRIC_RE = re.compile(r"^[A-Za-z0-9_./-]{1,80}$")
_RETRIEVAL_ALLOWED_METRICS = frozenset({"precision", "recall", "mrr", "ndcg", "hit_rate"})
_RETRIEVAL_ALLOWED_PARAMS = frozenset({"k", "limit", "query_count"})
_SAFE_META_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:/,\- ]{1,128}$")


class DriftHistoryError(RuntimeError):
    """Client-safe error raised while reading prompt drift or evaluation history."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def resolve_drift_workspace(settings: Settings, org_id: str) -> str:
    """Map an API ``org_id`` to its MLflow workspace, rejecting arbitrary names."""
    if org_id == PLATFORM_ORG_SENTINEL:
        return settings.prompt_platform_workspace
    try:
        return tenant_workspace_name(org_id)
    except ValueError:
        raise DriftHistoryError(
            422, "Organization ID must be 'platform' or a valid WorkOS ID beginning with 'org_'."
        ) from None


def _validate_run_id(run_id: str) -> str:
    if not _RUN_ID_RE.fullmatch(run_id):
        raise DriftHistoryError(422, "Invalid MLflow run ID.")
    return run_id


def _finite_float(value: Any) -> float | None:
    if not is_real_number(value):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _safe_int(value: Any) -> int | None:
    if is_real_int(value):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped in {"", "None", "null"}:
            return None
        if stripped.isdigit():
            return int(stripped)
    return None


def _safe_meta(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or stripped in {"None", "null"}:
        return None
    if not _SAFE_META_VALUE_RE.fullmatch(stripped):
        return None
    return stripped


def _iso_from_ms(ms: Any) -> str | None:
    if not is_real_number(ms) or not math.isfinite(ms):
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


@dataclass(frozen=True)
class DriftRunSummary:
    run_id: str
    run_name: str | None
    status: str
    start_time: str | None
    end_time: str | None
    mode: str | None
    outcome: str | None
    prompt_name: str | None
    prompt_version: int | None
    baseline_version: int | None
    model: str | None
    baseline_model: str | None
    judge_model: str | None
    dataset_name: str | None
    dataset_id: str | None
    dataset_digest: str | None
    git_sha: str | None
    drift_series: str | None
    mean_score: float | None
    pass_rate: float | None
    mean_delta: float | None
    pass_rate_delta: float | None
    cases: int | None
    paired_cases: int | None
    added_cases: int | None
    removed_cases: int | None
    current_tokens: int | None
    baseline_tokens: int | None


@dataclass(frozen=True)
class DriftRunList:
    org_id: str
    workspace: str
    experiment_state: str  # "active" | "missing" | "deleted"
    runs: list[DriftRunSummary]
    prompts: list[str]
    datasets: list[str]
    mixed_datasets: bool
    mixed_models: bool
    truncated: bool


@dataclass(frozen=True)
class DriftCaseComparison:
    """Numeric-only per-case diff; content (question/answer/rationale) is withheld by platform policy."""

    case_id: str
    match: str  # "paired" | "current_only" | "baseline_only"
    current_score: float | None
    baseline_score: float | None
    delta: float | None


@dataclass(frozen=True)
class DriftRunReport:
    org_id: str
    workspace: str
    run: DriftRunSummary
    previous_run_id: str | None
    pending_review: int | None
    reasons: list[str]
    resolved_models: list[str]
    resolved_judge_models: list[str]
    cases: list[DriftCaseComparison]


@dataclass(frozen=True)
class OrgEvalRunSummary:
    """Privacy-safe aggregate run metrics for agents, judge, scorers, or retrieval experiments."""

    run_id: str
    run_name: str | None
    kind: str
    status: str
    start_time: str | None
    end_time: str | None
    subject: str | None
    version: int | None
    baseline_version: int | None
    primary_metric_name: str | None
    primary_metric_value: float | None
    delta: float | None
    incomplete: bool
    metrics: dict[str, float]
    params: dict[str, str]
    tags: dict[str, str]
    warnings: list[str]
    metrics_truncated: bool


@dataclass(frozen=True)
class OrgEvalRunList:
    org_id: str
    workspace: str
    kind: str
    experiment_name: str
    experiment_state: str  # "active" | "missing" | "deleted"
    runs: list[OrgEvalRunSummary]
    subjects: list[str]
    mixed_subjects: bool
    truncated: bool


def _run_summary(run: Run) -> DriftRunSummary:
    tags = run.data.tags or {}
    metrics = run.data.metrics or {}
    return DriftRunSummary(
        run_id=run.info.run_id,
        run_name=_safe_meta(tags.get("mlflow.runName")) or _safe_meta(getattr(run.info, "run_name", None)),
        status=str(run.info.status or "UNKNOWN"),
        start_time=_iso_from_ms(run.info.start_time),
        end_time=_iso_from_ms(run.info.end_time),
        mode=_safe_meta(tags.get("drift_mode")),
        outcome=_safe_meta(tags.get("drift_outcome")),
        prompt_name=_safe_meta(tags.get("drift_prompt")),
        prompt_version=_safe_int(tags.get("drift_prompt_version")),
        baseline_version=_safe_int(tags.get("drift_baseline_version")),
        model=_safe_meta(tags.get("drift_model")),
        baseline_model=_safe_meta(tags.get("drift_baseline_model")),
        judge_model=_safe_meta(tags.get("drift_judge_model")),
        dataset_name=_safe_meta(tags.get("drift_dataset")),
        dataset_id=_safe_meta(tags.get("drift_dataset_id")),
        dataset_digest=_safe_meta(tags.get("drift_dataset_digest")),
        git_sha=_safe_meta(tags.get("git_sha")),
        drift_series=_safe_meta(tags.get("drift_series")),
        mean_score=_finite_float(metrics.get("mean_score")),
        pass_rate=_finite_float(metrics.get("pass_rate")),
        mean_delta=_finite_float(metrics.get("mean_delta")),
        pass_rate_delta=_finite_float(metrics.get("pass_rate_delta")),
        cases=_safe_int(metrics.get("cases")),
        paired_cases=_safe_int(metrics.get("paired_cases")),
        added_cases=_safe_int(metrics.get("added_cases")),
        removed_cases=_safe_int(metrics.get("removed_cases")),
        current_tokens=_safe_int(metrics.get("current_tokens")),
        baseline_tokens=_safe_int(metrics.get("baseline_tokens")),
    )


def _get_experiment(client: MlflowClient, name: str) -> tuple[str, Any | None]:
    try:
        exp = client.get_experiment_by_name(name)
    except MlflowException as exc:
        if exc.error_code == "RESOURCE_DOES_NOT_EXIST":
            return "missing", None
        raise
    if exp is None:
        return "missing", None
    if getattr(exp, "lifecycle_stage", "active") != "active":
        return "deleted", exp
    return "active", exp


def _list_experiment_runs(
    settings: Settings,
    workspace: str,
    experiment_name: str,
    *,
    fetch_limit: int,
) -> tuple[str, list[Run]]:
    with named_mlflow_workspace(workspace):
        client = MlflowClient(tracking_uri=settings.mlflow_tracking_uri)
        state, exp = _get_experiment(client, experiment_name)
        if state != "active" or exp is None:
            return state, []
        raw_runs = client.search_runs(
            [exp.experiment_id],
            order_by=["attributes.start_time DESC"],
            max_results=fetch_limit,
        )
        return "active", list(raw_runs)


def _filter_allowed_metrics(
    raw_metrics: dict[str, Any], allowed: Callable[[str], bool]
) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw_metrics.items():
        if allowed(k) and (fv := _finite_float(v)) is not None:
            out[k] = fv
    return out


def _filter_allowed_meta(
    raw: dict[str, Any], allowed_keys: frozenset[str] | tuple[str, ...]
) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in allowed_keys:
        if (sv := _safe_meta(raw.get(k))) is not None:
            out[k] = sv
    return out


def _matches_drift_filters(
    item: DriftRunSummary,
    *,
    prompt_name: str | None,
    mode: str | None,
    outcome: str | None,
    dataset_name: str | None,
) -> bool:
    if prompt_name is not None and item.prompt_name != prompt_name:
        return False
    if mode is not None and item.mode != mode:
        return False
    if outcome is not None and item.outcome != outcome:
        return False
    return dataset_name is None or item.dataset_name == dataset_name


def _build_drift_run_list(
    org_id: str,
    workspace: str,
    raw_runs: list[Run],
    *,
    prompt_name: str | None,
    mode: str | None,
    outcome: str | None,
    dataset_name: str | None,
    bounded: int,
    fetch_limit: int,
) -> DriftRunList:
    all_summaries = [_run_summary(run) for run in raw_runs]
    prompts = sorted({r.prompt_name for r in all_summaries if r.prompt_name})
    datasets = sorted({r.dataset_name for r in all_summaries if r.dataset_name})

    filtered: list[DriftRunSummary] = []
    for item in all_summaries:
        if not _matches_drift_filters(
            item,
            prompt_name=prompt_name,
            mode=mode,
            outcome=outcome,
            dataset_name=dataset_name,
        ):
            continue
        filtered.append(item)
        if len(filtered) >= bounded:
            break

    dataset_ids = {r.dataset_id for r in filtered if r.dataset_id}
    models = {(r.model, r.baseline_model, r.judge_model) for r in filtered if r.model or r.baseline_model}
    return DriftRunList(
        org_id=org_id,
        workspace=workspace,
        experiment_state="active",
        runs=filtered,
        prompts=prompts,
        datasets=datasets,
        mixed_datasets=len(dataset_ids) > 1,
        mixed_models=len(models) > 1,
        truncated=len(raw_runs) >= fetch_limit,
    )


def list_drift_runs(
    settings: Settings,
    org_id: str,
    *,
    prompt_name: str | None = None,
    mode: str | None = None,
    outcome: str | None = None,
    dataset_name: str | None = None,
    limit: int = 50,
) -> DriftRunList:
    """List recent prompt-drift MLflow runs for one organization (or ``platform``)."""
    workspace = resolve_drift_workspace(settings, org_id)
    bounded = max(1, min(limit, MAX_RUNS_LIMIT))
    has_filters = any(v is not None for v in (prompt_name, mode, outcome, dataset_name))
    fetch_limit = MAX_FETCH_RUNS if has_filters else bounded

    state, raw_runs = _list_experiment_runs(settings, workspace, EXPERIMENT, fetch_limit=fetch_limit)
    if state != "active":
        return DriftRunList(
            org_id=org_id,
            workspace=workspace,
            experiment_state=state,
            runs=[],
            prompts=[],
            datasets=[],
            mixed_datasets=False,
            mixed_models=False,
            truncated=False,
        )
    return _build_drift_run_list(
        org_id,
        workspace,
        raw_runs,
        prompt_name=prompt_name,
        mode=mode,
        outcome=outcome,
        dataset_name=dataset_name,
        bounded=bounded,
        fetch_limit=fetch_limit,
    )


def _read_report_artifact(client: MlflowClient, run_id: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="drift-report-") as tmp:
        root = Path(tmp).resolve()
        try:
            downloaded = client.download_artifacts(run_id, REPORT_ARTIFACT, dst_path=tmp)
        except MlflowException as exc:
            if exc.error_code == "RESOURCE_DOES_NOT_EXIST":
                raise DriftHistoryError(404, "This drift run has no evaluation report artifact.") from None
            raise
        except FileNotFoundError:
            raise DriftHistoryError(404, "This drift run has no evaluation report artifact.") from None
        path = Path(downloaded).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise DriftHistoryError(404, "Evaluation report artifact could not be read.")
        if path.stat().st_size > MAX_REPORT_BYTES:
            raise DriftHistoryError(413, "Evaluation report artifact exceeds the maximum allowed size.")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DriftHistoryError(502, "Evaluation report artifact is unreadable or malformed.") from None
    if not isinstance(payload, dict):
        raise DriftHistoryError(502, "Evaluation report artifact has an unexpected format.")
    return payload


def _case_row(mapping: dict[str, Any], case_id: str) -> dict[str, Any] | None:
    row = mapping.get(case_id)
    return row if isinstance(row, dict) else None


def _case_comparison(
    case_id: str, current: dict[str, Any], baseline: dict[str, Any]
) -> DriftCaseComparison:
    c_row = _case_row(current, case_id)
    b_row = _case_row(baseline, case_id)
    c_score = _finite_float(c_row.get("score")) if c_row else None
    b_score = _finite_float(b_row.get("score")) if b_row else None
    if c_row is not None and b_row is not None:
        match = "paired"
    elif c_row is not None:
        match = "current_only"
    else:
        match = "baseline_only"
    delta = (
        round(c_score - b_score, 6)
        if c_score is not None and b_score is not None
        else None
    )
    return DriftCaseComparison(
        case_id=case_id,
        match=match,
        current_score=c_score,
        baseline_score=b_score,
        delta=delta,
    )


def _build_case_comparisons(report: dict[str, Any]) -> list[DriftCaseComparison]:
    """Return numeric-only per-case diffs sorted worst regression first (no prompt/answer text)."""
    raw_cases = report.get("cases")
    case_ids = (
        {
            str(entry["case_id"])
            for entry in raw_cases
            if isinstance(entry, dict) and entry.get("case_id")
        }
        if isinstance(raw_cases, list)
        else set()
    )

    raw_current = report.get("current")
    raw_baseline = report.get("baseline")
    current = raw_current if isinstance(raw_current, dict) else {}
    baseline = raw_baseline if isinstance(raw_baseline, dict) else {}

    all_ids = sorted(case_ids | {str(k) for k in current} | {str(k) for k in baseline})
    comparisons = [_case_comparison(case_id, current, baseline) for case_id in all_ids]
    comparisons.sort(
        key=lambda item: (
            0 if item.delta is not None else 1,
            item.delta if item.delta is not None else 0.0,
            item.case_id,
        )
    )
    return comparisons


def get_drift_run_report(settings: Settings, org_id: str, run_id: str) -> DriftRunReport:
    """Return one drift run summary plus numeric-only per-case score diffs from ``evaluation.json``."""
    workspace = resolve_drift_workspace(settings, org_id)
    validated_run_id = _validate_run_id(run_id)

    with named_mlflow_workspace(workspace):
        client = MlflowClient(tracking_uri=settings.mlflow_tracking_uri)
        state, exp = _get_experiment(client, EXPERIMENT)
        if state != "active" or exp is None:
            raise DriftHistoryError(404, "No prompt-drift experiment exists for this organization.")
        try:
            run = client.get_run(validated_run_id)
        except MlflowException as exc:
            if exc.error_code == "RESOURCE_DOES_NOT_EXIST":
                raise DriftHistoryError(404, "Drift run was not found.") from None
            raise
        if run.info.experiment_id != exp.experiment_id:
            raise DriftHistoryError(404, "Drift run was not found in this organization's prompt-drift experiment.")
        payload = _read_report_artifact(client, validated_run_id)

    raw_summary = payload.get("summary")
    summary_dict = raw_summary if isinstance(raw_summary, dict) else {}
    reasons = [str(r) for r in summary_dict.get("reasons", [])] if isinstance(summary_dict.get("reasons"), list) else []
    resolved_models = (
        [str(m) for m in summary_dict.get("resolved_models", [])]
        if isinstance(summary_dict.get("resolved_models"), list)
        else []
    )
    resolved_judges = (
        [str(m) for m in summary_dict.get("resolved_judge_models", [])]
        if isinstance(summary_dict.get("resolved_judge_models"), list)
        else []
    )
    return DriftRunReport(
        org_id=org_id,
        workspace=workspace,
        run=_run_summary(run),
        previous_run_id=_safe_meta(payload.get("previous_run_id")),
        pending_review=_safe_int(payload.get("pending_review")),
        reasons=reasons,
        resolved_models=resolved_models,
        resolved_judge_models=resolved_judges,
        cases=_build_case_comparisons(payload),
    )


def _cap_metrics(raw: dict[str, float], priority: tuple[str, ...] = ()) -> tuple[dict[str, float], bool]:
    ordered_keys = [k for k in priority if k in raw] + sorted(k for k in raw if k not in priority)
    truncated = len(ordered_keys) > MAX_METRICS_PER_RUN
    return {k: raw[k] for k in ordered_keys[:MAX_METRICS_PER_RUN]}, truncated


_CANDIDATE_MEAN_SCORE = "candidate.mean_score"


@dataclass
class _EvalKindDetails:
    metrics: dict[str, float]
    params: dict[str, str]
    tags: dict[str, str]
    warnings: list[str]
    subject: str | None = None
    version: int | None = None
    baseline_version: int | None = None
    primary_name: str | None = None
    primary_value: float | None = None
    delta: float | None = None
    partial_incomplete: bool = False
    priority: tuple[str, ...] = ()


def _summarize_agent_eval(
    raw_metrics: dict[str, Any], raw_params: dict[str, Any], raw_tags: dict[str, Any]
) -> _EvalKindDetails:
    metrics = _filter_allowed_metrics(raw_metrics, lambda k: k in _AGENT_ALLOWED_METRICS)
    params = _filter_allowed_meta(raw_params, _AGENT_ALLOWED_PARAMS)
    tags = _filter_allowed_meta(raw_tags, _AGENT_ALLOWED_TAGS)
    warnings: list[str] = []
    partial = False
    planned = _safe_int(params.get("questions"))
    done = _safe_int(metrics.get("candidate.n"))
    if planned is not None and done is not None and done < planned:
        partial = True
        warnings.append(f"Partial run ({done}/{planned} questions evaluated — likely token-capped).")
    return _EvalKindDetails(
        metrics=metrics,
        params=params,
        tags=tags,
        warnings=warnings,
        subject=params.get("agent"),
        version=_safe_int(params.get("version")),
        baseline_version=_safe_int(raw_tags.get("eval.baseline")),
        primary_name=_CANDIDATE_MEAN_SCORE,
        primary_value=metrics.get(_CANDIDATE_MEAN_SCORE),
        delta=metrics.get("delta"),
        partial_incomplete=partial,
        priority=(
            _CANDIDATE_MEAN_SCORE,
            "candidate.pass_rate",
            "delta",
            "baseline.mean_score",
            "wins",
            "losses",
            "ties",
        ),
    )


def _summarize_judge_eval(
    raw_metrics: dict[str, Any], _raw_params: dict[str, Any], raw_tags: dict[str, Any]
) -> _EvalKindDetails:
    metrics = _filter_allowed_metrics(
        raw_metrics,
        lambda k: k in _JUDGE_CORE_METRICS or bool(_JUDGE_BREAKDOWN_METRIC_RE.fullmatch(k)),
    )
    tags = _filter_allowed_meta(raw_tags, ("async_job_id",))
    for tag_k, tag_v in raw_tags.items():
        if (
            _JUDGE_PROMPT_TAG_RE.fullmatch(tag_k)
            and isinstance(tag_v, str)
            and _VERSION_LIST_RE.fullmatch(tag_v.strip())
        ):
            tags[tag_k] = tag_v.strip()
    return _EvalKindDetails(
        metrics=metrics,
        params={},
        tags=tags,
        warnings=[],
        primary_name="mean_score",
        primary_value=metrics.get("mean_score"),
        priority=_JUDGE_CORE_METRICS,
    )


def _summarize_scorer_eval(
    raw_metrics: dict[str, Any], _raw_params: dict[str, Any], raw_tags: dict[str, Any]
) -> _EvalKindDetails:
    metrics = _filter_allowed_metrics(raw_metrics, lambda k: bool(_SCORER_METRIC_RE.fullmatch(k)))
    tags = _filter_allowed_meta(raw_tags, ("async_job_id",))
    priority = ("factuality/mean", "relevance/mean", "no_hedging/mean")
    primary_name = next((key for key in priority if key in metrics), None)
    if primary_name is None and metrics:
        primary_name = min(metrics)
    return _EvalKindDetails(
        metrics=metrics,
        params={},
        tags=tags,
        warnings=[],
        primary_name=primary_name,
        primary_value=metrics.get(primary_name) if primary_name is not None else None,
        priority=priority,
    )


def _summarize_retrieval_eval(
    raw_metrics: dict[str, Any], raw_params: dict[str, Any], raw_tags: dict[str, Any]
) -> _EvalKindDetails:
    metrics = _filter_allowed_metrics(raw_metrics, lambda k: k in _RETRIEVAL_ALLOWED_METRICS)
    params = _filter_allowed_meta(raw_params, _RETRIEVAL_ALLOWED_PARAMS)
    tags = _filter_allowed_meta(raw_tags, ("async_job_id",))
    warnings: list[str] = []
    k_val = _safe_int(params.get("k"))
    limit_val = _safe_int(params.get("limit"))
    if k_val is not None and limit_val is not None and k_val > limit_val:
        warnings.append(f"k ({k_val}) exceeds retrieval limit ({limit_val}); truncation occurred before scoring.")
    return _EvalKindDetails(
        metrics=metrics,
        params=params,
        tags=tags,
        warnings=warnings,
        primary_name="mrr",
        primary_value=metrics.get("mrr"),
        priority=("mrr", "recall", "precision", "ndcg", "hit_rate"),
    )


_EVAL_KIND_SUMMARIZERS = {
    "agents": _summarize_agent_eval,
    "judge": _summarize_judge_eval,
    "scorers": _summarize_scorer_eval,
    "retrieval": _summarize_retrieval_eval,
}


def _org_eval_summary(kind: str, run: Run) -> OrgEvalRunSummary:
    raw_metrics = run.data.metrics or {}
    raw_params = run.data.params or {}
    raw_tags = run.data.tags or {}
    status = str(run.info.status or "UNKNOWN")

    summarizer = _EVAL_KIND_SUMMARIZERS.get(kind)
    details = (
        summarizer(raw_metrics, raw_params, raw_tags)
        if summarizer is not None
        else _EvalKindDetails(metrics={}, params={}, tags={}, warnings=[])
    )
    incomplete = (status != "FINISHED") or details.partial_incomplete
    capped_metrics, metrics_truncated = _cap_metrics(details.metrics, details.priority)
    return OrgEvalRunSummary(
        run_id=run.info.run_id,
        run_name=_safe_meta(raw_tags.get("mlflow.runName")) or _safe_meta(getattr(run.info, "run_name", None)),
        kind=kind,
        status=status,
        start_time=_iso_from_ms(run.info.start_time),
        end_time=_iso_from_ms(run.info.end_time),
        subject=details.subject,
        version=details.version,
        baseline_version=details.baseline_version,
        primary_metric_name=details.primary_name,
        primary_metric_value=details.primary_value,
        delta=details.delta,
        incomplete=incomplete,
        metrics=capped_metrics,
        params=details.params,
        tags=details.tags,
        warnings=details.warnings,
        metrics_truncated=metrics_truncated,
    )


def list_org_eval_runs(
    settings: Settings,
    org_id: str,
    *,
    kind: OrgEvalKind,
    subject: str | None = None,
    limit: int = 50,
) -> OrgEvalRunList:
    """List allow-listed, content-free evaluation metrics for one org's MLflow experiment."""
    workspace = resolve_drift_workspace(settings, org_id)
    experiment_name = EVAL_EXPERIMENT_BY_KIND.get(kind)
    if experiment_name is None:
        raise DriftHistoryError(422, f"Unsupported evaluation kind: {kind!r}.")
    bounded = max(1, min(limit, MAX_RUNS_LIMIT))
    fetch_limit = MAX_FETCH_RUNS if subject is not None else bounded

    state, raw_runs = _list_experiment_runs(
        settings, workspace, experiment_name, fetch_limit=fetch_limit
    )
    if state != "active":
        return OrgEvalRunList(
            org_id=org_id,
            workspace=workspace,
            kind=kind,
            experiment_name=experiment_name,
            experiment_state=state,
            runs=[],
            subjects=[],
            mixed_subjects=False,
            truncated=False,
        )

    all_summaries = [_org_eval_summary(kind, run) for run in raw_runs]
    subjects = sorted({r.subject for r in all_summaries if r.subject})

    filtered: list[OrgEvalRunSummary] = []
    for item in all_summaries:
        if subject is not None and item.subject != subject:
            continue
        filtered.append(item)
        if len(filtered) >= bounded:
            break

    return OrgEvalRunList(
        org_id=org_id,
        workspace=workspace,
        kind=kind,
        experiment_name=experiment_name,
        experiment_state="active",
        runs=filtered,
        subjects=subjects,
        mixed_subjects=len({r.subject for r in filtered if r.subject}) > 1,
        truncated=len(raw_runs) >= fetch_limit,
    )
