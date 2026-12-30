"""LLM-as-judge scoring over production traces with drift detection.

The default scorers are deliberately deterministic and offline. This module
adds the opt-in complement: an actual LLM judge,
plus the machinery to run it over real production traffic (MLflow traces),
persist verdicts + human feedback (``src/ai_engineer_lab/evaluation/feedback_store.py``), and flag when
score distributions drift between two batches.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import mlflow
from mlflow.entities import Feedback
from mlflow.genai import scorer

from ai_engineer_lab.clients.llm import get_llm_client
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.evaluation._text import (
    as_text,
    escape_mlflow_filter_value,
    expected_text,
    extract_trace_field,
    question_text,
    validate_mlflow_tag_key,
)
from ai_engineer_lab.evaluation.feedback_store import (
    HUMAN_LABELS,
    FeedbackStore,
    postgres_feedback_store,
)
from ai_engineer_lab.evaluation.workspace_scope import process_wide_workspace
from ai_engineer_lab.prompts.provenance import (
    metric_key,
    score_breakdown,
    stage_prompt_tags,
    versions_from_tags,
    versions_seen,
)
from ai_engineer_lab.tracking.mlflow_setup import setup_experiment

_PASS_THRESHOLD = 3.0  # out of the 0-5 scale the judge is asked to grade on

_SCORE_RE = re.compile(r"SCORE:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_RATIONALE_RE = re.compile(r"RATIONALE:\s*(.+)", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class JudgeVerdict:
    """One LLM-judge verdict on a single question/response pair."""

    score: float  # 0.0-1.0
    label: str  # "pass" or "fail"
    rationale: str


@dataclass(frozen=True)
class DriftReport:
    """Comparison of two batches' mean judge scores."""

    drifted: bool
    current_mean: float
    baseline_mean: float
    delta: float
    explanation: str


# ── judging ──────────────────────────────────────────────────────────────────


def _build_judge_prompt(question: str, response: str, reference: str | None = None) -> str:
    reference_block = f"\nReference answer: {reference}" if reference else ""
    return (
        "You are grading an AI assistant's response on a scale of 0 to 5.\n"
        "5 = fully correct and directly answers the question.\n"
        "3 = partially correct or incomplete.\n"
        "0 = wrong, irrelevant, or refuses to answer.\n\n"
        f"Question: {question}{reference_block}\n"
        f"Response: {response}\n\n"
        "Reply in EXACTLY this format, nothing else:\n"
        "SCORE: <integer 0-5>\n"
        "RATIONALE: <one sentence>"
    )


def _parse_judge_output(text: str) -> JudgeVerdict:
    """Parse the judge LLM's reply; never raises on malformed local-model output."""
    score_match = _SCORE_RE.search(text)
    if score_match is None:
        return JudgeVerdict(
            score=0.5, label="fail", rationale=f"could not parse judge output: {text!r}"
        )

    clamped_score = max(0.0, min(5.0, float(score_match.group(1))))
    normalized_score = round(clamped_score / 5.0, 3)
    label = "pass" if clamped_score >= _PASS_THRESHOLD else "fail"

    rationale_match = _RATIONALE_RE.search(text)
    rationale = rationale_match.group(1).strip() if rationale_match else "(no rationale given)"

    return JudgeVerdict(score=normalized_score, label=label, rationale=rationale)


def _call_judge_llm(
    prompt: str, *, client: Any | None = None, model: str | None = None
) -> JudgeVerdict:
    resolved_model = model or get_settings().llm_model
    llm = client or get_llm_client()
    completion = llm.chat.completions.create(
        model=resolved_model,
        messages=[{"role": "user", "content": prompt}],
    )
    choices = getattr(completion, "choices", None) or ()
    text = (choices[0].message.content or "") if choices else ""
    return _parse_judge_output(text)


def judge_response(
    question: str,
    response: str,
    reference: str | None = None,
    *,
    client: Any | None = None,
    model: str | None = None,
) -> JudgeVerdict:
    """Call the local Ollama model as a judge and return its verdict."""
    return _call_judge_llm(
        _build_judge_prompt(question, response, reference), client=client, model=model
    )


@scorer
def llm_judge(inputs: Any, outputs: Any, expectations: Any = None) -> Feedback:
    """Opt-in mlflow.genai scorer wrapping ``judge_response``.

    Not part of ``DEFAULT_SCORERS`` in ``src/ai_engineer_lab/evaluation/mlflow_genai_eval.py`` — pass it
    explicitly (e.g. ``scorers=DEFAULT_SCORERS + [llm_judge]``) since it costs
    an extra LLM call per row, unlike the deterministic default scorers.
    """
    reference = expected_text(expectations) if expectations else None
    verdict = judge_response(question_text(inputs), as_text(outputs), reference)
    return Feedback(value=verdict.score, rationale=verdict.rationale)


DEFAULT_TARGET_TONE = "professional, clear, and helpful"


def _build_tone_prompt(response: str, target_tone: str = DEFAULT_TARGET_TONE) -> str:
    return (
        "You are grading the TONE of an AI assistant's response on a scale of 0 to 5.\n"
        f"The target tone is: {target_tone}\n"
        "5 = tone fully matches the target throughout.\n"
        "3 = tone partially matches, or is inconsistent.\n"
        "0 = tone clearly does not match (e.g. rude, dismissive, overly casual, or "
        "robotic when warmth was expected).\n\n"
        f"Response: {response}\n\n"
        "Reply in EXACTLY this format, nothing else:\n"
        "SCORE: <integer 0-5>\n"
        "RATIONALE: <one sentence>"
    )


def judge_tone(
    response: str,
    target_tone: str = DEFAULT_TARGET_TONE,
    *,
    client: Any | None = None,
    model: str | None = None,
) -> JudgeVerdict:
    """Grade tone/style, separately from correctness (which ``judge_response`` covers)."""
    return _call_judge_llm(
        _build_tone_prompt(response, target_tone), client=client, model=model
    )


@scorer
def tone_judge(outputs: Any) -> Feedback:
    """Opt-in mlflow.genai scorer wrapping ``judge_tone`` — same opt-in
    contract as ``llm_judge`` (not in ``DEFAULT_SCORERS``, costs an LLM call)."""
    verdict = judge_tone(as_text(outputs))
    return Feedback(value=verdict.score, rationale=verdict.rationale)


# ── production sampling ──────────────────────────────────────────────────────


_extract_trace_field = extract_trace_field


def sample_production_traces(
    experiment_name: str | None = None,
    max_results: int = 500,
    *,
    experiment_id: str | None = None,
    workspace: str | None = None,
) -> list[dict]:
    """Pull up to ``max_results`` logged traces from an experiment as judge input.

    Each returned row is ``{"sample_id", "question", "response"}``, extracted
    from the trace's root request/response (set by whatever logged the trace,
    such as the application's tracing layer).

    The experiment is named (``experiment_name``, CLI use) or given by id
    (``experiment_id``, the API, which resolves it inside an organization's workspace, named by
    ``workspace``).
    """
    if experiment_id is None:
        if experiment_name is None:
            raise ValueError("an experiment name or id is required")
        settings = get_settings()
        mlflow.set_tracking_uri(settings.mlflow_tracking_uri)

        experiment = mlflow.get_experiment_by_name(experiment_name)
        if experiment is None:
            raise ValueError(f"no MLflow experiment named {experiment_name!r}")
        experiment_id = experiment.experiment_id

    # search_traces fetches each trace's data on its own worker threads (see workspace_scope.py).
    with process_wide_workspace(workspace):
        traces = mlflow.search_traces(
            experiment_ids=[experiment_id],
            max_results=max_results,
            return_type="list",
        )

    samples = []
    for trace in traces:
        sample = {
            "sample_id": trace.info.trace_id,
            "question": _extract_trace_field(trace.data.request, prefer_key="question"),
            "response": _extract_trace_field(trace.data.response),
        }
        # Which agent version and stage prompt versions made this answer, when the trace says (prompts/provenance.py).
        tags = getattr(trace.info, "tags", None) or {}
        if tags.get("agent") and tags.get("agent_version"):
            sample["agent"], sample["agent_version"] = tags["agent"], tags["agent_version"]
        if versions := versions_from_tags(tags):
            sample["prompt_versions"] = versions
        samples.append(sample)
    return samples


_verdict_observer: ContextVar[Callable[[dict, JudgeVerdict], None] | None] = ContextVar(
    "judge_verdict_observer", default=None
)


def judge_samples(
    samples: list[dict],
    run_id: str,
    store: FeedbackStore | None = None,
    *,
    skip: Collection[str] = (),
    before_each: Callable[[int, dict], None] | None = None,
) -> Iterator[JudgeVerdict]:
    """Judge each sample, yielding every verdict as it is produced.

    Touches the model and the feedback store only, never MLflow, so a caller can run it with no
    MLflow state held (see ``log_judge_summary`` for the part that records the batch).

    A background job resumes a run by passing the sample ids it already judged as ``skip``, and uses
    ``before_each(index, sample)`` to report progress and to stop between samples (it may raise).
    """
    observer = _verdict_observer.get()
    for index, sample in enumerate(samples):
        if sample["sample_id"] in skip:
            continue
        if before_each is not None:
            before_each(index, sample)
        verdict = judge_response(sample["question"], sample["response"])
        if store is not None:
            store.record_judgment(sample["sample_id"], run_id, verdict.score, verdict.rationale)
        if observer is not None:
            observer(sample, verdict)
        yield verdict


def log_judge_summary(
    verdicts: list[JudgeVerdict],
    run_id: str,
    *,
    experiment_name: str | None = None,
    experiment_id: str | None = None,
    dedupe_tag: tuple[str, str] | None = None,
    samples: list[dict] | None = None,
    scores_by_sample: Mapping[str, float] | None = None,
) -> None:
    """Record one MLflow run with a batch's mean score, pass rate and size (nothing if empty).

    ``samples`` with ``scores_by_sample`` (sample id -> score) also record which agent and stage prompt versions the
    judged answers were made with: a tag per stage prompt (``prompt.agent_step = v2``, or ``v1,v2`` when the batch spans a
    release) and the mean score and count for each agent version and each stage prompt version. A later reader can then
    tell what a score describes, and whether it still does (``stale_prompts``).

    ``dedupe_tag=(key, value)`` (with ``experiment_id``) makes the call safe to repeat: a run already carrying
    that tag is updated instead of a second one being created. A background job passes its own id, so a retry
    after a crash leaves at most one visible run for the job."""
    if not verdicts:
        return
    if experiment_id is None:
        if experiment_name is None:
            raise ValueError("an experiment name or id is required")
        setup_experiment(experiment_name)
    mean_score = sum(v.score for v in verdicts) / len(verdicts)
    pass_rate = sum(1 for v in verdicts if v.label == "pass") / len(verdicts)
    existing = None
    if dedupe_tag is not None:
        if experiment_id is None:
            raise ValueError("dedupe_tag needs the experiment_id to search in")
        key, value = dedupe_tag
        safe_key = validate_mlflow_tag_key(key)
        safe_value = escape_mlflow_filter_value(value)
        found = mlflow.search_runs(
            experiment_ids=[experiment_id],
            filter_string=f"tags.{safe_key} = '{safe_value}'",
            max_results=1,
            output_format="list",
        )
        existing = found[0].info.run_id if found else None
    if existing is not None:
        run = mlflow.start_run(run_id=existing)
    elif dedupe_tag is not None:
        run = mlflow.start_run(
            experiment_id=experiment_id,
            run_name=f"judge-{run_id}",
            tags={dedupe_tag[0]: dedupe_tag[1]},
        )
    else:
        run = mlflow.start_run(experiment_id=experiment_id, run_name=f"judge-{run_id}")
    with run:
        mlflow.log_metrics(
            {
                "mean_score": round(mean_score, 3),
                "pass_rate": round(pass_rate, 3),
                "sample_count": float(len(verdicts)),
            }
        )
        if samples and scores_by_sample:
            _log_version_breakdown(samples, scores_by_sample)


MAX_VERSION_GROUPS = 40  # a batch that spans many versions must not fill a run with metrics


def _log_version_breakdown(samples: list[dict], scores_by_sample: Mapping[str, float]) -> None:
    judged = [sample for sample in samples if sample["sample_id"] in scores_by_sample]
    if tags := stage_prompt_tags(versions_seen(judged)):
        mlflow.set_tags(tags)
    groups = sorted(score_breakdown(judged, scores_by_sample).items(), key=lambda item: (-len(item[1]), item[0]))
    metrics: dict[str, float] = {}
    for group, scores in groups[:MAX_VERSION_GROUPS]:
        metrics[metric_key("mean_score", group)] = round(sum(scores) / len(scores), 3)
        metrics[metric_key("sample_count", group)] = float(len(scores))
    if metrics:
        mlflow.log_metrics(metrics)


def iter_judge_batch(
    experiment_name: str,
    run_id: str,
    max_results: int = 500,
    store: FeedbackStore | None = None,
) -> Iterator[JudgeVerdict]:
    """Judge up to ``max_results`` production traces, yielding each verdict as
    it's produced — lets a caller (e.g. the API's streaming endpoint) report
    progress instead of waiting for the whole batch. ``run_judge_batch`` below
    wraps this for callers that just want the final list.
    """
    samples = sample_production_traces(experiment_name, max_results=max_results)

    verdicts: list[JudgeVerdict] = []
    scores_by_sample: dict[str, float] = {}
    token = _verdict_observer.set(
        lambda sample, v: scores_by_sample.__setitem__(sample["sample_id"], v.score)
    )
    try:
        for verdict in judge_samples(samples, run_id, store):
            verdicts.append(verdict)
            yield verdict
    finally:
        _verdict_observer.reset(token)

    if not scores_by_sample and len(samples) == len(verdicts):
        scores_by_sample = {
            sample["sample_id"]: verdict.score
            for sample, verdict in zip(samples, verdicts, strict=True)
        }

    log_judge_summary(
        verdicts,
        run_id,
        experiment_name=experiment_name,
        samples=samples,
        scores_by_sample=scores_by_sample,
    )


def run_judge_batch(
    experiment_name: str,
    run_id: str,
    max_results: int = 500,
    store: FeedbackStore | None = None,
) -> list[JudgeVerdict]:
    """Judge a batch and return the full list once it's done."""
    return list(iter_judge_batch(experiment_name, run_id, max_results=max_results, store=store))


# ── drift detection ──────────────────────────────────────────────────────────


def detect_drift(
    current_scores: list[float],
    baseline_scores: list[float],
    threshold: float = 0.15,
) -> DriftReport:
    """Flag drift as a mean-score shift beyond ``threshold`` between two batches."""
    if not current_scores or not baseline_scores:
        return DriftReport(
            drifted=False,
            current_mean=0.0,
            baseline_mean=0.0,
            delta=0.0,
            explanation="not enough data to compare (need scores on both sides)",
        )

    current_mean = sum(current_scores) / len(current_scores)
    baseline_mean = sum(baseline_scores) / len(baseline_scores)
    delta = current_mean - baseline_mean
    drifted = abs(delta) >= threshold

    direction = "dropped" if delta < 0 else "rose"
    explanation = (
        f"mean score {direction} by {abs(delta):.2f} "
        f"(baseline {baseline_mean:.2f} -> current {current_mean:.2f}), threshold {threshold}"
        if drifted
        else f"mean score stable (baseline {baseline_mean:.2f} -> current {current_mean:.2f}), within threshold {threshold}"
    )

    return DriftReport(
        drifted=drifted,
        current_mean=round(current_mean, 3),
        baseline_mean=round(baseline_mean, 3),
        delta=round(delta, 3),
        explanation=explanation,
    )


# ── CLI ────────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the LLM-judge and drift-detection evaluation")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser(
        "run", help="Judge a batch of production traces and check for drift"
    )
    run_parser.add_argument(
        "--experiment", required=True, help="MLflow experiment to pull traces from"
    )
    run_parser.add_argument("--run-id", required=True, help="Identifier for this judge batch")
    run_parser.add_argument("--max-results", type=int, default=500)
    run_parser.add_argument(
        "--baseline-run-id", help="Run to compare against (default: most recent prior run)"
    )

    feedback_parser = subparsers.add_parser(
        "feedback", help="Attach human feedback to a judged sample"
    )
    feedback_parser.add_argument("sample_id")
    feedback_parser.add_argument("--run-id", required=True)
    feedback_parser.add_argument("--label", required=True, choices=sorted(HUMAN_LABELS))
    feedback_parser.add_argument("--comment", default="")

    args = parser.parse_args()

    with postgres_feedback_store() as store:
        if args.command == "run":
            verdicts = run_judge_batch(
                args.experiment, args.run_id, max_results=args.max_results, store=store
            )
            print(
                f"Judged {len(verdicts)} samples from experiment '{args.experiment}' (run_id={args.run_id})"
            )
            if not verdicts:
                return

            mean_score = sum(v.score for v in verdicts) / len(verdicts)
            print(f"Mean score: {mean_score:.2f}")

            baseline_run_id = args.baseline_run_id or store.get_latest_run_id(before=args.run_id)
            if baseline_run_id is None:
                print("No prior run to compare against — skipping drift check")
                return

            baseline_scores = store.get_scores_for_run(baseline_run_id)
            current_scores = [v.score for v in verdicts]
            report = detect_drift(current_scores, baseline_scores)
            status = "DRIFT DETECTED" if report.drifted else "no drift"
            print(f"Drift vs run '{baseline_run_id}': {status} — {report.explanation}")
            return

        if args.command == "feedback":
            store.record_human_feedback(args.sample_id, args.run_id, args.label, args.comment)
            print(
                f"Recorded human feedback '{args.label}' for sample {args.sample_id} (run_id={args.run_id})"
            )


if __name__ == "__main__":
    main()
