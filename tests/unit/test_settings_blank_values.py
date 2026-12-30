"""A blank line in .env means "not set", and platform supervisors can be written as a bare id."""

from __future__ import annotations

import pytest

from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "name",
    [
        "LLM_GATEWAY_ENDPOINTS",
        "LLM_ENDPOINTS",
        "LLM_PRICING",
        "PLATFORM_SUPERVISORS",
        "PLATFORM_ORG_ID",
        "CHAT_TITLE_MODEL",
    ],
)
def test_a_blank_value_is_the_same_as_not_setting_it(monkeypatch, name) -> None:
    monkeypatch.setenv(name, "")

    settings = Settings(_env_file=None)  # must not raise

    assert (
        settings.llm_gateway_endpoints == []
        and settings.llm_pricing == {}
        and settings.platform_supervisors == []
    )
    assert settings.llm_endpoints == ["local-llama32"]  # the default, not an empty list


@pytest.mark.parametrize(
    "written,expected",
    [
        ('["user_01A"]', ["user_01A"]),
        ('["user_01A", "user_01B"]', ["user_01A", "user_01B"]),
        ("user_01A", ["user_01A"]),
        ("user_01A,user_01B", ["user_01A", "user_01B"]),
        ("user_01A, user_01B  user_01C", ["user_01A", "user_01B", "user_01C"]),
        ("[]", []),
        ("", []),
    ],
)
def test_supervisors_can_be_a_json_list_or_plain_ids(monkeypatch, written, expected) -> None:
    monkeypatch.setenv("PLATFORM_SUPERVISORS", written)

    assert Settings(_env_file=None).platform_supervisors == expected


def test_a_real_value_still_wins_over_the_default(monkeypatch) -> None:
    monkeypatch.setenv("LLM_ENDPOINTS", '["haiku","luna"]')
    monkeypatch.setenv("LLM_PRICING", '{"haiku":{"input_per_1k":0.001,"output_per_1k":0.005}}')

    settings = Settings(_env_file=None)

    assert settings.llm_endpoints == ["haiku", "luna"]
    assert settings.llm_pricing["haiku"].output_per_1k == 0.005


# ── adding a model is one entry in LLM_GATEWAY_ENDPOINTS ─────────────────────

HAIKU = '{"name":"Haiku_model","provider":"anthropic","model":"m1","secret_env":{"api_key":"ANTHROPIC_API_KEY"}}'
LUNA = '{"name":"Luna_model","provider":"openai","model":"m2","secret_env":{"api_key":"OPENAI_API_KEY"}}'


def test_the_allowed_endpoints_and_the_default_model_follow_the_gateway_list(monkeypatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", f"[{HAIKU},{LUNA}]")

    settings = Settings(_env_file=None)

    assert settings.llm_endpoints == ["Haiku_model", "Luna_model"]
    assert settings.llm_model == "Haiku_model"  # the first entry, until LLM_MODEL says otherwise


def test_a_third_model_is_one_more_entry_and_nothing_else(monkeypatch) -> None:
    third = (
        '{"name":"Gem","provider":"gemini","model":"m3","secret_env":{"api_key":"GEMINI_API_KEY"}}'
    )
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", f"[{HAIKU},{LUNA},{third}]")

    assert Settings(_env_file=None).llm_endpoints == ["Haiku_model", "Luna_model", "Gem"]


def test_what_is_set_explicitly_wins_over_the_gateway_list(monkeypatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", f"[{HAIKU},{LUNA}]")
    monkeypatch.setenv("LLM_ENDPOINTS", '["Luna_model","made_by_hand"]')
    monkeypatch.setenv("LLM_MODEL", "Luna_model")

    settings = Settings(_env_file=None)

    assert settings.llm_endpoints == [
        "Luna_model",
        "made_by_hand",
    ]  # fewer, or an endpoint made by hand in MLflow
    assert settings.llm_model == "Luna_model"


def test_blank_lines_do_not_count_as_set(monkeypatch) -> None:
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", f"[{LUNA}]")
    monkeypatch.setenv("LLM_ENDPOINTS", "")
    monkeypatch.setenv("LLM_MODEL", "")

    settings = Settings(_env_file=None)

    assert (settings.llm_endpoints, settings.llm_model) == (["Luna_model"], "Luna_model")


def test_without_a_gateway_list_the_defaults_are_unchanged() -> None:
    settings = Settings(_env_file=None)

    assert (settings.llm_endpoints, settings.llm_model) == (["local-llama32"], "local-llama32")


def test_an_explicit_model_that_is_not_in_the_list_is_kept_not_silently_replaced(
    monkeypatch,
) -> None:
    monkeypatch.setenv("LLM_GATEWAY_ENDPOINTS", f"[{LUNA}]")
    monkeypatch.setenv("LLM_MODEL", "something_else")

    assert (
        Settings(_env_file=None).llm_model == "something_else"
    )  # a mistake the operator can see, not one hidden for them
