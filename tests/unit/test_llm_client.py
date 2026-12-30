from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import ai_engineer_lab.clients.llm as llm_module
from ai_engineer_lab.clients.llm import (
    get_llm_client,
    get_llm_model,
    llm_sampling_kwargs,
    resolve_llm_model,
    use_llm_model,
    use_llm_sampling,
)
from ai_engineer_lab.clients.provider_health import CountingClient, EndpointBreaker
from ai_engineer_lab.core.config import Settings


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        auth_enabled=False,
        llm_model="chat-fast",
        llm_endpoints=["chat-fast", "chat-quality", "chat-code"],
    )


def test_resolves_default_and_allowlisted_gateway_endpoints() -> None:
    settings = _settings()

    assert resolve_llm_model(None, settings) == "chat-fast"
    assert resolve_llm_model("chat-quality", settings) == "chat-quality"


def test_rejects_unknown_gateway_endpoint() -> None:
    with pytest.raises(ValueError, match="unknown model endpoint"):
        resolve_llm_model("unmanaged-model", _settings())


def test_request_scoped_model_is_restored() -> None:
    settings = _settings()

    with use_llm_model("chat-code"):
        assert get_llm_model(settings) == "chat-code"

    assert get_llm_model(settings) == "chat-fast"


def test_without_an_agents_settings_only_the_default_temperature_is_sent() -> None:
    assert llm_sampling_kwargs() == {"temperature": 0}


def test_an_agents_settings_are_sent_and_only_those_it_set() -> None:
    with use_llm_sampling(max_tokens=256, top_p=0.8):
        assert llm_sampling_kwargs() == {"temperature": 0, "max_tokens": 256, "top_p": 0.8}
    with use_llm_sampling(temperature=0.7):
        assert llm_sampling_kwargs() == {"temperature": 0.7}

    assert llm_sampling_kwargs() == {"temperature": 0}


def test_an_agent_that_sets_nothing_changes_nothing_even_inside_another_agents_settings() -> None:
    with use_llm_sampling(max_tokens=100), use_llm_sampling():
        assert llm_sampling_kwargs() == {"temperature": 0, "max_tokens": 100}


def test_the_completion_call_of_an_agent_step_carries_the_settings(monkeypatch) -> None:
    from types import SimpleNamespace

    from ai_engineer_lab.graphs import agent as agent_module

    seen: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(agent_module, "get_llm_client", lambda *a, **k: client)

    agent_module._chat([{"role": "user", "content": "hi"}])
    with use_llm_sampling(max_tokens=64, top_p=0.5, temperature=0.3):
        agent_module._chat([{"role": "user", "content": "hi"}])

    assert "max_tokens" not in seen[0] and "top_p" not in seen[0] and seen[0]["temperature"] == 0
    assert (seen[1]["max_tokens"], seen[1]["top_p"], seen[1]["temperature"]) == (64, 0.5, 0.3)


def test_guarded_client_retries_without_rejected_temperature() -> None:
    from types import SimpleNamespace

    import httpx
    from openai import BadRequestError

    from ai_engineer_lab.clients.llm import _guarded

    attempts: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if "temperature" in kwargs:
                resp = httpx.Response(
                    400,
                    request=httpx.Request("POST", "http://test"),
                    json={"detail": "`temperature` is deprecated for this model."},
                )
                raise BadRequestError(
                    "Error code: 400 - {'detail': '`temperature` is deprecated for this model.'}",
                    response=resp,
                    body={"detail": "`temperature` is deprecated for this model."},
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

    raw_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = _guarded(raw_client)  # type: ignore[arg-type]

    res = client.chat.completions.create(model="chat-fast", temperature=0)
    assert res.choices[0].message.content == "ok"
    assert len(attempts) == 2
    assert attempts[0].get("temperature") == 0
    assert "temperature" not in attempts[1]


def test_guarded_client_drops_top_p_when_the_gateway_refuses_both_settings() -> None:
    # The agent path's own failure (422 "Cannot set both"): top p is left out, temperature kept, and the call is not repeated
    # without both.
    from types import SimpleNamespace

    import httpx
    from openai import UnprocessableEntityError

    from ai_engineer_lab.clients.llm import _guarded

    attempts: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            attempts.append(kwargs)
            if "temperature" in kwargs and "top_p" in kwargs:
                body = {"detail": "Cannot set both 'temperature' and 'top_p' parameters."}
                resp = httpx.Response(422, request=httpx.Request("POST", "http://test"), json=body)
                raise UnprocessableEntityError("Error code: 422", response=resp, body=body)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

    raw_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = _guarded(raw_client)  # type: ignore[arg-type]

    res = client.chat.completions.create(model="chat-fast", temperature=0.4, top_p=0.9)
    assert res.choices[0].message.content == "ok"
    assert len(attempts) == 2
    assert attempts[1] == {"model": "chat-fast", "temperature": 0.4}


# ── how long one call may go without an answer (LLM_TIMEOUT_SECONDS) ─────────
#
# Without a value the OpenAI client waits 600 s and tries a call three times: 30 minutes for one call that never answers, in a run
# that cannot be cancelled from outside.


def test_the_client_gives_up_on_a_call_after_the_configured_time() -> None:
    client = get_llm_client(Settings(_env_file=None, llm_timeout_seconds=42))

    assert client.timeout.read == 42
    assert client.timeout.connect == 5.0, "connecting still fails fast"


def test_the_default_is_three_minutes_not_the_clients_ten() -> None:
    assert Settings(_env_file=None).llm_timeout_seconds == 180.0
    assert get_llm_client(Settings(_env_file=None)).timeout.read == 180.0


def test_settings_with_no_timeout_leave_the_clients_own_default() -> None:
    stub = SimpleNamespace(
        llm_base_url="http://gateway/v1", llm_api_key="k", llm_gateway_workspace="default"
    )

    assert get_llm_client(stub).timeout.read == 600


def test_the_timeout_can_be_set_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "30")

    assert Settings(_env_file=None).llm_timeout_seconds == 30.0


@pytest.mark.parametrize("value", [0, -1, 3601])
def test_a_timeout_that_is_not_a_sensible_time_is_refused(value) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=value)


# ── how many times a failed attempt is tried again (LLM_MAX_RETRIES) ─────────
#
# The client's own default is two retries; with the 180 s timeout that is three attempts, 9 minutes for one call that never answers.


def test_a_failed_attempt_is_tried_once_more_not_twice() -> None:
    assert Settings(_env_file=None).llm_max_retries == 1
    assert get_llm_client(Settings(_env_file=None)).max_retries == 1


def test_the_retries_can_be_set_and_are_given_to_the_client() -> None:
    assert get_llm_client(Settings(_env_file=None, llm_max_retries=0)).max_retries == 0
    assert get_llm_client(Settings(_env_file=None, llm_max_retries=3)).max_retries == 3


def test_settings_with_no_retries_leave_the_clients_own_default() -> None:
    stub = SimpleNamespace(
        llm_base_url="http://gateway/v1", llm_api_key="k", llm_gateway_workspace="default"
    )

    assert get_llm_client(stub).max_retries == 2


def test_the_retries_can_be_set_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("LLM_MAX_RETRIES", "2")

    assert Settings(_env_file=None).llm_max_retries == 2


@pytest.mark.parametrize("value", [-1, 6])
def test_retries_beyond_what_makes_sense_are_refused(value) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_retries=value)


def test_the_worst_a_call_that_never_answers_costs_is_the_attempts_times_the_timeout() -> None:
    settings = Settings(_env_file=None)

    assert (settings.llm_max_retries + 1) * settings.llm_timeout_seconds == 360.0, (
        "6 minutes, not 9"
    )


# ── the client every model call goes through counts what it sends ────────────


def test_the_client_sends_through_the_one_that_counts_attempts() -> None:
    client = get_llm_client(Settings(_env_file=None))

    assert isinstance(client._client, CountingClient)
    assert client.timeout.read == 180.0, "it did not change the timeout"


# ── the breaker (LLM_BREAKER_FAILURES, LLM_BREAKER_OPEN_SECONDS) ─────────────


def test_the_breaker_defaults_to_five_failures_and_half_a_minute() -> None:
    settings = Settings(_env_file=None)

    assert (settings.llm_breaker_failures, settings.llm_breaker_open_seconds) == (5, 30.0)


def test_the_breaker_can_be_set_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("LLM_BREAKER_FAILURES", "0")
    monkeypatch.setenv("LLM_BREAKER_OPEN_SECONDS", "90")

    settings = Settings(_env_file=None)

    assert (settings.llm_breaker_failures, settings.llm_breaker_open_seconds) == (0, 90.0)


@pytest.mark.parametrize("failures", [-1])
def test_a_breaker_threshold_below_zero_is_refused(failures) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_breaker_failures=failures)


@pytest.mark.parametrize("seconds", [0, -5, 601])
def test_a_breaker_open_time_that_is_not_a_sensible_time_is_refused(seconds) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_breaker_open_seconds=seconds)


def test_making_a_client_sets_the_breaker_from_the_settings(monkeypatch) -> None:
    fresh = EndpointBreaker()  # five failures
    monkeypatch.setattr(llm_module, "breaker", fresh)

    get_llm_client(Settings(_env_file=None, llm_breaker_failures=2, llm_breaker_open_seconds=10))
    fresh.after_call("m", False)
    fresh.after_call("m", False)

    assert fresh.is_open("m"), "two failures were enough: the setting reached the breaker"


def test_settings_without_breaker_values_leave_the_breaker_as_it_is(monkeypatch) -> None:
    fresh = EndpointBreaker(failures=2)
    monkeypatch.setattr(llm_module, "breaker", fresh)
    stub = SimpleNamespace(
        llm_base_url="http://gateway/v1", llm_api_key="k", llm_gateway_workspace="default"
    )

    get_llm_client(stub)
    fresh.after_call("m", False)
    fresh.after_call("m", False)

    assert fresh.is_open("m")
