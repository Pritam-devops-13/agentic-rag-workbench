"""Evaluating an agent version before it goes live: run it and the live version on the same questions, score both.

An administrator picks a staged version and a set of questions. Each question is answered by the candidate and by the
version that is live now, through the real supervisor graph, and each answer is graded by the judge. What comes out is
a small summary per version (mean score, pass rate, tokens, steps, failures) and a paired comparison. It is kept on the
agent version itself, as the ``eval.summary`` tag, so the agent's versions table and the promote confirmation can show
it without another store; the full per-question detail lives in the MLflow run and the traces the evaluation made.

By default the policy is **warn, never block**: a lower score or more failures produces a warning that the promote step
shows, and the administrator decides. An operator can turn on a gate (``AGENT_PROMOTION_GATE=require_eval``): then a
version that is not better than a floor (``check_gate``) is refused unless the administrator gives a reason, which is
recorded on the version (agents/admin.py). A score also goes out of date: it was measured against one live version and one
set of stage prompt versions, and ``view_from_tag`` says when either has since moved; an out-of-date score does not pass
the gate.

This module is pure (no MLflow, no model): the job handler passes in what runs and what judges.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from ai_engineer_lab.prompts.provenance import stale_prompts, versions_from_tags

logger = logging.getLogger(__name__)

SUMMARY_TAG = "eval.summary"
SUMMARY_VERSION = 1

MAX_CASES = 20
MAX_QUESTION_CHARS = 2000
# Both versions together, over every question. A question that starts after the total passed this is not run.
TOKEN_CAP = 150_000
# Scores are 0 to 1. A pair closer than this is a tie, and a mean this far down is worth a warning.
TIE_MARGIN = 0.05
WARN_DROP = 0.05
SMALL_SAMPLE = 5
PASS_SCORE = 0.6  # the judge's own pass line (3 of 5)
_MAX_TAG_CHARS = 2500

Runner = Callable[[str, int], Mapping[str, Any]]  # (question, agent version) -> the supervisor's final state
# (question, answer) -> something with ``score`` (0 to 1), ``label`` and ``rationale``: the judge's JudgeVerdict.
Judge = Callable[[str, str], Any]

# Errors that say the model or the network is unavailable, not that the agent answered badly. They end the attempt (so
# the job is retried, from the question it reached) instead of being scored: an outage must not make a version look bad.
UNAVAILABLE: tuple[type[BaseException], ...] = (ConnectionError, TimeoutError, OSError)


def run_one(
    question: str,
    version: int,
    run: Runner,
    judge: Judge,
    unavailable: tuple[type[BaseException], ...] = UNAVAILABLE,
) -> dict[str, Any]:
    """One version answering one question, then graded. A failure of the agent is a result, not an exception.

    Only an ``unavailable`` error (the model or network is down) is raised, so that it is retried rather than scored.

    A run that raises or answers nothing counts as a failure with score 0. If only the judge fails the answer is left
    unscored (``score`` None), so a flaky judge cannot make a version look worse than the other."""
    row: dict[str, Any] = {
        "question": question,
        "version": version,
        "answer": "",
        "tokens": 0,
        "steps": 0,
        "failed": False,
        "error": "",
        "score": None,
        "label": None,
        "rationale": "",
    }
    try:
        state = run(question, version)
    except unavailable:
        raise
    except Exception as exc:
        logger.warning("evaluation run of version %s failed: %s", version, exc)
        row.update(failed=True, error=f"{type(exc).__name__}: {exc}"[:300], score=0.0, label="fail")
        return row
    answer = str(state.get("final_answer") or "").strip()
    row.update(
        answer=answer,
        tokens=int(state.get("total_tokens") or 0),
        steps=len(state.get("trace") or []),
    )
    if not answer:
        row.update(failed=True, error="no answer", score=0.0, label="fail")
        return row
    try:
        grade = judge(question, answer)
    except unavailable:
        raise
    except Exception as exc:
        logger.warning("the judge failed on version %s: %s", version, exc)
        row["error"] = f"judge: {type(exc).__name__}"[:300]
        return row
    row.update(score=float(grade.score), label=grade.label, rationale=grade.rationale[:500])
    return row


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The summary of one version's rows."""
    scored = [row["score"] for row in rows if row["score"] is not None]
    n = len(rows)
    return {
        "n": n,
        "scored": len(scored),
        "failures": sum(1 for row in rows if row["failed"]),
        "mean_score": round(sum(scored) / len(scored), 3) if scored else None,
        "pass_rate": round(sum(1 for s in scored if s >= PASS_SCORE) / len(scored), 3) if scored else None,
        "mean_tokens": round(sum(row["tokens"] for row in rows) / n) if n else 0,
        "mean_steps": round(sum(row["steps"] for row in rows) / n, 1) if n else 0.0,
    }


def compare(candidate: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> dict[str, Any]:
    """Question by question, who did better. Only questions both versions answered and were scored on count."""
    if len(candidate) != len(baseline):
        logger.warning(
            "comparing evaluation runs of unequal length (%s vs %s); pairing up to the shorter list",
            len(candidate),
            len(baseline),
        )
    wins = losses = ties = 0
    for mine, theirs in zip(candidate, baseline, strict=False):
        if mine.get("question") != theirs.get("question"):
            raise ValueError(
                f"misaligned evaluation rows: candidate question {mine.get('question')!r} != baseline {theirs.get('question')!r}"
            )
        if mine["score"] is None or theirs["score"] is None:
            continue
        gap = mine["score"] - theirs["score"]
        if gap > TIE_MARGIN:
            wins += 1
        elif gap < -TIE_MARGIN:
            losses += 1
        else:
            ties += 1
    return {"wins": wins, "losses": losses, "ties": ties}


def warnings_for(
    candidate: dict[str, Any],
    baseline: dict[str, Any] | None,
    *,
    planned: int,
    delta: float | None,
) -> list[str]:
    """What the promote step should tell the person. Nothing here stops a promotion."""
    found: list[str] = []
    if candidate["n"] < planned:
        found.append(f"Stopped early at the token limit: {candidate['n']} of {planned} questions were run.")
    if candidate["scored"] == 0:
        found.append("None of the answers could be scored, so there is no score to compare.")
    elif baseline is None:
        found.append("There is no other live version to compare with; this is the score alone.")
    else:
        if delta is not None and delta <= -WARN_DROP:
            found.append(
                f"The average score is {abs(delta):.2f} lower than the live version "
                f"({candidate['mean_score']:.2f} against {baseline['mean_score']:.2f})."
            )
        if candidate["failures"] > baseline["failures"]:
            found.append(
                f"It failed on {candidate['failures']} question(s); the live version failed on {baseline['failures']}."
            )
    if candidate["n"] < SMALL_SAMPLE:
        found.append(f"Only {candidate['n']} question(s): too few to rely on the difference.")
    return found


@dataclass(frozen=True)
class GatePolicy:
    """What a version must show before it may be promoted when the gate is on. The defaults are the figures the warnings use."""

    min_score: float = PASS_SCORE  # the lowest average score (0 to 1) that is let through
    max_drop: float = WARN_DROP  # the most the average may be below the live version's (a drop of more than this is refused)
    min_questions: int = SMALL_SAMPLE  # the fewest questions that make a score worth anything


@dataclass(frozen=True)
class GateResult:
    passed: bool
    reasons: tuple[str, ...] = ()


def check_gate(view: EvaluationView | None, policy: GatePolicy | None = None) -> GateResult:
    """Whether a version's latest evaluation is good enough to promote it, and every reason when it is not.

    Everything that is wrong is listed, not just the first: a person who runs the evaluation again should fix them in one go.
    A version with no evaluation, or one whose score no longer describes what is live (``out_of_date``), does not pass:
    a gate that passed on a number measured against something else would say "evaluated" and mean nothing."""
    policy = policy or GatePolicy()
    if view is None:
        return GateResult(False, ("It has not been evaluated.",))
    found: list[str] = [f"The evaluation is out of date: {note}" for note in view.out_of_date]
    mine = view.candidate
    if mine.n < policy.min_questions:
        found.append(f"Only {mine.n} question(s) were run; at least {policy.min_questions} are needed.")
    if mine.scored == 0 or mine.mean_score is None:
        found.append("None of the answers could be scored.")
    else:
        if mine.mean_score < policy.min_score:
            found.append(f"The average score is {mine.mean_score:.2f}; at least {policy.min_score:.2f} is needed.")
        if view.baseline is not None and view.delta is not None and -view.delta > policy.max_drop:
            found.append(
                f"The average score is {abs(view.delta):.2f} below the live version's "
                f"({mine.mean_score:.2f} against {view.baseline.mean_score:.2f}); more than {policy.max_drop:.2f} is refused."
            )
    if view.baseline is not None and mine.failures > view.baseline.failures:
        found.append(f"It failed on {mine.failures} question(s); the live version failed on {view.baseline.failures}.")
    return GateResult(not found, tuple(found))


def build_summary(
    *,
    agent: str,
    version: int,
    baseline_version: int | None,
    candidate_rows: list[dict[str, Any]],
    baseline_rows: list[dict[str, Any]],
    planned: int,
    provenance: Mapping[str, str],
    run_id: str | None,
    job_id: str,
    finished_at: datetime | None = None,
    config: Mapping[str, Any] | None = None,
    experiment_id: str | None = None,
) -> dict[str, Any]:
    """Everything the versions table needs, small enough to be a registry tag (no per-question text).

    ``config`` is what the agent ran under besides its text (``manifest.agent_config``); an evaluation recorded without it
    (an older one) is never called out of date on that account, because nothing says what it measured."""
    mine = metrics(candidate_rows)
    theirs = metrics(baseline_rows) if baseline_version is not None else None
    delta = None
    paired = {"wins": 0, "losses": 0, "ties": 0}
    if theirs is not None and mine["mean_score"] is not None and theirs["mean_score"] is not None:
        delta = round(mine["mean_score"] - theirs["mean_score"], 3)
        paired = compare(candidate_rows, baseline_rows)
    summary: dict[str, Any] = {
        "v": SUMMARY_VERSION,
        "agent": agent,
        "version": version,
        "baseline_version": baseline_version,
        "at": (finished_at or datetime.now(UTC)).isoformat(timespec="seconds"),
        "planned": planned,
        "candidate": mine,
        "baseline": theirs,
        "delta": delta,
        **paired,
        "stage": versions_from_tags(provenance),
        "model": provenance.get("eval.model"),
        "config": dict(config) if config else None,
        "run_id": run_id,
        "job_id": job_id,
        "warnings": warnings_for(mine, theirs, planned=planned, delta=delta),
    }
    if experiment_id is not None:
        summary["experiment_id"] = experiment_id
    return summary


def _dumps_compact(data: Mapping[str, Any]) -> str:
    return json.dumps(data, separators=(",", ":"), sort_keys=True)


def to_tag(summary: Mapping[str, Any]) -> str:
    """The summary as a valid JSON tag value within ``_MAX_TAG_CHARS``.

    If the payload is too long, shrinks warnings first and drops the stage snapshot only as a last resort so
    ``config`` (what the gate checks) is preserved. Never slices JSON mid-token."""
    raw = _dumps_compact(summary)
    if len(raw) <= _MAX_TAG_CHARS:
        return raw
    candidates = [
        {**summary, "warnings": [str(w)[:80] for w in summary.get("warnings", [])][:3]},
        {**summary, "warnings": []},
        {**summary, "warnings": [], "stage": None},
    ]
    for candidate in candidates:
        encoded = _dumps_compact(candidate)
        if len(encoded) <= _MAX_TAG_CHARS:
            return encoded
    raise ValueError(
        f"evaluation summary exceeds {_MAX_TAG_CHARS} characters even after trimming non-essential fields"
    )


class VersionMetrics(BaseModel):
    n: int
    scored: int
    failures: int
    mean_score: float | None
    pass_rate: float | None
    mean_tokens: int
    mean_steps: float


class EvaluationView(BaseModel):
    """What the API shows for one agent version's latest evaluation."""

    baseline_version: int | None
    finished_at: str
    planned: int
    candidate: VersionMetrics
    baseline: VersionMetrics | None
    delta: float | None
    wins: int
    losses: int
    ties: int
    # Said when the evaluation was made (a lower score, more failures, a small sample).
    warnings: list[str] = Field(default_factory=list)
    # Said now: the live version or a stage prompt has moved since, so the score describes something else.
    out_of_date: list[str] = Field(default_factory=list)
    run_id: str | None = None
    experiment_id: str | None = None
    job_id: str | None = None


def config_drift(
    recorded: Mapping[str, Any] | None, current: Mapping[str, Any] | None
) -> tuple[list[str], list[str]]:
    """How what an evaluation ran under differs from what the agent is now: ``(makes it out of date, only worth a warning)``.

    The endpoint, the definition and each tool's fingerprint change what the agent does. The code revision usually does not, and
    is "unknown" outside a built image, so it is a warning and only when both sides know theirs."""
    if not isinstance(recorded, Mapping) or not isinstance(current, Mapping):
        return [], []
    stale: list[str] = []
    if recorded.get("model") != current.get("model"):
        stale.append(
            f"it was measured on model {recorded.get('model') or 'unknown'} and the agent runs on {current.get('model')} now."
        )
    if recorded.get("spec") != current.get("spec"):
        stale.append("the agent's definition is not the one that was measured.")
    was_tools, now_tools = recorded.get("tools") or {}, current.get("tools") or {}
    for tool in sorted(set(was_tools) | set(now_tools)):
        if tool not in was_tools:
            stale.append(f"tool {tool} was not available when this was measured.")
        elif tool not in now_tools:
            stale.append(f"tool {tool} was available when this was measured and is not now.")
        elif was_tools[tool] != now_tools[tool]:
            stale.append(f"tool {tool} was changed after this was measured.")
    notes: list[str] = []
    was_code, now_code = recorded.get("code"), current.get("code")
    if was_code and now_code and "unknown" not in (was_code, now_code) and was_code != now_code:
        notes.append(f"Measured on code {was_code}; the code is {now_code} now.")
    return stale, notes


def view_from_tag(
    raw: str | None,
    *,
    version: int,
    live_version: int | None,
    current_stage: Mapping[str, str] | None,
    current_config: Mapping[str, Any] | None = None,
) -> EvaluationView | None:
    """The evaluation recorded on a version, or None when there is none or it cannot be read.

    ``out_of_date`` compares what the score was measured against with what is true now: the version that was live
    (a promotion since makes the comparison one between two other versions) and each stage prompt's version. When
    ``current_stage`` is None the stage comparison is skipped rather than guessed.

    ``current_config`` (``manifest.agent_config`` of the version now) is compared with what the evaluation recorded: another
    endpoint, definition or tool means the score describes something else (``out_of_date``, which blocks the gate); another code
    revision alone is only a warning, because every deploy changes it and no evaluation would ever stay valid. With either side
    missing, nothing is compared."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("v") != SUMMARY_VERSION or int(data["version"]) != version:
            return None
        out_of_date: list[str] = []
        baseline_version = data.get("baseline_version")
        if baseline_version is not None and live_version is not None and live_version != baseline_version:
            out_of_date.append(f"Version {live_version} is live now; this was compared with version {baseline_version}.")
        recorded_stage = data.get("stage")
        if current_stage is not None and recorded_stage is not None:
            for name, (was, now) in stale_prompts(recorded_stage, current_stage).items():
                out_of_date.append(f"{name} was {was or 'absent'} when this was measured and is {now or 'absent'} now.")
        warnings = [str(w) for w in data.get("warnings", [])]
        drift, revision_note = config_drift(data.get("config"), current_config)
        out_of_date.extend(drift)
        warnings.extend(revision_note)
        return EvaluationView(
            baseline_version=baseline_version,
            finished_at=str(data["at"]),
            planned=int(data["planned"]),
            candidate=VersionMetrics(**data["candidate"]),
            baseline=VersionMetrics(**data["baseline"]) if data.get("baseline") else None,
            delta=data.get("delta"),
            wins=int(data.get("wins", 0)),
            losses=int(data.get("losses", 0)),
            ties=int(data.get("ties", 0)),
            warnings=warnings,
            out_of_date=out_of_date,
            run_id=data.get("run_id"),
            experiment_id=data.get("experiment_id"),
            job_id=data.get("job_id"),
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("an agent evaluation tag could not be read: %s", exc)
        return None
