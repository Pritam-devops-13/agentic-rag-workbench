"""CI evaluation quality gate: deterministic scorers only, no live LLM call.

This is a SCORER-REGRESSION gate, not a live-agent-quality gate: it scores a
fixed dataset of hand-written {question, output, expected_answer} rows with
The deterministic scorers (factuality/relevance/no_hedging — no LLM call
at all), so it catches regressions in the scoring logic itself, not drift in
a live model's actual behavior. A live-Ollama version was explicitly
declined for this project: it would need an Ollama service container plus a
multi-GB model pull on every PR — slow, heavy CI for a lab project.

Run from the repository root:

    PYTHONPATH=src python scripts/eval_gate.py

It also runs after `uv sync --frozen --extra dev`, since
`ai_engineer_lab` is then an installed package. The explicit source path
below permits a direct invocation from a fresh checkout as well.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent.parent))

from ai_engineer_lab.evaluation.mlflow_genai_eval import evaluate_dataset

DATASET_PATH = Path(__file__).parent.parent / "data" / "eval_sets" / "ci_baseline.json"

# Starting thresholds, verified against this exact dataset's real scores
# (factuality/mean=0.41, relevance/mean=0.47, no_hedging/mean=1.0) — adjust
# once you have a real baseline you'd rather tune against instead.
MIN_FACTUALITY_MEAN = 0.35
MIN_RELEVANCE_MEAN = 0.35
MIN_NO_HEDGING_MEAN = 0.8


def load_dataset() -> list[dict]:
    with open(DATASET_PATH) as f:
        return json.load(f)


def run_gate() -> None:
    data = load_dataset()
    result = evaluate_dataset(data, experiment_name="ci-eval-gate")
    metrics = result.metrics

    print("Eval gate metrics:")
    for key, value in sorted(metrics.items()):
        print(f"  {key}: {value}")

    checks = {
        "factuality/mean": (metrics.get("factuality/mean", 0.0), MIN_FACTUALITY_MEAN),
        "relevance/mean": (metrics.get("relevance/mean", 0.0), MIN_RELEVANCE_MEAN),
        "no_hedging/mean": (metrics.get("no_hedging/mean", 0.0), MIN_NO_HEDGING_MEAN),
    }

    failures = [
        f"{name}: {actual:.3f} < required {required:.3f}"
        for name, (actual, required) in checks.items()
        if actual < required
    ]
    if failures:
        raise AssertionError("Eval gate failed:\n  " + "\n  ".join(failures))

    print("Eval gate: PASS")


if __name__ == "__main__":
    run_gate()
