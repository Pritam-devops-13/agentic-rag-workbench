"""Prompt Lab: run a registered prompt template and record it in the organization's experiment."""

from __future__ import annotations

import logging
import time
from typing import Annotated

import mlflow
from fastapi import APIRouter, Depends, HTTPException, Request
from openai import OpenAI
from pydantic import BaseModel, Field, field_validator

import ai_engineer_lab.prompts.registry as registry
from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import (
    budget_tracker_dependency,
    llm_client_dependency,
)
from ai_engineer_lab.api.identity import user_email
from ai_engineer_lab.api.limits_enforcement import enforce_limits, model_settings_dependency
from ai_engineer_lab.api.rate_limit import TokenBudgetTracker, record_tokens
from ai_engineer_lab.authz import Action
from ai_engineer_lab.clients.llm import resolve_llm_model
from ai_engineer_lab.clients.provider_limits import provider_problem
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info
from ai_engineer_lab.persistence.usage_ledger import event_for_call
from ai_engineer_lab.tracking.experiments import EXPERIMENT_PROMPT_LAB, org_experiment

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/prompt-lab", tags=["prompt-lab"])

MAX_VARIABLES = 20
MAX_VARIABLE_CHARS = 8000


class PromptRunRequest(BaseModel):
    prompt_name: str = Field(..., min_length=1, max_length=100)
    variables: dict[str, str] = Field(default_factory=dict)
    run_name: str | None = Field(default=None, max_length=100)
    model: str | None = None

    @field_validator("variables")
    @classmethod
    def _bounded(cls, variables: dict[str, str]) -> dict[str, str]:
        if len(variables) > MAX_VARIABLES:
            raise ValueError(f"at most {MAX_VARIABLES} variables")
        for name, value in variables.items():
            if len(value) > MAX_VARIABLE_CHARS:
                raise ValueError(
                    f"variable {name!r} is longer than {MAX_VARIABLE_CHARS} characters"
                )
        return variables


class PromptRunResponse(BaseModel):
    answer: str
    rendered_prompt: str
    prompt_name: str
    prompt_version: str
    model: str
    latency_s: float
    total_tokens: int
    experiment: str
    # None when the model answered but the run could not be recorded.
    run_id: str | None


def _render(body: PromptRunRequest, tenant_id: str | None) -> tuple[registry.PromptTemplate, str]:
    # The name is checked against the registry's own list first, so a client-supplied name only ever
    # reaches the registry as one of the organization's own or the platform's templates (never an
    # agent's instructions, which the registry lists apart).
    not_found = HTTPException(status_code=404, detail="Unknown prompt template.")
    if body.prompt_name not in registry.list_all(tenant_id):
        raise not_found
    try:
        template = registry.get(body.prompt_name, tenant_id=tenant_id)
    except KeyError as exc:
        # The persona_* files are system prompts: listed by the registry, but with no template.
        raise not_found from exc
    unknown = sorted(set(body.variables) - set(template.variables))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown variables: {', '.join(unknown)}.")
    missing = [name for name in template.variables if not body.variables.get(name, "").strip()]
    if missing:
        raise HTTPException(status_code=422, detail=f"Fill in: {', '.join(missing)}.")
    try:
        return template, template.render(body.variables)
    except Exception as exc:
        # A template the sandbox refuses, or that fails on the values given: the caller's to fix, not a server error.
        raise HTTPException(
            status_code=422, detail=f"The template cannot be rendered: {exc}"
        ) from exc


def _record_run(
    settings: Settings,
    tenant_id: str | None,
    *,
    run_name: str | None,
    prompt_name: str,
    prompt_version: str,
    model: str,
    prompt: str,
    answer: str,
    latency_s: float,
    total_tokens: int,
    request_id: str,
    user_id: str,
    user_email: str | None = None,
) -> str | None:
    """Record one finished prompt run in the organization's Prompt Lab experiment.

    A single synchronous burst after the model has answered (see ``org_experiment``). Only redacted
    text is stored. The caller already has the answer, so a tracking failure is logged and reported
    as ``run_id = None`` rather than failing the request.
    """
    try:
        with (
            org_experiment(settings, tenant_id, EXPERIMENT_PROMPT_LAB) as (_, experiment_id),
            mlflow.start_run(
                experiment_id=experiment_id,
                run_name=run_name or prompt_name,
                tags={
                    "application": "prompt-lab",
                    "user_id": user_id,
                    **({"user.email": user_email} if user_email else {}),
                    "request.id": request_id,
                },
            ) as run,
        ):
            mlflow.log_params(
                {"model": model, "prompt_name": prompt_name, "prompt_version": prompt_version}
            )
            mlflow.log_metrics(
                {"latency_s": round(latency_s, 3), "total_tokens": float(total_tokens)}
            )
            mlflow.log_text(redact_sensitive_info(prompt).redacted_text, "prompt.txt")
            mlflow.log_text(redact_sensitive_info(answer).redacted_text, "response.txt")
            return run.info.run_id
    except Exception:
        logger.exception("prompt-lab: could not record the run in MLflow (request %s)", request_id)
        return None


@router.post(
    "/run",
    response_model=PromptRunResponse,
    dependencies=[Depends(require(Action.PROMPT_RUN))],
)
def run_prompt_template(
    body: PromptRunRequest,
    request: Request,
    settings: Annotated[Settings, Depends(model_settings_dependency)],
    llm_client: Annotated[OpenAI, Depends(llm_client_dependency)],
    tracker: Annotated[TokenBudgetTracker | None, Depends(budget_tracker_dependency)],
) -> PromptRunResponse:
    try:
        model = resolve_llm_model(body.model, settings)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    enforce_limits(request, None, tracker)  # the prompt lab is in no workspace
    tenant_id = getattr(request.state, "tenant_id", None)
    template, rendered = _render(body, tenant_id)
    request_id = getattr(request.state, "request_id", "unknown")
    user_id = getattr(request.state, "user_id", "anonymous")

    # Resolve (and if need be create) the organization's experiment before the model is asked: a
    # run that cannot be recorded is not made. A deleted experiment raises
    # ExperimentUnavailableError, which the app answers with a 503 and a reference.
    with org_experiment(settings, tenant_id, EXPERIMENT_PROMPT_LAB):
        logger.debug("prompt-lab: resolved experiment for request %s", request_id)

    started = time.perf_counter()
    try:
        response = llm_client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": rendered}]
        )
    except Exception as exc:
        problem = provider_problem(exc)
        if problem is not None:  # busy or not answering: told so, with a time to retry
            logger.warning("prompt-lab: the model is %s (request %s)", problem.kind, request_id)
            raise HTTPException(
                status_code=problem.status,
                detail=problem.message,
                headers={"Retry-After": str(problem.retry_after)},
            ) from exc
        # The reason stays in the server log; the client gets a reference to look it up by.
        logger.exception("prompt-lab: model call failed (request %s)", request_id)
        raise HTTPException(
            status_code=502, detail=f"The model call failed. Reference: {request_id}"
        ) from exc
    latency_s = time.perf_counter() - started

    if not response.choices:
        raise HTTPException(
            status_code=502, detail=f"The model returned no choices. Reference: {request_id}"
        )
    answer = response.choices[0].message.content or ""
    total_tokens = response.usage.total_tokens if response.usage else 0
    record_tokens(
        tracker,
        user_id,
        total_tokens,
        request_id,
        tenant_id,
        usage=event_for_call(
            settings,
            tenant_id=tenant_id,
            user_id=user_id,
            model=model,
            source="prompt_lab",
            input_tokens=getattr(response.usage, "prompt_tokens", None),
            output_tokens=getattr(response.usage, "completion_tokens", None),
            total_tokens=total_tokens,
        ),
    )
    run_id = _record_run(
        settings,
        tenant_id,
        run_name=body.run_name,
        prompt_name=template.name,
        prompt_version=template.version,
        model=model,
        prompt=rendered,
        answer=answer,
        latency_s=latency_s,
        total_tokens=total_tokens,
        request_id=request_id,
        user_id=user_id,
        user_email=user_email(request),
    )
    return PromptRunResponse(
        answer=answer,
        rendered_prompt=rendered,
        prompt_name=template.name,
        prompt_version=template.version,
        model=model,
        latency_s=round(latency_s, 3),
        total_tokens=total_tokens,
        experiment=EXPERIMENT_PROMPT_LAB,
        run_id=run_id,
    )
