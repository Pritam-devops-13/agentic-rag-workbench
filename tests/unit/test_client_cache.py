from __future__ import annotations

from types import SimpleNamespace

from ai_engineer_lab.clients.cache import (
    build_prompt_cache_plan,
    exact_request_payload,
    extract_provider_cache_usage,
    provider_cache_parameters,
)


def _plan(user_prompt: str, *, context: str = "MLflow documentation"):
    return build_prompt_cache_plan(
        model="gpt-demo",
        system_prompt="Answer from the supplied documentation.",
        retrieved_context=context,
        user_prompt=user_prompt,
    )


def test_dynamic_user_message_does_not_change_stable_prefix_key() -> None:
    first = _plan("What is an experiment?")
    second = _plan("What is a run?")

    assert first.messages[:2] == second.messages[:2]
    assert first.prompt_cache_key == second.prompt_cache_key
    assert first.semantic_scope == second.semantic_scope
    assert first.messages[-1] != second.messages[-1]


def test_retrieved_context_change_invalidates_prefix_key() -> None:
    first = _plan("What is a run?", context="MLflow tracking context")
    second = _plan("What is a run?", context="LangGraph checkpoint context")

    assert first.prompt_cache_key != second.prompt_cache_key
    assert first.semantic_scope != second.semantic_scope


def test_exact_payload_contains_dynamic_suffix_and_model_parameters() -> None:
    payload = exact_request_payload(_plan("What is a run?"), temperature=0.2)

    assert payload["model"] == "gpt-demo"
    assert payload["messages"][-1]["content"] == "What is a run?"
    assert payload["temperature"] == 0.2


def test_provider_cache_parameters_match_installed_openai_fields() -> None:
    plan = _plan("What is a run?")

    assert provider_cache_parameters(plan, retention="24h") == {
        "prompt_cache_key": plan.prompt_cache_key,
        "prompt_cache_retention": "24h",
    }


def test_extract_chat_completions_cached_token_usage() -> None:
    response = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=1200,
            prompt_tokens_details=SimpleNamespace(cached_tokens=900, cache_write_tokens=0),
        )
    )

    usage = extract_provider_cache_usage(response)

    assert usage.input_tokens == 1200
    assert usage.cached_tokens == 900
    assert usage.uncached_input_tokens == 300
    assert usage.cache_read_ratio == 0.75


def test_extract_responses_cached_token_usage_from_mapping() -> None:
    response = {
        "usage": {
            "input_tokens": 1500,
            "input_tokens_details": {"cached_tokens": 1024, "cache_write_tokens": 1024},
        }
    }

    usage = extract_provider_cache_usage(response)

    assert usage.cached_tokens == 1024
    assert usage.cache_write_tokens == 1024
