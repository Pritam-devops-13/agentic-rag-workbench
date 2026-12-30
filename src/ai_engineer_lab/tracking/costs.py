"""Project monthly spend and growth projections from daily usage."""
from __future__ import annotations

import math
from dataclasses import dataclass

from ai_engineer_lab.core._types import is_real_int, is_real_number
from ai_engineer_lab.core.costing import estimate_cost_usd

# Matches src/ai_engineer_lab/evaluation/basic_scorers.py's MODEL_COSTS["llama3.2:1b"] — free by default
# since this project runs locally on Ollama. Pass real per-1k prices for a
# paid deployment (e.g. Azure OpenAI).
DEFAULT_INPUT_COST_PER_1K = 0.0
DEFAULT_OUTPUT_COST_PER_1K = 0.0

DEFAULT_DAYS_PER_MONTH = 30
DEFAULT_GROWTH_MULTIPLIER = 10


@dataclass(frozen=True)
class CostProjection:
    """Projected spend from one day's token usage."""

    daily_tokens: int
    daily_cost_usd: float
    monthly_cost_usd: float
    monthly_cost_at_10x_usd: float


def project_monthly_cost(
    daily_tokens: int,
    *,
    input_cost_per_1k: float = DEFAULT_INPUT_COST_PER_1K,
    output_cost_per_1k: float = DEFAULT_OUTPUT_COST_PER_1K,
    days_per_month: int = DEFAULT_DAYS_PER_MONTH,
    growth_multiplier: int = DEFAULT_GROWTH_MULTIPLIER,
) -> CostProjection:
    """Project monthly spend from one day's token count, plus a growth scenario.

    ``daily_tokens`` is split evenly as a prompt/completion stand-in, since
    the API's chars/4 usage estimate doesn't distinguish the two.
    """
    if not is_real_int(daily_tokens) or daily_tokens < 0:
        raise ValueError("daily_tokens cannot be negative")
    if not is_real_int(days_per_month) or days_per_month < 1:
        raise ValueError("days_per_month must be at least 1")
    if not is_real_int(growth_multiplier) or growth_multiplier < 0:
        raise ValueError("growth_multiplier cannot be negative")
    for label, rate in (
        ("input_cost_per_1k", input_cost_per_1k),
        ("output_cost_per_1k", output_cost_per_1k),
    ):
        if not is_real_number(rate) or not math.isfinite(rate) or rate < 0:
            raise ValueError(f"{label} must be a non-negative finite number")

    half_tokens = daily_tokens // 2
    daily_cost = estimate_cost_usd(
        prompt_tokens=half_tokens,
        completion_tokens=daily_tokens - half_tokens,
        input_cost_per_1k_tokens=input_cost_per_1k,
        output_cost_per_1k_tokens=output_cost_per_1k,
    )
    monthly_cost = daily_cost * days_per_month

    return CostProjection(
        daily_tokens=daily_tokens,
        daily_cost_usd=round(daily_cost, 4),
        monthly_cost_usd=round(monthly_cost, 4),
        monthly_cost_at_10x_usd=round(monthly_cost * growth_multiplier, 4),
    )
