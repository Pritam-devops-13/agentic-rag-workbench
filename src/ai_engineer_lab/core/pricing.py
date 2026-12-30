"""What a model call costs, from prices the operator configures (``LLM_PRICING``).

A price is per 1,000 tokens, in US dollars, for one model name as the gateway knows it. The arithmetic is
``costing.estimate_cost_usd`` (the formula the evaluation and the monthly projection already use).

A model with no configured price has an *unknown* cost, returned as ``None``. It is deliberately not zero: a paid
model that was never priced must not look free in a usage report. A local model is priced at 0 on purpose.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from ai_engineer_lab.core.costing import estimate_cost_usd


class ModelPrice(BaseModel):
    input_per_1k: float = Field(ge=0)
    output_per_1k: float = Field(ge=0)
    # What the provider charges per 1,000 web searches (10 on both Anthropic and OpenAI at the time of writing), for a model that
    # may search (docs/web_search.md). Left out: searches are not priced, and a report of the cost then leaves them out.
    search_per_1k: float = Field(default=0.0, ge=0)


def price_for(settings: Any, model: str | None) -> ModelPrice | None:
    prices = getattr(settings, "llm_pricing", None) or {}
    return prices.get(model) if model else None


def cost_usd(
    settings: Any, model: str | None, input_tokens: int, output_tokens: int
) -> float | None:
    """The cost of one call, or ``None`` when ``model`` has no configured price."""
    price = price_for(settings, model)
    if price is None:
        return None
    return estimate_cost_usd(input_tokens, output_tokens, price.input_per_1k, price.output_per_1k)


def search_cost_usd(settings: Any, model: str | None, searches: int) -> float:
    """What ``searches`` web searches cost on ``model``: 0 when the model has no price or no search price (the tokens are priced
    separately, by ``cost_usd``)."""
    price = price_for(settings, model)
    if price is None or searches <= 0:
        return 0.0
    return price.search_per_1k * searches / 1000
