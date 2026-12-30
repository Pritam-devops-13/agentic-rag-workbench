"""``eval.agent``: run an agent version and the live version on the same questions, grade both, and record the result.

The result goes in two places. The version's registry tag ``eval.summary`` holds the small summary the agent library and
the promote confirmation show (agents/evaluation.py). One MLflow run, with a trace per answer, holds the detail.

Like the judge job it can be retried or replayed without doing the work twice: the live version is resolved once and each
finished question is saved with the job, so a later attempt continues at the first question that has no result, and the
MLflow run is found by the job's id before it is created.
"""

from __future__ import annotations

import logging
from typing import Any

import mlflow
import openai
from mlflow.entities import SpanType
from mlflow.entities.trace_location import MlflowExperimentLocation

from ai_engineer_lab.agents.admin import MlflowAgentWriter
from ai_engineer_lab.agents.catalog import get_catalog
from ai_engineer_lab.agents.evaluation import (
    MAX_QUESTION_CHARS,
    SUMMARY_TAG,
    TOKEN_CAP,
    UNAVAILABLE,
    build_summary,
    metrics,
    run_one,
    to_tag,
)
from ai_engineer_lab.agents.manifest import agent_config
from ai_engineer_lab.agents.spec import KIND, InvalidAgentSpec
from ai_engineer_lab.core._types import is_real_number
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.evaluation._text import escape_mlflow_filter_value
from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info
from ai_engineer_lab.evaluation.judge import judge_response
from ai_engineer_lab.graphs.supervisor import invoke_supervisor
from ai_engineer_lab.jobs.context import JobContext
from ai_engineer_lab.jobs.errors import PermanentError
from ai_engineer_lab.jobs.handlers._common import (
    decode_snapshot,
    effective_tenant,
    encode_snapshot,
)
from ai_engineer_lab.jobs.registry import register
from ai_engineer_lab.prompts.mlflow_backend import PRODUCTION_ALIAS
from ai_engineer_lab.prompts.provenance import evaluation_provenance
from ai_engineer_lab.tracking.experiments import EXPERIMENT_EVAL_AGENTS, org_experiment
from ai_engineer_lab.tracking.node_spans import use_redactor

logger = logging.getLogger(__name__)

JOB_TYPE = "eval.agent"
SNAPSHOT_VERSION = 1
# The model endpoint being down, slow or throttling is not the agent's fault: the attempt ends and is retried.
_UNAVAILABLE = (*UNAVAILABLE, openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)


def _redact(text: str) -> str:
    return redact_sensitive_info(text).redacted_text


def _validate_state(data: dict[str, Any]) -> dict[str, Any]:
    if "baseline" not in data or not isinstance(data["cand"], list) or not isinstance(data["base"], list):
        raise ValueError("unrecognized snapshot")
    return data


def _encode(state: dict[str, Any]) -> bytes:
    return encode_snapshot(SNAPSHOT_VERSION, state)


def _decode(blob: bytes | None) -> dict[str, Any] | None:
    """The saved progress, or None when there is none or it cannot be trusted (the job then starts over)."""
    return decode_snapshot(
        blob,
        version=SNAPSHOT_VERSION,
        validate=_validate_state,
        warning="the saved evaluation progress is unreadable; starting over",
        log=logger,
    )


def _config_of(settings: Any, tenant: str | None, name: str, version: int) -> dict[str, Any] | None:
    """What the evaluated version runs under (endpoint, definition, tools, code), recorded with its score so a later change to
    any of them shows the score as out of date. None when the version cannot be read: the evaluation then records no
    configuration and is never called out of date for it."""
    try:
        return agent_config(get_catalog().get_version(name, version, tenant), settings)
    except (KeyError, InvalidAgentSpec):
        logger.warning("the configuration of agent %s v%s could not be read; the evaluation records none", name, version)
        return None


def _resolve(writer: MlflowAgentWriter, tenant: str | None, name: str, version: int) -> int | None:
    """Check the agent and version exist in the organization's workspace; return the live version to compare with
    (None when the version being evaluated is the live one)."""
    if writer.prompt_kind(tenant, name) != KIND:
        raise PermanentError(
            "agent_not_found", "This organization has no agent of that name. Only its own agents can be evaluated."
        )
    if version not in writer.version_numbers(tenant, name):
        raise PermanentError("version_not_found", f"Agent {name!r} has no version {version}.")
    live = writer.alias(tenant, name, PRODUCTION_ALIAS)
    return None if live is None or live == version else live


def _log_run(
    *,
    experiment_id: str,
    job_id: str,
    name: str,
    version: int,
    state: dict[str, Any],
    summary: dict[str, Any],
    provenance: dict[str, str],
) -> str:
    """The MLflow run for this evaluation (one per job, however many attempts). Returns its id."""
    found = mlflow.search_runs(
        experiment_ids=[experiment_id],
        filter_string=f"tags.async_job_id = '{escape_mlflow_filter_value(job_id)}'",
        max_results=1,
        output_format="list",
    )
    if found:
        run = mlflow.start_run(run_id=found[0].info.run_id)
    else:
        run = mlflow.start_run(
            experiment_id=experiment_id, run_name=f"eval-{name}-v{version}", tags={"async_job_id": job_id}
        )
    with run:
        mlflow.set_tags({**provenance, "eval.kind": "agent_version", "eval.baseline": str(summary["baseline_version"])})
        mlflow.log_params({"agent": name, "version": version, "questions": summary["planned"]})
        logged: dict[str, float] = {}
        for side in ("candidate", "baseline"):
            for key, value in (summary[side] or {}).items():
                if is_real_number(value):
                    logged[f"{side}.{key}"] = float(value)
        for key in ("delta", "wins", "losses", "ties"):
            if summary[key] is not None:
                logged[key] = float(summary[key])
        mlflow.log_metrics(logged)
        mlflow.log_dict(
            {
                "candidate": [_for_log(row) for row in state["cand"]],
                "baseline": [_for_log(row) for row in state["base"]],
                "warnings": summary["warnings"],
            },
            "cases.json",
        )
        return run.info.run_id


def _for_log(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "question": _redact(row["question"]), "answer": _redact(row["answer"])[:MAX_QUESTION_CHARS]}


@register(JOB_TYPE)
def evaluate_agent(ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    tenant = effective_tenant(ctx.job.tenant_id)
    name = str(ctx.payload["agent"])
    version = int(ctx.payload["version"])
    questions = [str(q) for q in ctx.payload["questions"]]
    total = len(questions)
    writer = MlflowAgentWriter(settings)

    state = _decode(ctx.blob())
    if state is None:
        ctx.progress("preparing", detail="finding the live version")
        state = {
            "baseline": _resolve(writer, tenant, name, version),
            "cand": [],
            "base": [],
            "truncated": False,
            "config": _config_of(settings, tenant, name, version),  # taken before the first answer, not after the last
        }
        ctx.save_blob(_encode(state))
    baseline: int | None = state["baseline"]

    with org_experiment(settings, tenant, EXPERIMENT_EVAL_AGENTS) as (workspace, experiment_id):

        def answer(question: str, number: int) -> Any:
            # One trace per answer, in the evaluation experiment, tagged so it can be found from the run's job.
            with mlflow.start_span(
                name="eval-agent-case",
                span_type=SpanType.AGENT,
                trace_destination=MlflowExperimentLocation(experiment_id=experiment_id),
            ) as root:
                root.set_inputs({"question": _redact(question), "agent": name, "version": number})
                mlflow.update_current_trace(
                    tags={
                        "application": "agent-evaluation",
                        "eval.job": ctx.job.job_id,
                        **({"workspace": workspace} if workspace else {}),
                    }
                )
                final, _ = invoke_supervisor(question, tenant_id=tenant, requested_agent=name, agent_version=number)
                root.set_outputs({"answer": _redact(str(final.get("final_answer", "")))[:MAX_QUESTION_CHARS]})
                return final

        with use_redactor(_redact):
            for index, question in enumerate(questions):
                ctx.progress("evaluating", len(state["cand"]), total)
                if index < len(state["cand"]):
                    continue  # answered by an earlier attempt
                used = sum(row["tokens"] for row in (*state["cand"], *state["base"]))
                if used >= TOKEN_CAP:
                    state["truncated"] = True
                    break
                state["cand"].append(run_one(question, version, answer, judge_response, _UNAVAILABLE))
                if baseline is not None:
                    state["base"].append(run_one(question, baseline, answer, judge_response, _UNAVAILABLE))
                ctx.save_blob(_encode(state))

        ctx.progress("recording", total, total)
        provenance = evaluation_provenance(tenant, agent=name, agent_version=version, model=(state.get("config") or {}).get("model") or settings.llm_model)
        summary = build_summary(
            agent=name,
            version=version,
            baseline_version=baseline,
            candidate_rows=state["cand"],
            baseline_rows=state["base"],
            planned=total,
            provenance=provenance,
            run_id=None,
            job_id=ctx.job.job_id,
            config=state.get("config"),
        )
        run_id = _log_run(
            experiment_id=experiment_id,
            job_id=ctx.job.job_id,
            name=name,
            version=version,
            state=state,
            summary=summary,
            provenance=provenance,
        )
    summary["run_id"], summary["experiment_id"] = run_id, experiment_id
    writer.set_version_tag(tenant, name, version, SUMMARY_TAG, to_tag(summary))
    logger.info("evaluated agent %s v%s: %s", name, version, metrics(state["cand"]))
    return summary
