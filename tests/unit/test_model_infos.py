"""The provider and price shown beside each model when the supervisor chooses an organization's models."""

from __future__ import annotations

import pytest

from ai_engineer_lab.api.platform_limits_routes import model_infos
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit


def settings(**over) -> Settings:
    return Settings(
        _env_file=None,
        llm_gateway_endpoints=[
            {
                "name": "Haiku_model",
                "provider": "anthropic",
                "model": "claude-haiku-5-5",
                "secret_env": {"api_key": "ANTHROPIC_API_KEY"},
            },
            {
                "name": "Luna_model",
                "provider": "openai",
                "model": "gpt-6-luna",
                "secret_env": {"api_key": "OPENAI_API_KEY"},
            },
        ],
        llm_pricing={
            "Haiku_model": {"input_per_1k": 0.0001, "output_per_1k": 0.0005},
            "Luna_model": {"input_per_1k": 0, "output_per_1k": 0},
        },
        **over,
    )


def test_each_model_has_its_provider_and_its_price_per_million_tokens() -> None:
    found = {m.name: m for m in model_infos(settings(), ["Haiku_model", "Luna_model"])}

    assert found["Haiku_model"].provider == "anthropic"
    assert found["Haiku_model"].input_per_million_usd == pytest.approx(0.1)
    assert found["Haiku_model"].output_per_million_usd == pytest.approx(0.5)
    assert found["Luna_model"].provider == "openai"


def test_each_model_carries_the_providers_own_id_and_one_made_by_hand_has_none() -> None:
    found = {
        m.name: m for m in model_infos(settings(), ["Haiku_model", "Luna_model", "Sonnet_model"])
    }

    assert found["Haiku_model"].model_id == "claude-haiku-5-5"
    assert found["Luna_model"].model_id == "gpt-6-luna"
    assert found["Sonnet_model"].model_id is None


def test_a_free_model_is_priced_at_zero_not_unknown() -> None:
    (luna,) = model_infos(settings(), ["Luna_model"])

    assert (luna.input_per_million_usd, luna.output_per_million_usd) == (0.0, 0.0)


def test_a_model_with_no_price_has_none_never_zero() -> None:
    (unlisted,) = model_infos(settings(), ["Sonnet_model"])

    assert unlisted.input_per_million_usd is None and unlisted.output_per_million_usd is None


def test_a_model_made_by_hand_in_mlflow_has_no_known_provider() -> None:
    (by_hand,) = model_infos(settings(), ["Sonnet_model"])

    assert by_hand.provider is None


def test_the_order_asked_for_is_kept() -> None:
    assert [m.name for m in model_infos(settings(), ["Luna_model", "Haiku_model"])] == [
        "Luna_model",
        "Haiku_model",
    ]
