"""Code-based metrics for evaluating LLM responses.

Note: ``MODEL_COSTS`` below is a legacy offline estimate that treats unknown models as ``0.0``.
Production pricing uses ``ai_engineer_lab.core.pricing`` (which returns ``None`` for unpriced models).
"""
from __future__ import annotations

from dataclasses import dataclass

from ai_engineer_lab.core.costing import estimate_cost_usd
from ai_engineer_lab.evaluation.scorers import (
    contains_hedging,
    has_code_block,
    response_length_words,
)

DEFAULT_MODEL = "llama3.2:1b"

# Cost per 1k tokens for common models
MODEL_COSTS = {
    "gpt-4": {"input": 0.03, "output": 0.06},
    "gpt-3.5-turbo": {"input": 0.0005, "output": 0.0015},
    DEFAULT_MODEL: {"input": 0.0, "output": 0.0},  # Local, free
}


def calculate_cost(model: str, tokens: int) -> float:
    """Calculate cost for tokens using a model."""
    if model not in MODEL_COSTS:
        return 0.0  # Unknown model, assume free

    costs = MODEL_COSTS[model]
    if costs["input"] == 0 and costs["output"] == 0:
        return 0.0  # Local model, free

    # Estimate: assume 30% input, 70% output tokens
    input_tokens = int(tokens * 0.3)
    output_tokens = int(tokens * 0.7)

    return estimate_cost_usd(
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
        input_cost_per_1k_tokens=costs["input"],
        output_cost_per_1k_tokens=costs["output"],
    )


@dataclass(frozen=True)
class ResponseMetrics:
    """Metrics for a single LLM response."""
    response: str
    length_words: int
    has_code: bool
    has_hedging: bool
    latency_seconds: float
    tokens: int
    cost_usd: float

    @classmethod
    def from_response(
        cls,
        response: str,
        latency_seconds: float,
        tokens: int,
        model: str = DEFAULT_MODEL,
    ) -> ResponseMetrics:
        """Create metrics from a response and metadata.

        Args:
            response: The LLM response text
            latency_seconds: How long the response took
            tokens: Total tokens used
            model: Model name for cost calculation

        Returns:
            ResponseMetrics with all calculated scores
        """
        return cls(
            response=response,
            length_words=response_length_words(response),
            has_code=has_code_block(response),
            has_hedging=contains_hedging(response),
            latency_seconds=latency_seconds,
            tokens=tokens,
            cost_usd=calculate_cost(model, tokens),
        )

    def to_dict(self) -> dict:
        """Convert to dict for MLflow logging."""
        return {
            "length_words": self.length_words,
            "has_code": int(self.has_code),
            "has_hedging": int(self.has_hedging),
            "latency_seconds": self.latency_seconds,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
        }


def score_response(
    response: str,
    latency_seconds: float,
    tokens: int,
    model: str = DEFAULT_MODEL,
) -> ResponseMetrics:
    """Convenience function to score a response.

    Args:
        response: The LLM response text
        latency_seconds: How long the response took
        tokens: Total tokens used
        model: Model name for cost calculation

    Returns:
        ResponseMetrics with all scores
    """
    return ResponseMetrics.from_response(
        response=response,
        latency_seconds=latency_seconds,
        tokens=tokens,
        model=model,
    )
