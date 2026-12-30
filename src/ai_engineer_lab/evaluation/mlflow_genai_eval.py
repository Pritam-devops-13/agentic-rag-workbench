"""Modern MLflow GenAI evaluation API (mlflow.genai.evaluate).

Bridges the custom code-based scorers into MLflow's modern
`mlflow.genai.evaluate()` framework using the `@scorer` decorator.

Why custom scorers instead of the built-in LLM-judge scorers
(Correctness, RelevanceToQuery, ...)?
  The built-in scorers call an LLM judge (OpenAI / Databricks). This project
  runs fully offline on Ollama, so we plug our own deterministic scorers into
  the same framework. The orchestration (mlflow.genai.evaluate) is identical —
  only the scorer internals differ.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

import mlflow
from mlflow import MlflowClient
from mlflow.entities import Feedback
from mlflow.entities.trace_location import MlflowExperimentLocation
from mlflow.genai import evaluate as genai_evaluate
from mlflow.genai import scorer
from mlflow.genai.evaluation.entities import EvaluationResult
from mlflow.tracing.provider import _MLFLOW_TRACE_USER_DESTINATION

from ai_engineer_lab.datasets.loader import DatasetPromptCombo
from ai_engineer_lab.evaluation._text import (
    as_text as _as_text,
)
from ai_engineer_lab.evaluation._text import (
    expected_text as _expected_text,
)
from ai_engineer_lab.evaluation._text import (
    extract_contexts,
)
from ai_engineer_lab.evaluation._text import (
    question_text as _question_text,
)
from ai_engineer_lab.evaluation.custom_scorers import (
    factuality_score,
    faithfulness_score,
    relevance_score,
)
from ai_engineer_lab.evaluation.scorers import contains_hedging, response_length_words
from ai_engineer_lab.evaluation.workspace_scope import process_wide_workspace
from ai_engineer_lab.prompts.registry import PromptTemplate

logger = logging.getLogger(__name__)


# ── pure scoring functions (unit-testable, no MLflow involved) ─────────────────

def score_factuality(outputs: Any, expectations: Any) -> float:
    """Factuality as token overlap vs expected answer (0.0-1.0)."""
    return factuality_score(_as_text(outputs), _expected_text(expectations)).score


def score_relevance(inputs: Any, outputs: Any) -> float:
    """Relevance as question-keyword coverage in the response (0.0-1.0)."""
    return relevance_score(_as_text(outputs), _question_text(inputs)).score


def score_no_hedging(outputs: Any) -> bool:
    """True when the response avoids hedging language."""
    return not contains_hedging(_as_text(outputs))


def score_response_words(outputs: Any) -> int:
    """Word count of the response."""
    return response_length_words(_as_text(outputs))


def score_faithfulness(inputs: Any, outputs: Any) -> float:
    """Groundedness of response claims against ``inputs['contexts']`` (0.0-1.0)."""
    return faithfulness_score(_as_text(outputs), extract_contexts(inputs)).score


# ── MLflow GenAI scorers (wrap the pure functions) ─────────────────────────────

@scorer
def factuality(outputs: Any, expectations: Any) -> Feedback:
    fact = factuality_score(_as_text(outputs), _expected_text(expectations))
    return Feedback(value=fact.score, rationale=fact.explanation)


@scorer
def relevance(inputs: Any, outputs: Any) -> Feedback:
    relev = relevance_score(_as_text(outputs), _question_text(inputs))
    return Feedback(value=relev.score, rationale=relev.explanation)


@scorer
def no_hedging(outputs: Any) -> bool:
    return score_no_hedging(outputs)


@scorer
def response_words(outputs: Any) -> int:
    return score_response_words(outputs)


@scorer
def faithfulness(inputs: Any, outputs: Any) -> Feedback:
    result = faithfulness_score(_as_text(outputs), extract_contexts(inputs))
    return Feedback(value=result.score, rationale=result.explanation)


DEFAULT_SCORERS = [factuality, relevance, no_hedging, response_words]


# ── orchestration ──────────────────────────────────────────────────────────────

def evaluate_dataset(
    data: list[dict],
    scorers: list | None = None,
    experiment_name: str = "genai-eval",
    predict_fn: Callable[..., Any] | None = None,
    experiment_id: str | None = None,
    workspace: str | None = None,
    provenance: Mapping[str, str] | None = None,
) -> EvaluationResult:
    """Run mlflow.genai.evaluate over a dataset.

    Args:
        data: List of rows. Each row is a dict with keys:
              - "inputs": dict like {"question": "..."} (or a string)
              - "outputs": the model response string (omit if predict_fn given)
              - "expectations": dict like {"expected_response": "..."}
        scorers: Scorers to apply (defaults to DEFAULT_SCORERS).
        experiment_name: MLflow experiment to log under, by name (CLI use).
        predict_fn: Optional function to generate outputs from inputs. When
                    provided, rows need only "inputs" (+ "expectations").
        experiment_id: Log under this experiment id instead of selecting one by name. The API
                    passes an organization's experiment, resolved inside its workspace.
        workspace: The workspace that experiment is in (None for the default workspace).
        provenance: Tags to put on the evaluation run saying what it ran under (``evaluation_provenance`` builds them:
                    the stage prompt versions, the prompt or agent version under test, the model). They are what makes a
                    score comparable with another, and what ``stale_prompts`` reads to say a score no longer applies.

    Returns:
        mlflow.genai EvaluationResult (has .metrics and .run_id).
    """
    def _run_eval() -> EvaluationResult:
        result = genai_evaluate(
            data=data,
            scorers=scorers or DEFAULT_SCORERS,
            predict_fn=predict_fn,
        )
        _record_provenance(result, provenance)
        return result

    if experiment_id is None:
        mlflow.set_experiment(experiment_name)
        return _run_eval()

    # mlflow.genai.evaluate() scores on worker threads it creates itself, which a context variable
    # does not reach (see src/ai_engineer_lab/evaluation/workspace_scope.py), so the workspace and the trace destination are
    # set process-wide for this one call and restored afterwards.
    with process_wide_workspace(workspace):
        mlflow.tracing.set_destination(MlflowExperimentLocation(experiment_id=experiment_id))
        try:
            with mlflow.start_run(experiment_id=experiment_id):
                return _run_eval()
        finally:
            _MLFLOW_TRACE_USER_DESTINATION.reset()


def _record_provenance(result: Any, provenance: Mapping[str, str] | None) -> None:
    """Tag the evaluation's run with what it ran under. The scores are already recorded, so a failure here is reported
    and not raised: the run is then merely less informative."""
    run_id = getattr(result, "run_id", None)
    if not provenance or not run_id:
        return
    try:
        client = MlflowClient()
        for key, value in provenance.items():
            client.set_tag(run_id, key, value)
    except Exception:
        logger.warning("evaluation run %s could not be tagged with its provenance", run_id, exc_info=True)


def build_rows_from_combo(combo: DatasetPromptCombo) -> list[dict]:
    """Convert a ``DatasetPromptCombo`` into ``evaluate()`` input rows.

    Produces rows with `inputs` and `expectations` only — pair with a
    `predict_fn` to generate `outputs`.
    """
    rows = []
    for record in combo.records:
        rows.append({
            "inputs": {"question": record.question},
            "expectations": {"expected_response": record.expected_answer},
        })
    return rows


def make_predict_fn(prompt_template: PromptTemplate) -> Callable[[str], str]:
    """Build a predict_fn that renders the template and calls the LLM.

    The returned function takes `question` and returns the model response.
    Requires Ollama (or configured LLM) to be running.

    ``prompt_template`` must be a ``PromptTemplate`` (e.g. ``combo.prompt_template``),
    not its raw ``.template`` string — versioned templates use Jinja2
    control flow (``{% if %}``/``{% for %}``), which only ``PromptTemplate.render()``
    understands. Plain ``str.format()`` breaks on any such template.

    The evaluate harness owns the active run and traces every prediction.
    """
    from ai_engineer_lab.clients.llm import get_llm_client
    from ai_engineer_lab.core.config import get_settings

    def predict_fn(question: str) -> str:
        rendered = prompt_template.render({"question": question})
        settings = get_settings()
        client = get_llm_client()
        response = client.chat.completions.create(
            model=settings.llm_model,
            messages=[{"role": "user", "content": rendered}],
        )
        return response.choices[0].message.content or ""

    return predict_fn
