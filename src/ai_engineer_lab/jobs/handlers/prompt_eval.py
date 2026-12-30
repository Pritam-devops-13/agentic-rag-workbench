"""``eval.prompt``: evaluate a tenant's prompt (candidate or live/inherited) against its reviewed dataset."""

from __future__ import annotations

import logging
from typing import Any

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.evaluation.prompt_drift import DriftError, run_evaluation
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.handlers._common import effective_tenant
from ai_engineer_lab.jobs.registry import register
from ai_engineer_lab.persistence.eval_policy_store import postgres_eval_policy_store
from ai_engineer_lab.tracking.workspaces import ensure_tenant_workspace, tenant_workspace_name

logger = logging.getLogger(__name__)

JOB_TYPE = "eval.prompt"


@register(JOB_TYPE)
def evaluate_prompt(ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    tenant = effective_tenant(ctx.job.tenant_id)
    prompt_name = str(ctx.payload["prompt_name"])
    dataset_name = str(ctx.payload["dataset_name"])
    expected_dataset_id = ctx.payload.get("dataset_id")
    raw_version = ctx.payload.get("version")
    version = int(raw_version) if raw_version is not None else None
    model = str(ctx.payload["model"]) if ctx.payload.get("model") else None

    if tenant is not None:
        workspace = ensure_tenant_workspace(settings, tenant)
        baseline_workspace: str | None = settings.prompt_platform_workspace
    else:
        workspace = settings.prompt_platform_workspace
        baseline_workspace = None

    ctx.progress("evaluating", detail=f"{prompt_name} on {dataset_name}")
    try:
        report = run_evaluation(
            settings,
            workspace=workspace,
            name=prompt_name,
            dataset_name=dataset_name,
            version=version,
            model=model,
            baseline_workspace=baseline_workspace,
            expected_dataset_id=str(expected_dataset_id) if expected_dataset_id else None,
        )
    except DriftError as exc:
        raise PermanentError("prompt_eval_failed", str(exc)) from exc

    summary = report["summary"]
    outcome = str(summary.get("status", "inconclusive"))
    run_id = report.get("run_id")

    if tenant is not None:
        try:
            with postgres_eval_policy_store(tenant, settings) as policies:
                if policies.get(prompt_name) is not None:
                    policies.record_outcome(
                        prompt_name,
                        job_id=ctx.job.job_id,
                        run_id=str(run_id) if run_id else None,
                        outcome=outcome,
                        mean_score=summary.get("mean_score"),
                        delta=summary.get("mean_delta"),
                    )
        except Exception:
            logger.exception("eval.prompt: could not update policy outcome for %s/%s", tenant_workspace_name(tenant), prompt_name)

    return {
        "prompt_name": prompt_name,
        "dataset_name": dataset_name,
        "version": version,
        "model": model or settings.llm_model,
        "run_id": run_id,
        "status": outcome,
        "summary": summary,
    }
