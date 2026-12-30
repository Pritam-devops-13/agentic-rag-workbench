"""Runs the canonical agent's real router against a
labeled tool-selection dataset and checks aggregate accuracy.

Same gating convention as test_real_chat.py: opt-in via
ENABLE_REAL_LLM_TESTS=true, skips gracefully if Ollama isn't reachable.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.llm]

DATASET_PATH = (
    Path(__file__).parent.parent.parent / "data" / "eval_sets" / "tool_selection_baseline.json"
)

# Starting threshold — the router isn't expected to be perfect on a small
# local model; adjust once you have a real baseline to tune against.
MIN_ACCURACY = 0.6


def _require_real_llm_tests() -> None:
    if os.getenv("ENABLE_REAL_LLM_TESTS") != "true":
        pytest.skip("Set ENABLE_REAL_LLM_TESTS=true to run real LLM tests")


def _require_gateway_reachable() -> None:
    from ai_engineer_lab.clients.llm import get_llm_client, get_llm_model

    try:
        get_llm_client().chat.completions.create(
            model=get_llm_model(),
            messages=[{"role": "user", "content": "Reply OK"}],
            max_tokens=1,
        )
    except Exception as exc:
        pytest.skip(f"MLflow Gateway endpoint isn't reachable: {exc}")


def test_router_tool_selection_accuracy() -> None:
    _require_real_llm_tests()
    _require_gateway_reachable()

    from ai_engineer_lab.evaluation.classification_scorers import classification_accuracy
    from ai_engineer_lab.graphs.agent import run_agent

    with open(DATASET_PATH) as f:
        dataset = json.load(f)

    results = []
    for row in dataset:
        state = run_agent(row["question"], experiment_name="classification-accuracy-test")
        score = classification_accuracy(state.get("selected_tool", ""), row["expected_tool"])
        results.append(score)
        print(f"{row['question']!r}: {score.explanation}")

    accuracy = sum(1 for r in results if r.correct) / len(results)
    print(f"Accuracy: {accuracy:.2%} ({sum(1 for r in results if r.correct)}/{len(results)})")

    assert accuracy >= MIN_ACCURACY, (
        f"router tool-selection accuracy {accuracy:.2%} is below the {MIN_ACCURACY:.0%} threshold"
    )
