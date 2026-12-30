"""What the model providers allow (per-minute figures on a gateway endpoint) and what is said when a model cannot be used:
a call refused here before the provider would refuse it, the provider's own 429, a timeout or a 5xx all become a 429 or 503
with Retry-After, and the same text in the stream's error event."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai import (
    APIConnectionError,
    APITimeoutError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)
from prometheus_client import REGISTRY
from pydantic import ValidationError
from tests.unit.redis_fakes import FakeRedis
from tests.unit.test_chat_agent_stream import events as agent_events
from tests.unit.test_chat_agent_stream import kinds as agent_kinds
from tests.unit.test_chat_agent_version import (
    api,  # noqa: F401  (the fixture of the agent stream tests)
)
from tests.unit.test_chat_metrics import event_names, llm, run_chat, tracking  # noqa: F401

import ai_engineer_lab.api.rate_limit as rate_limit
import ai_engineer_lab.clients.llm as llm_module
from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.api.errors import provider_problem_handler
from ai_engineer_lab.api.rate_limit import RedisUnavailable, TokenBudgetTracker, record_tokens
from ai_engineer_lab.clients.provider_limits import (
    BUSY_MESSAGE,
    RETRY_DEFAULT_SECONDS,
    RETRY_MAX_SECONDS,
    UNAVAILABLE_MESSAGE,
    ProviderBusy,
    check_provider_limits,
    describe_provider_error,
    provider_problem,
)
from ai_engineer_lab.core.config import GatewayEndpoint, Settings
from ai_engineer_lab.persistence.usage_ledger import UsageEvent

pytestmark = pytest.mark.unit

REQUEST = httpx.Request("POST", "http://gateway/v1/chat/completions")


def haiku(**limits: int) -> GatewayEndpoint:
    return GatewayEndpoint(
        name="Haiku_model",
        provider="anthropic",
        model="claude-haiku-5-5",
        secret_env={"api_key": "ANTHROPIC_API_KEY"},
        **limits,
    )


def counted(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def freeze(monkeypatch, second: int = 20, minute: int = 0) -> int:
    """Stop the clock inside ``rate_limit`` at 12:<minute>:<second> UTC; returns the minute number of that moment."""
    moment = datetime(2026, 11, 19, 12, minute, second, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    monkeypatch.setattr(rate_limit, "datetime", Frozen)
    return int(moment.timestamp() // 60)


# ── the figures on an endpoint ───────────────────────────────────────────────


def test_an_endpoint_with_no_figures_has_no_limits() -> None:
    assert haiku().has_limits is False


@pytest.mark.parametrize("figure", ["rpm", "tpm", "input_tpm", "output_tpm"])
def test_any_one_figure_makes_an_endpoint_limited(figure: str) -> None:
    assert haiku(**{figure: 10}).has_limits is True


def test_a_negative_figure_is_refused() -> None:
    with pytest.raises(ValidationError):
        haiku(output_tpm=-1)


def test_figures_come_from_the_gateway_list_in_the_environment(monkeypatch) -> None:
    monkeypatch.setenv(
        "LLM_GATEWAY_ENDPOINTS",
        '[{"name":"Haiku_model","provider":"anthropic","model":"claude-haiku-5-5",'
        '"secret_env":{"api_key":"K"},"rpm":800,"input_tpm":400000,"output_tpm":64000}]',
    )

    (endpoint,) = Settings(_env_file=None).llm_gateway_endpoints

    assert (endpoint.rpm, endpoint.input_tpm, endpoint.output_tpm, endpoint.tpm) == (
        800,
        400_000,
        64_000,
        0,
    )


# ── the count, in Redis ──────────────────────────────────────────────────────


def test_requests_are_let_through_up_to_the_figure_and_then_refused(monkeypatch) -> None:
    minute = freeze(monkeypatch, second=20)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    first = [tracker.provider_denial("Haiku_model", rpm=3) for _ in range(3)]
    fourth = tracker.provider_denial("Haiku_model", rpm=3)

    assert first == [None, None, None]
    assert (fourth.scope, fourth.used, fourth.limit) == ("rpm", 3, 3)
    assert fourth.retry_after_seconds == 40  # until the minute ends
    assert backend.data[f"quota:provider:Haiku_model:rpm:{minute}"] == 3


def test_a_refused_request_is_not_counted_so_retrying_does_not_hold_the_count_up(
    monkeypatch,
) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)
    tracker.provider_denial("Haiku_model", rpm=1)

    for _ in range(20):
        assert tracker.provider_denial("Haiku_model", rpm=1) is not None

    assert backend.data[f"quota:provider:Haiku_model:rpm:{minute}"] == 1


def test_a_token_figure_that_is_used_up_refuses_and_does_not_spend_a_request(
    monkeypatch,
) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)
    tracker.record_provider_usage(
        "Haiku_model", input_tokens=100, output_tokens=64_000, total_tokens=64_100
    )

    denial = tracker.provider_denial("Haiku_model", rpm=800, output_tpm=64_000)

    assert (denial.scope, denial.used, denial.limit) == ("output_tpm", 64_000, 64_000)
    assert f"quota:provider:Haiku_model:rpm:{minute}" not in backend.data


@pytest.mark.parametrize(
    ("figure", "kind"), [("input_tpm", "in"), ("output_tpm", "out"), ("tpm", "tok")]
)
def test_each_token_figure_reads_its_own_count(monkeypatch, figure: str, kind: str) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    backend.data[f"quota:provider:Haiku_model:{kind}:{minute}"] = 500
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    under = tracker.provider_denial("Haiku_model", **{figure: 501})
    at = tracker.provider_denial("Haiku_model", **{figure: 500})

    assert under is None
    assert at is not None and at.scope == figure


def test_a_figure_of_zero_is_never_asked_about() -> None:
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    assert tracker.provider_denial("Haiku_model") is None
    assert backend.calls == []


def test_models_and_minutes_are_counted_apart(monkeypatch) -> None:
    freeze(monkeypatch, second=20, minute=0)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)
    assert tracker.provider_denial("Haiku_model", rpm=1) is None
    assert tracker.provider_denial("Haiku_model", rpm=1) is not None

    assert tracker.provider_denial("Luna_model", rpm=1) is None  # another model has its own count

    freeze(monkeypatch, second=5, minute=1)
    assert tracker.provider_denial("Haiku_model", rpm=1) is None  # the next minute starts at zero


def test_an_answers_tokens_are_counted_in_its_own_input_output_and_total(monkeypatch) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    tracker.record_provider_usage(
        "Haiku_model", input_tokens=700, output_tokens=300, total_tokens=1000
    )
    tracker.record_provider_usage("Haiku_model", input_tokens=50, output_tokens=25, total_tokens=75)

    base = f"quota:provider:Haiku_model:%s:{minute}"
    assert (backend.data[base % "in"], backend.data[base % "out"], backend.data[base % "tok"]) == (
        750,
        325,
        1075,
    )
    assert all(ttl > 60 for ttl in backend.ttls.values())  # outlives the minute it counts


def test_an_estimate_with_no_split_counts_toward_output_the_tight_figure(monkeypatch) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    tracker.record_provider_usage(
        "Haiku_model", input_tokens=0, output_tokens=0, total_tokens=400, estimated_tokens=400
    )

    base = f"quota:provider:Haiku_model:%s:{minute}"
    assert backend.data[base % "out"] == 400 and backend.data[base % "tok"] == 400
    assert base % "in" not in backend.data


# ── record_tokens counts only the models that have figures ───────────────────


def event(model: str, **tokens: int) -> UsageEvent:
    return UsageEvent(tenant_id="org_a", user_id="alice", model=model, source="chat", **tokens)


@pytest.fixture
def quiet_ledger(monkeypatch):
    monkeypatch.setattr(rate_limit, "log_usage_event", lambda *a, **k: None)
    monkeypatch.setattr(rate_limit, "record_usage", lambda *a, **k: None)


def test_an_answer_is_counted_against_the_models_that_have_figures(
    monkeypatch, quiet_ledger
) -> None:
    minute = freeze(monkeypatch)
    settings = Settings(_env_file=None, auth_enabled=False, llm_gateway_endpoints=[haiku(rpm=800)])
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=10_000)

    record_tokens(
        tracker,
        "alice",
        1000,
        "req-1",
        "org_a",
        usage=[
            event("Haiku_model", input_tokens=700, output_tokens=300, total_tokens=1000),
            event("Some_other_model", input_tokens=5, output_tokens=5, total_tokens=10),
        ],
    )

    assert backend.data[f"quota:provider:Haiku_model:out:{minute}"] == 300
    assert not [key for key in backend.data if "Some_other_model" in key]


def test_a_failure_to_count_a_models_tokens_is_counted_and_does_not_fail_the_answer(
    monkeypatch, quiet_ledger
) -> None:
    settings = Settings(_env_file=None, auth_enabled=False, llm_gateway_endpoints=[haiku(rpm=800)])
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings)

    class Broken(TokenBudgetTracker):
        def record_provider_usage(self, *args, **kwargs):
            raise ConnectionError("redis went away")

    before = counted("limiter_fail_open_total", stage="provider_record")

    record_tokens(
        Broken(FakeRedis(), daily_limit=10_000),
        "alice",
        10,
        "req-1",
        "org_a",
        usage=[event("Haiku_model", input_tokens=5, output_tokens=5, total_tokens=10)],
    )  # never raises

    assert counted("limiter_fail_open_total", stage="provider_record") == before + 1


# ── how close a figure is to its limit (limiter_provider_utilization_ratio) ──


@pytest.fixture
def utilization(monkeypatch):
    """A clean record of what this process has seen, and a way to read the gauge the way a scrape does."""
    monkeypatch.setattr(rate_limit, "_utilization", {})

    def read(model: str, scope: str) -> float | None:
        return REGISTRY.get_sample_value(
            "limiter_provider_utilization_ratio", {"model": model, "scope": scope}
        )

    return read


def test_requests_used_this_minute_show_against_the_figure(monkeypatch, utilization) -> None:
    freeze(monkeypatch)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

    for _ in range(2):
        tracker.provider_denial("Haiku_model", rpm=4)

    assert utilization("Haiku_model", "rpm") == 0.5


def test_a_refused_request_shows_the_figure_as_full_and_no_more(monkeypatch, utilization) -> None:
    freeze(monkeypatch)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

    for _ in range(5):
        tracker.provider_denial("Haiku_model", rpm=2)

    assert utilization("Haiku_model", "rpm") == 1.0, "a refused call is put back, so it is not over"


def test_a_token_figure_that_refuses_a_call_is_shown_as_full(monkeypatch, utilization) -> None:
    minute = freeze(monkeypatch)
    backend = FakeRedis()
    backend.data[f"quota:provider:Haiku_model:out:{minute}"] = 64_000
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    assert tracker.provider_denial("Haiku_model", output_tpm=64_000) is not None

    assert utilization("Haiku_model", "output_tpm") == 1.0


def test_tokens_counted_when_an_answer_ends_show_against_their_figures(
    monkeypatch, utilization
) -> None:
    freeze(monkeypatch)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

    tracker.record_provider_usage(
        "Haiku_model",
        input_tokens=100_000,
        output_tokens=32_000,
        total_tokens=132_000,
        figures={"input_tpm": 400_000, "output_tpm": 64_000, "tpm": 0},
    )

    assert utilization("Haiku_model", "input_tpm") == 0.25
    assert utilization("Haiku_model", "output_tpm") == 0.5


def test_an_answer_that_ended_over_the_figure_shows_more_than_one(monkeypatch, utilization) -> None:
    freeze(monkeypatch)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

    tracker.record_provider_usage(
        "Haiku_model",
        input_tokens=10,
        output_tokens=70_000,
        total_tokens=70_010,
        figures={"output_tpm": 64_000},
    )

    assert utilization("Haiku_model", "output_tpm") > 1


def test_a_figure_that_is_not_set_is_not_shown(monkeypatch, utilization) -> None:
    freeze(monkeypatch)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)

    tracker.record_provider_usage(
        "Unlimited_model",
        input_tokens=5,
        output_tokens=5,
        total_tokens=10,
        figures={"input_tpm": 0, "output_tpm": 100, "tpm": 0},
    )

    assert utilization("Unlimited_model", "output_tpm") == 0.05
    assert utilization("Unlimited_model", "input_tpm") is None
    assert utilization("Unlimited_model", "tpm") is None


def test_the_next_minute_starts_at_zero(monkeypatch, utilization) -> None:
    freeze(monkeypatch, second=50, minute=0)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=1000)
    tracker.provider_denial("Haiku_model", rpm=2)
    assert utilization("Haiku_model", "rpm") == 0.5

    freeze(monkeypatch, second=5, minute=1)

    assert utilization("Haiku_model", "rpm") == 0.0


def test_the_peak_of_the_minute_is_kept_whatever_order_the_calls_arrive_in(
    monkeypatch, utilization
) -> None:
    minute = freeze(monkeypatch)

    rate_limit._observe_provider("Haiku_model", "output_tpm", minute, 48_000, 64_000)
    # a slower call, that saw less
    rate_limit._observe_provider("Haiku_model", "output_tpm", minute, 16_000, 64_000)

    assert utilization("Haiku_model", "output_tpm") == 0.75


def test_a_call_from_a_minute_that_is_over_does_not_replace_the_current_one(
    monkeypatch, utilization
) -> None:
    minute = freeze(monkeypatch)

    rate_limit._observe_provider("Haiku_model", "output_tpm", minute, 32_000, 64_000)
    rate_limit._observe_provider("Haiku_model", "output_tpm", minute - 1, 60_000, 64_000)

    assert utilization("Haiku_model", "output_tpm") == 0.5


def test_noting_a_figure_costs_no_redis_call(monkeypatch, utilization) -> None:
    freeze(monkeypatch)
    backend = FakeRedis()
    tracker = TokenBudgetTracker(backend, daily_limit=1000)

    tracker.provider_denial("Haiku_model", output_tpm=64_000)

    assert backend.calls == ["get"]


def test_an_answers_tokens_are_shown_for_the_models_that_have_figures(
    monkeypatch, quiet_ledger, utilization
) -> None:
    freeze(monkeypatch)
    settings = Settings(
        _env_file=None,
        auth_enabled=False,
        llm_gateway_endpoints=[haiku(rpm=800, output_tpm=64_000)],
    )
    monkeypatch.setattr(rate_limit, "get_settings", lambda: settings)
    tracker = TokenBudgetTracker(FakeRedis(), daily_limit=10_000)

    record_tokens(
        tracker,
        "alice",
        16_100,
        "req-1",
        "org_a",
        usage=[event("Haiku_model", input_tokens=100, output_tokens=16_000, total_tokens=16_100)],
    )

    assert utilization("Haiku_model", "output_tpm") == 0.25


# ── the check before a call ──────────────────────────────────────────────────


def with_redis(monkeypatch, backend: FakeRedis) -> None:
    @contextmanager
    def tracker():
        yield TokenBudgetTracker(backend, daily_limit=10_000)

    monkeypatch.setattr(rate_limit, "redis_token_budget_tracker", tracker)


def test_a_model_without_figures_is_never_checked(monkeypatch) -> None:
    @contextmanager
    def explodes():
        raise AssertionError("Redis must not be asked")
        yield  # pragma: no cover

    monkeypatch.setattr(rate_limit, "redis_token_budget_tracker", explodes)

    check_provider_limits(None)
    check_provider_limits(haiku())


def test_a_call_within_the_figures_goes_through(monkeypatch) -> None:
    freeze(monkeypatch)
    with_redis(monkeypatch, FakeRedis())

    check_provider_limits(haiku(rpm=2))
    check_provider_limits(haiku(rpm=2))


def test_a_call_past_the_figures_is_refused_with_the_time_to_wait_and_counted(monkeypatch) -> None:
    freeze(monkeypatch, second=50)
    with_redis(monkeypatch, FakeRedis())
    check_provider_limits(haiku(rpm=1))
    before = counted("chat_quota_denied_total", scope="provider_rpm")

    with pytest.raises(ProviderBusy) as refused:
        check_provider_limits(haiku(rpm=1))

    assert (refused.value.endpoint, refused.value.scope, refused.value.retry_after) == (
        "Haiku_model",
        "rpm",
        10,
    )
    assert counted("chat_quota_denied_total", scope="provider_rpm") == before + 1


def test_a_redis_that_does_not_answer_lets_the_call_go_and_is_counted(monkeypatch) -> None:
    @contextmanager
    def down():
        raise RedisUnavailable("not asking again yet")
        yield  # pragma: no cover

    monkeypatch.setattr(rate_limit, "redis_token_budget_tracker", down)
    before = counted("limiter_fail_open_total", stage="provider")

    check_provider_limits(haiku(rpm=1))  # does not raise

    assert counted("limiter_fail_open_total", stage="provider") == before + 1


# ── the check sits where every model is called ───────────────────────────────


def fake_client(calls: list):
    def create(*args, **kwargs):
        calls.append(kwargs)
        return "answer"

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_a_call_to_a_limited_model_is_checked_before_it_is_made(monkeypatch) -> None:
    checked: list = []
    monkeypatch.setattr(llm_module, "check_provider_limits", checked.append)
    sent: list = []
    endpoint = haiku(rpm=1)
    client = llm_module._guarded(fake_client(sent), {"Haiku_model": endpoint})

    assert client.chat.completions.create(model="Haiku_model", messages=[]) == "answer"
    client.chat.completions.create(model="Luna_model", messages=[])

    assert checked == [endpoint, None]  # the other model has no figures
    assert len(sent) == 2


def test_a_refused_call_never_reaches_the_provider(monkeypatch) -> None:
    def refuse(endpoint):
        raise ProviderBusy("Haiku_model", "rpm", 7)

    monkeypatch.setattr(llm_module, "check_provider_limits", refuse)
    sent: list = []
    client = llm_module._guarded(fake_client(sent), {"Haiku_model": haiku(rpm=1)})

    with pytest.raises(ProviderBusy):
        client.chat.completions.create(model="Haiku_model", messages=[])

    assert sent == []


def test_the_client_is_given_only_the_endpoints_that_have_figures(monkeypatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(
        llm_module,
        "_guarded",
        lambda client, limited=None, known=None: seen.update(limited) or client,
    )
    luna = GatewayEndpoint(
        name="Luna_model",
        provider="openai",
        model="gpt-6-luna",
        secret_env={"api_key": "OPENAI_API_KEY"},
    )

    llm_module.get_llm_client(
        Settings(_env_file=None, auth_enabled=False, llm_gateway_endpoints=[haiku(rpm=800), luna])
    )

    assert list(seen) == ["Haiku_model"]


# ── what a failure is called ─────────────────────────────────────────────────


def response(status: int, **headers: str) -> httpx.Response:
    return httpx.Response(status, headers=headers, request=REQUEST)


def test_our_own_refusal_is_busy_with_its_time_to_wait() -> None:
    problem = describe_provider_error(ProviderBusy("Haiku_model", "rpm", 12))

    assert (problem.status, problem.message, problem.retry_after, problem.kind) == (
        429,
        BUSY_MESSAGE,
        12,
        "limit",
    )


def test_the_providers_429_is_busy_and_keeps_the_time_it_asked_for() -> None:
    error = RateLimitError("slow down", response=response(429, **{"retry-after": "7"}), body=None)

    problem = describe_provider_error(error)

    assert (problem.status, problem.retry_after, problem.kind) == (429, 7, "rate_limited")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, RETRY_DEFAULT_SECONDS),
        ("soon", RETRY_DEFAULT_SECONDS),
        ("0", 1),
        ("9999", RETRY_MAX_SECONDS),
    ],
)
def test_the_time_to_wait_is_always_something_sensible(header, expected) -> None:
    headers = {"retry-after": header} if header else {}
    error = RateLimitError("slow down", response=response(429, **headers), body=None)

    assert describe_provider_error(error).retry_after == expected


@pytest.mark.parametrize(
    "error",
    [
        APIConnectionError(request=REQUEST),
        APITimeoutError(request=REQUEST),
        InternalServerError("boom", response=response(500), body=None),
        InternalServerError(
            "overloaded", response=response(529), body={"type": "overloaded_error"}
        ),
    ],
    ids=["connection", "timeout", "500", "overloaded"],
)
def test_a_model_that_is_not_answering_is_a_503(error) -> None:
    problem = describe_provider_error(error)

    assert (problem.status, problem.message, problem.kind) == (
        503,
        UNAVAILABLE_MESSAGE,
        "unavailable",
    )


def test_a_gateway_that_wraps_a_providers_429_in_a_5xx_is_still_busy() -> None:
    error = InternalServerError(
        "Error code: 500",
        response=response(500),
        body={"detail": "Rate limit exceeded by upstream"},
    )

    assert describe_provider_error(error).status == 429


@pytest.mark.parametrize(
    "error",
    [
        BadRequestError("bad temperature", response=response(400), body=None),
        ValueError("a bug"),
        RuntimeError("something else"),
    ],
)
def test_any_other_error_is_not_a_busy_model(error) -> None:
    assert describe_provider_error(error) is None


def test_what_a_person_is_told_names_no_provider_and_no_limit() -> None:
    for message in (BUSY_MESSAGE, UNAVAILABLE_MESSAGE):
        assert not any(word in message.lower() for word in ("anthropic", "openai", "rpm", "tpm"))


def test_a_problem_is_counted_once_by_kind() -> None:
    before = counted("provider_problems_total", kind="unavailable")

    assert provider_problem(APIConnectionError(request=REQUEST)) is not None
    assert provider_problem(ValueError("a bug")) is None

    assert counted("provider_problems_total", kind="unavailable") == before + 1


# ── what the API answers ─────────────────────────────────────────────────────


def small_app(error: Exception) -> TestClient:
    app = FastAPI()
    for kind in (ProviderBusy, RateLimitError, APIConnectionError, InternalServerError):
        app.add_exception_handler(kind, provider_problem_handler)

    @app.get("/model")
    def model():
        raise error

    return TestClient(app)


def test_a_busy_model_is_a_429_with_retry_after_and_no_internals() -> None:
    error = RateLimitError(
        "secret detail", response=response(429, **{"retry-after": "7"}), body=None
    )

    answer = small_app(error).get("/model")

    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "7"
    assert answer.json() == {"detail": BUSY_MESSAGE, "scope": "provider", "retry_after_seconds": 7}


def test_a_limit_here_is_the_same_429() -> None:
    answer = small_app(ProviderBusy("Haiku_model", "output_tpm", 25)).get("/model")

    assert answer.status_code == 429 and answer.headers["retry-after"] == "25"
    assert "Haiku_model" not in answer.text and "output_tpm" not in answer.text


def test_a_model_that_is_down_is_a_503_with_retry_after() -> None:
    answer = small_app(APIConnectionError(request=REQUEST)).get("/model")

    assert answer.status_code == 503
    assert answer.headers["retry-after"] == str(RETRY_DEFAULT_SECONDS)
    assert answer.json()["detail"] == UNAVAILABLE_MESSAGE


def test_the_real_app_has_the_handler_for_each_kind_of_model_failure() -> None:
    from ai_engineer_lab.api.main import app

    for kind in (ProviderBusy, RateLimitError, APIConnectionError, InternalServerError):
        assert app.exception_handlers[kind] is provider_problem_handler


# ── the streams: the same words, in the error event ──────────────────────────


def test_a_busy_model_in_the_chat_stream_is_told_with_a_time_to_retry(tracking) -> None:  # noqa: F811
    error = RateLimitError(
        "secret detail", response=response(429, **{"retry-after": "9"}), body=None
    )

    found = run_chat("What is MLflow?", llm(error=error))

    assert event_names(found) == ["error"]
    assert found[0].data == {"message": BUSY_MESSAGE, "status": 429, "retry_after": 9}


def test_a_model_that_is_down_in_the_chat_stream_is_a_503_event(tracking) -> None:  # noqa: F811
    found = run_chat("What is MLflow?", llm(error=APITimeoutError(request=REQUEST)))

    assert found[0].data["status"] == 503 and found[0].data["message"] == UNAVAILABLE_MESSAGE


def test_a_limit_here_in_the_chat_stream_is_the_busy_event(tracking) -> None:  # noqa: F811
    found = run_chat("What is MLflow?", llm(error=ProviderBusy("Haiku_model", "rpm", 4)))

    assert found[0].data == {"message": BUSY_MESSAGE, "status": 429, "retry_after": 4}


def test_a_busy_model_in_an_agent_run_is_an_error_event_with_the_same_words(
    api,  # noqa: F811
    monkeypatch,
) -> None:
    def run(question, **kwargs):
        raise ProviderBusy("Haiku_model", "output_tpm", 30)

    monkeypatch.setattr(routes_module, "run_supervisor", run)

    found = agent_events(api.as_role("member"))

    assert agent_kinds(found)[-1] == "error"
    assert found[-1][1] == {"message": BUSY_MESSAGE, "status": 429, "retry_after": 30}
