from __future__ import annotations

import pytest

from ai_engineer_lab.core.costing import estimate_cost_usd


def test_estimate_cost_usd() -> None:
    cost = estimate_cost_usd(
        prompt_tokens=1000,
        completion_tokens=500,
        input_cost_per_1k_tokens=0.01,
        output_cost_per_1k_tokens=0.02,
    )

    assert cost == 0.02


def test_estimate_cost_rejects_negative_tokens() -> None:
    with pytest.raises(ValueError, match="prompt_tokens cannot be negative"):
        estimate_cost_usd(
            prompt_tokens=-1,
            completion_tokens=500,
            input_cost_per_1k_tokens=0.01,
            output_cost_per_1k_tokens=0.02,
        )
