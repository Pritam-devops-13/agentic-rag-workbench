from __future__ import annotations

import pytest

from ai_engineer_lab.tracking.costs import project_monthly_cost


class TestProjectMonthlyCost:
    def test_free_local_model_is_all_zero(self) -> None:
        projection = project_monthly_cost(100_000)

        assert projection.daily_tokens == 100_000
        assert projection.daily_cost_usd == 0.0
        assert projection.monthly_cost_usd == 0.0
        assert projection.monthly_cost_at_10x_usd == 0.0

    def test_paid_pricing_multiplies_out(self) -> None:
        projection = project_monthly_cost(
            10_000, input_cost_per_1k=0.01, output_cost_per_1k=0.03
        )

        assert projection.daily_cost_usd > 0.0
        assert projection.monthly_cost_usd == pytest.approx(projection.daily_cost_usd * 30)
        assert projection.monthly_cost_at_10x_usd == pytest.approx(projection.monthly_cost_usd * 10)

    def test_custom_days_and_multiplier(self) -> None:
        projection = project_monthly_cost(
            10_000,
            input_cost_per_1k=0.01,
            output_cost_per_1k=0.01,
            days_per_month=1,
            growth_multiplier=2,
        )

        assert projection.monthly_cost_usd == pytest.approx(projection.daily_cost_usd)
        assert projection.monthly_cost_at_10x_usd == pytest.approx(projection.daily_cost_usd * 2)

    def test_zero_tokens_is_zero_cost(self) -> None:
        projection = project_monthly_cost(0, input_cost_per_1k=0.01, output_cost_per_1k=0.01)

        assert projection.daily_cost_usd == 0.0
        assert projection.monthly_cost_usd == 0.0
        assert projection.monthly_cost_at_10x_usd == 0.0

    def test_negative_tokens_raises(self) -> None:
        with pytest.raises(ValueError):
            project_monthly_cost(-1)
