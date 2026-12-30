"""The kinds of job a client may ask for with ``POST /jobs``.

A spec says which lane a job runs in, which permission its creator needs (on top of creating jobs at all) and
how to validate its parameters. Document ingestion is not here: it is created by the upload route, which has
the file. Test types exist only when ``JOBS_ENABLE_TEST_HANDLERS`` is set, so they cannot be requested on a
production deployment.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ai_engineer_lab.agents.evaluation import MAX_CASES, MAX_QUESTION_CHARS
from ai_engineer_lab.agents.spec import NAME_PATTERN
from ai_engineer_lab.authz.actions import Action
from ai_engineer_lab.core._types import is_real_int
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.lanes import Lane
from ai_engineer_lab.jobs.repository import JobRepository


class InvalidParams(ValueError):
    """The parameters are unacceptable; the message is safe to show to the caller."""


@dataclass(frozen=True)
class JobSpec:
    job_type: str
    lane: Lane
    action: Action  # what the caller must be allowed to do to create a job of this type
    validate: Callable[[dict[str, Any]], dict[str, Any]]
    deadline_seconds: float | None = None
    # Refuses a job that would collide with one already in flight: (repository, tenant, validated params) ->
    # an explanation for the caller, or None. The API answers 409.
    conflict: Callable[[JobRepository, str, dict[str, Any]], str | None] | None = None


MAX_PARAMS_BYTES = 64 * 1024
JOB_EVAL_JUDGE = "eval.judge"
JOB_EVAL_AGENT = "eval.agent"
JOB_EVAL_PROMPT = "eval.prompt"


def _check_size(params: dict[str, Any]) -> None:
    try:
        size = len(json.dumps(params))
    except (TypeError, ValueError) as exc:
        raise InvalidParams("The parameters must be plain JSON.") from exc
    if size > MAX_PARAMS_BYTES:
        raise InvalidParams(f"The parameters are larger than {MAX_PARAMS_BYTES // 1024} KiB.")


def _echo(params: dict[str, Any]) -> dict[str, Any]:
    _check_size(params)
    return params


def _reject_unknown(params: dict[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise InvalidParams(f"Unknown parameter(s): {', '.join(unknown)}.")


def _whole_number(value: Any, *, minimum: int = 1, maximum: int, message: str) -> int:
    if not is_real_int(value) or not minimum <= value <= maximum:
        raise InvalidParams(message)
    return value


def _trimmed_str(value: Any, field: str, *, max_len: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise InvalidParams(f"{field} must be a non-empty string.")
    return value.strip()


def _active_conflict(
    repository: JobRepository,
    tenant_id: str,
    job_type: str,
    field: str,
    value: Any,
    message: str,
) -> str | None:
    for job in repository.list_jobs(
        tenant_id=tenant_id, active_only=True, job_type=job_type, limit=200
    ):
        if job.payload.get(field) == value:
            return message
    return None


def _sleep(params: dict[str, Any]) -> dict[str, Any]:
    raw_seconds = params.get("seconds", 1)
    if isinstance(raw_seconds, bool):
        raise InvalidParams("seconds must be a number.")
    try:
        seconds = float(raw_seconds)
    except (TypeError, ValueError) as exc:
        raise InvalidParams("seconds must be a number.") from exc
    if not 0 <= seconds <= 120:
        raise InvalidParams("seconds must be between 0 and 120.")
    return {"seconds": seconds}


_RUN_ID_MAX = 200


def _run_name(value: Any, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _RUN_ID_MAX
        or value != value.strip()
        or not value.isprintable()
    ):
        raise InvalidParams(
            f"{field} must be 1-{_RUN_ID_MAX} printable characters without leading or trailing spaces."
        )
    return value


def _judge(params: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(params, {"run_id", "max_results", "baseline_run_id"})
    run_id = _run_name(params.get("run_id"), "run_id")
    max_results = _whole_number(
        params.get("max_results", 500),
        minimum=1,
        maximum=1000,
        message="max_results must be a whole number from 1 to 1000.",
    )
    validated: dict[str, Any] = {
        "title": f"Judge run {run_id}",
        "run_id": run_id,
        "max_results": max_results,
    }
    if params.get("baseline_run_id") is not None:
        validated["baseline_run_id"] = _run_name(params["baseline_run_id"], "baseline_run_id")
    return validated


def _judge_conflict(
    repository: JobRepository, tenant_id: str, params: dict[str, Any]
) -> str | None:
    """Two runs under one name would write the same verdict rows, so a name is held while its job is unfinished."""
    return _active_conflict(
        repository,
        tenant_id,
        JOB_EVAL_JUDGE,
        "run_id",
        params["run_id"],
        f"A judge run named {params['run_id']!r} is already in progress. "
        "Wait for it, cancel it, or choose another name.",
    )


_AGENT_NAME = re.compile(NAME_PATTERN)


def _agent_eval(params: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(params, {"agent", "version", "questions"})
    agent = params.get("agent")
    if not isinstance(agent, str) or not _AGENT_NAME.fullmatch(agent):
        raise InvalidParams("agent must be an agent's name.")
    version = _whole_number(
        params.get("version"),
        minimum=1,
        maximum=1_000_000,
        message="version must be a whole number of 1 or more.",
    )
    raw = params.get("questions")
    if not isinstance(raw, list) or not raw:
        raise InvalidParams("questions must be a list with at least one question.")
    questions: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise InvalidParams("every question must be text.")
        text = item.strip()
        if not text:
            continue
        if len(text) > MAX_QUESTION_CHARS:
            raise InvalidParams(f"a question is longer than {MAX_QUESTION_CHARS} characters.")
        if text not in seen:
            seen.add(text)
            questions.append(text)
    if not questions:
        raise InvalidParams("questions must include at least one that is not empty.")
    if len(questions) > MAX_CASES:
        raise InvalidParams(f"at most {MAX_CASES} questions can be evaluated at once.")
    return {
        "title": f"Evaluate {agent} v{version}",
        "agent": agent,
        "version": version,
        "questions": questions,
    }


def _agent_eval_conflict(repository: JobRepository, tenant_id: str, params: dict[str, Any]) -> str | None:
    """One evaluation of an agent at a time: two would measure the same versions twice and race to write the tag."""
    return _active_conflict(
        repository,
        tenant_id,
        JOB_EVAL_AGENT,
        "agent",
        params["agent"],
        f"An evaluation of {params['agent']!r} is already running. Wait for it or cancel it.",
    )


_PROMPT_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")


def _prompt_eval(params: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(params, {"prompt_name", "dataset_name", "dataset_id", "version", "model"})
    prompt_name = params.get("prompt_name")
    if not isinstance(prompt_name, str) or not _PROMPT_NAME.fullmatch(prompt_name):
        raise InvalidParams("prompt_name must be a valid prompt template name.")
    dataset_name = params.get("dataset_name")
    if not isinstance(dataset_name, str) or not _PROMPT_NAME.fullmatch(dataset_name):
        raise InvalidParams("dataset_name must be a valid dataset name.")
    validated: dict[str, Any] = {
        "title": f"Evaluate prompt {prompt_name} on {dataset_name}",
        "prompt_name": prompt_name,
        "dataset_name": dataset_name,
    }
    if params.get("dataset_id") is not None:
        validated["dataset_id"] = _trimmed_str(params["dataset_id"], "dataset_id")
    if params.get("version") is not None:
        version = _whole_number(
            params["version"],
            minimum=1,
            maximum=1_000_000,
            message="version must be a whole number of 1 or more.",
        )
        validated["version"] = version
        validated["title"] = f"Evaluate prompt {prompt_name} v{version} on {dataset_name}"
    if params.get("model") is not None:
        validated["model"] = _trimmed_str(params["model"], "model")
    return validated


def _prompt_eval_conflict(repository: JobRepository, tenant_id: str, params: dict[str, Any]) -> str | None:
    """One active evaluation per prompt template per tenant."""
    return _active_conflict(
        repository,
        tenant_id,
        JOB_EVAL_PROMPT,
        "prompt_name",
        params["prompt_name"],
        f"An evaluation of prompt {params['prompt_name']!r} is already running. Wait for it or cancel it.",
    )


_TEST_SPECS = {
    "test.echo": JobSpec("test.echo", Lane.INGEST_FAST, Action.EVAL_RUN, _echo),
    "test.sleep": JobSpec("test.sleep", Lane.INGEST_FAST, Action.EVAL_RUN, _sleep),
}

# An evaluation reads up to 1000 chats and asks the model about each: minutes to an hour on a local model.
JUDGE_DEADLINE_SECONDS = 4 * 3600
# At most MAX_CASES questions, each asked twice and judged twice, one model call chain after another.
AGENT_EVAL_DEADLINE_SECONDS = 2 * 3600

_SPECS: dict[str, JobSpec] = {
    JOB_EVAL_JUDGE: JobSpec(
        JOB_EVAL_JUDGE,
        Lane.EVAL_JUDGE,
        Action.EVAL_RUN,
        _judge,
        deadline_seconds=JUDGE_DEADLINE_SECONDS,
        conflict=_judge_conflict,
    ),
    # Shares the judge's lane: both ask the same model, which the lane keeps to one job at a time.
    JOB_EVAL_AGENT: JobSpec(
        JOB_EVAL_AGENT,
        Lane.EVAL_JUDGE,
        Action.EVAL_RUN,
        _agent_eval,
        deadline_seconds=AGENT_EVAL_DEADLINE_SECONDS,
        conflict=_agent_eval_conflict,
    ),
    JOB_EVAL_PROMPT: JobSpec(
        JOB_EVAL_PROMPT,
        Lane.EVAL_JUDGE,
        Action.EVAL_RUN,
        _prompt_eval,
        deadline_seconds=AGENT_EVAL_DEADLINE_SECONDS,
        conflict=_prompt_eval_conflict,
    ),
}


def creatable_specs(settings: Settings) -> dict[str, JobSpec]:
    specs = dict(_SPECS)
    if settings.jobs_enable_test_handlers:
        specs.update(_TEST_SPECS)
    return specs
