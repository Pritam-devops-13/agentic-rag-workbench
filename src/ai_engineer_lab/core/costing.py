from __future__ import annotations


def estimate_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    input_cost_per_1k_tokens: float,
    output_cost_per_1k_tokens: float,
) -> float:
    if prompt_tokens < 0:
        raise ValueError("prompt_tokens cannot be negative")

    if completion_tokens < 0:
        raise ValueError("completion_tokens cannot be negative")

    if input_cost_per_1k_tokens < 0:
        raise ValueError("input_cost_per_1k_tokens cannot be negative")

    if output_cost_per_1k_tokens < 0:
        raise ValueError("output_cost_per_1k_tokens cannot be negative")

    input_cost = (prompt_tokens / 1000) * input_cost_per_1k_tokens
    output_cost = (completion_tokens / 1000) * output_cost_per_1k_tokens

    return round(input_cost + output_cost, 8)
