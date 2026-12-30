"""``eval.judge``: grade recorded chats with the model, in the background, and resume where it stopped.

The synchronous ``/eval/judge`` holds a connection open for the whole run and loses everything if it breaks.
A job keeps three things in PostgreSQL so that a crash, a restart or an administrator's replay costs only the
sample being judged at that moment:

* the **sample set** is read from MLflow once, on the first attempt, and kept with the job. Chats keep arriving,
  so reading again would judge a different set and make the run's numbers meaningless;
* every **verdict** is stored the moment it exists (the feedback store upserts on tenant, sample and run), so a
  later attempt asks "what is already judged?" and skips it;
* the **summary** is computed from the stored verdicts, never from memory, so it is the same however many
  attempts it took.

The MLflow summary run is found by the job's id before it is created, so retries leave one visible run.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.evaluation.feedback_store import postgres_feedback_store
from ai_engineer_lab.evaluation.judge import (
    _PASS_THRESHOLD,
    JudgeVerdict,
    detect_drift,
    judge_samples,
    log_judge_summary,
    sample_production_traces,
)
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.handlers._common import (
    decode_snapshot,
    effective_tenant,
    encode_snapshot,
)
from ai_engineer_lab.jobs.registry import register
from ai_engineer_lab.tracking.experiments import (
    EXPERIMENT_CHAT,
    EXPERIMENT_EVAL_JUDGE,
    org_experiment,
)

logger = logging.getLogger(__name__)

JOB_TYPE = "eval.judge"
SNAPSHOT_VERSION = 1


__all__ = ["JOB_TYPE", "SNAPSHOT_VERSION", "effective_tenant", "judge"]


def _validate_samples(data: dict[str, Any]) -> list[dict[str, Any]]:
    samples = data["samples"]
    if not isinstance(samples, list):
        raise ValueError("unrecognized snapshot")
    if not all({"sample_id", "question", "response"} <= set(sample) for sample in samples):
        raise ValueError("a saved sample is incomplete")
    return list(samples)


def _encode(samples: list[dict[str, Any]]) -> bytes:
    return encode_snapshot(SNAPSHOT_VERSION, {"samples": samples})


def _decode(blob: bytes | None) -> list[dict[str, Any]] | None:
    """The saved sample set, or None when there is none or it cannot be trusted (it is then read again)."""
    return decode_snapshot(
        blob,
        version=SNAPSHOT_VERSION,
        validate=_validate_samples,
        warning="the saved sample set is unreadable; reading the chats again",
        log=logger,
    )


def _verdict_from_score(score: float) -> JudgeVerdict:
    """A verdict rebuilt from a stored score. The label follows the judge's own pass threshold (3 of 5)."""
    return JudgeVerdict(
        score=score, label="pass" if score >= _PASS_THRESHOLD / 5.0 else "fail", rationale=""
    )


@register(JOB_TYPE)
def judge(ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    tenant = effective_tenant(ctx.job.tenant_id)
    run_id = str(ctx.payload["run_id"])

    # 1. The samples: fixed on the first attempt, reused ever after.
    samples = _decode(ctx.blob())
    if samples is None:
        ctx.progress("reading", detail="reading recorded chats")
        with org_experiment(settings, tenant, EXPERIMENT_CHAT) as (workspace, experiment_id):
            samples = sample_production_traces(
                max_results=int(ctx.payload.get("max_results", 500)),
                experiment_id=experiment_id,
                workspace=workspace,
            )
        ctx.save_blob(_encode(samples))
    total = len(samples)

    with postgres_feedback_store(tenant_id=tenant or "") as store:
        # 2. Judge what is not judged yet.
        known = {s["sample_id"] for s in samples}
        already = {sid for sid in store.get_judged_scores(run_id) if sid in known}
        resumed_from = len(already)
        judged_now = 0

        def before_each(index: int, sample: dict[str, Any]) -> None:
            ctx.progress("judging", resumed_from + judged_now, total)

        for _ in judge_samples(samples, run_id, store, skip=already, before_each=before_each):
            judged_now += 1
        ctx.progress("summarizing", total, total)

        # 3. The summary, from what is stored.
        scores_by_sample = store.get_judged_scores(run_id)
        scores = [
            scores_by_sample[s["sample_id"]] for s in samples if s["sample_id"] in scores_by_sample
        ]
        verdicts = [_verdict_from_score(score) for score in scores]
        baseline_id = ctx.payload.get("baseline_run_id") or store.get_latest_run_id(before=run_id)
        baseline_scores = store.get_scores_for_run(baseline_id) if baseline_id else []

    if verdicts:
        with org_experiment(settings, tenant, EXPERIMENT_EVAL_JUDGE) as (_, experiment_id):
            log_judge_summary(
                verdicts,
                run_id,
                experiment_id=experiment_id,
                dedupe_tag=("async_job_id", ctx.job.job_id),
                samples=samples,
                scores_by_sample=scores_by_sample,
            )

    count = len(verdicts)
    drift = detect_drift(scores, baseline_scores) if baseline_id else None
    return {
        "run_id": run_id,
        "sample_count": count,
        "mean_score": round(sum(scores) / count, 3) if count else 0.0,
        "pass_rate": round(sum(1 for v in verdicts if v.label == "pass") / count, 3)
        if count
        else 0.0,
        "resumed_from": resumed_from,
        "drift": (
            {
                "drifted": drift.drifted,
                "current_mean": drift.current_mean,
                "baseline_mean": drift.baseline_mean,
                "delta": drift.delta,
                "explanation": drift.explanation,
            }
            if drift
            else None
        ),
    }
