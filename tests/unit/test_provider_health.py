"""What the model client really sends (every attempt counted) and the breaker that leaves a model alone when it keeps failing
(clients/provider_health.py), and the guard that joins them to every model call (clients/llm.py).

No test here waits for real time: the breaker and the attempt timer take a clock, and the SDK's sleep between retries is
replaced, so nothing depends on how busy the machine is."""

from __future__ import annotations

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
    OpenAI,
    RateLimitError,
)
from prometheus_client import REGISTRY

import ai_engineer_lab.clients.llm as llm_module
from ai_engineer_lab.api.errors import provider_problem_handler
from ai_engineer_lab.clients.provider_health import (
    PROBE_WAIT_SECONDS,
    CountingClient,
    EndpointBreaker,
    attempt_outcome,
    attempts_for,
    verdict,
)
from ai_engineer_lab.clients.provider_limits import (
    UNAVAILABLE_MESSAGE,
    ProviderBusy,
    ProviderCircuitOpen,
    describe_provider_error,
)
from ai_engineer_lab.jobs.errors import TransientError, classify

REQUEST = httpx.Request("POST", "http://gateway/v1/chat/completions")


def count(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ── errors as the SDK raises them ────────────────────────────────────────────


def server_error() -> InternalServerError:
    return InternalServerError("boom", response=httpx.Response(500, request=REQUEST), body=None)


def busy_error() -> RateLimitError:
    return RateLimitError("slow down", response=httpx.Response(429, request=REQUEST), body=None)


def bad_request() -> BadRequestError:
    body = {"detail": "the messages are not valid"}
    return BadRequestError(
        "bad", response=httpx.Response(400, request=REQUEST, json=body), body=body
    )


# ── attempts: every request the client sends is counted ──────────────────────


def sent_through(client: httpx.Client, model: str) -> httpx.Response:
    with attempts_for(model):
        return client.post("http://gateway/v1/chat/completions", json={})


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (200, "ok"),
        (204, "ok"),
        (400, "client_error"),
        (404, "client_error"),
        (429, "rate_limited"),
        (500, "server_error"),
        (503, "server_error"),
        (529, "server_error"),
    ],
)
def test_an_attempt_is_counted_under_how_it_ended(status: int, outcome: str) -> None:
    assert attempt_outcome(status) == outcome
    model = f"attempt-status-{status}"
    client = CountingClient(transport=httpx.MockTransport(lambda r: httpx.Response(status)))

    sent_through(client, model)

    assert count("provider_attempts_total", model=model, outcome=outcome) == 1


def test_a_request_that_times_out_is_counted_and_the_error_still_reaches_the_caller() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    client = CountingClient(transport=httpx.MockTransport(slow))

    with pytest.raises(httpx.ReadTimeout):
        sent_through(client, "attempt-timeout")

    assert count("provider_attempts_total", model="attempt-timeout", outcome="timeout") == 1


def test_a_connection_that_fails_is_counted_apart_from_a_timeout() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = CountingClient(transport=httpx.MockTransport(refused))

    with pytest.raises(httpx.ConnectError):
        sent_through(client, "attempt-refused")

    assert (
        count("provider_attempts_total", model="attempt-refused", outcome="connection_error") == 1
    )
    assert count("provider_attempts_total", model="attempt-refused", outcome="timeout") == 0


def test_a_request_outside_a_model_call_is_unguarded_and_the_label_is_given_back() -> None:
    client = CountingClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    before = count("provider_attempts_total", model="unguarded", outcome="ok")

    client.post("http://gateway/v1/embeddings", json={})
    sent_through(client, "attempt-inside")
    client.post("http://gateway/v1/embeddings", json={})

    assert count("provider_attempts_total", model="unguarded", outcome="ok") == before + 2
    assert count("provider_attempts_total", model="attempt-inside", outcome="ok") == 1


def test_how_long_an_attempt_took_is_recorded_by_the_clients_clock() -> None:
    clock = Clock()

    def answer(request: httpx.Request) -> httpx.Response:
        clock.advance(2.5)  # what the model took
        return httpx.Response(200)

    client = CountingClient(transport=httpx.MockTransport(answer), clock=clock)

    sent_through(client, "attempt-timed")

    assert count("provider_attempt_seconds_count", model="attempt-timed") == 1
    assert count("provider_attempt_seconds_sum", model="attempt-timed") == pytest.approx(2.5)


def test_the_client_keeps_the_sdks_own_defaults() -> None:
    client = CountingClient()

    assert client.follow_redirects is True
    assert client.timeout.connect == 5.0 and client.timeout.read == 600


# ── the SDK's own retries are what gets counted ──────────────────────────────


@pytest.fixture
def no_sleep(monkeypatch):
    """The SDK waits a moment between retries; a test does not."""
    monkeypatch.setattr("openai._base_client.time.sleep", lambda seconds: None)


def sdk_client(handler, *, retries: int) -> OpenAI:
    return OpenAI(
        base_url="http://gateway/v1",
        api_key="k",
        max_retries=retries,
        http_client=CountingClient(transport=httpx.MockTransport(handler)),
    )


ANSWER = {
    "id": "x",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}
    ],
}


def test_a_call_that_fails_every_time_is_one_call_and_retries_plus_one_attempts(no_sleep) -> None:
    client = llm_module._guarded(sdk_client(lambda r: httpx.Response(500, json={}), retries=2))

    with pytest.raises(InternalServerError):
        client.chat.completions.create(model="sdk-down", messages=[])

    assert count("provider_calls_total", model="sdk-down") == 1
    assert count("provider_attempts_total", model="sdk-down", outcome="server_error") == 3


def test_a_timeout_is_tried_again_and_each_try_is_counted(no_sleep) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    client = llm_module._guarded(sdk_client(slow, retries=1))

    with pytest.raises(APITimeoutError):
        client.chat.completions.create(model="sdk-slow", messages=[])

    assert count("provider_calls_total", model="sdk-slow") == 1
    assert count("provider_attempts_total", model="sdk-slow", outcome="timeout") == 2


def test_a_call_that_is_answered_at_once_is_one_attempt() -> None:
    client = llm_module._guarded(sdk_client(lambda r: httpx.Response(200, json=ANSWER), retries=1))

    answer = client.chat.completions.create(model="sdk-fine", messages=[])

    assert answer.choices[0].message.content == "hi"
    assert count("provider_calls_total", model="sdk-fine") == 1
    assert count("provider_attempts_total", model="sdk-fine", outcome="ok") == 1


def test_no_retries_means_one_attempt_even_when_it_fails(no_sleep) -> None:
    client = llm_module._guarded(sdk_client(lambda r: httpx.Response(503, json={}), retries=0))

    with pytest.raises(InternalServerError):
        client.chat.completions.create(model="sdk-once", messages=[])

    assert count("provider_attempts_total", model="sdk-once", outcome="server_error") == 1


# ── what a failed call says about the model ──────────────────────────────────


@pytest.mark.parametrize(
    ("make", "says"),
    [
        (server_error, False),
        (lambda: APIConnectionError(request=REQUEST), False),
        (lambda: APITimeoutError(request=REQUEST), False),
        (busy_error, True),  # it answered: it is busy
        (bad_request, True),  # it answered: the request was wrong
        (lambda: ValueError("a bug of ours"), None),
    ],
)
def test_a_failed_call_says_whether_the_model_answered(make, says) -> None:
    assert verdict(make()) is says


def test_a_gateway_5xx_that_wraps_a_rate_limit_is_an_answer_not_a_failure() -> None:
    body = {"detail": "upstream: rate limit exceeded"}
    error = InternalServerError(
        "wrapped", response=httpx.Response(500, request=REQUEST, json=body), body=body
    )

    assert verdict(error) is True


# ── the breaker on its own ───────────────────────────────────────────────────


def breaker_with(failures: int = 3, open_seconds: float = 30.0, rng=lambda: 0.5):
    clock = Clock()
    return EndpointBreaker(failures, open_seconds, clock=clock, rng=rng), clock


def fail(breaker: EndpointBreaker, model: str, times: int = 1) -> None:
    for _ in range(times):
        probe = breaker.before_call(model)
        breaker.after_call(model, False, probe)


def test_a_model_that_has_not_failed_is_let_through_and_keeps_no_record() -> None:
    breaker, _ = breaker_with()

    assert breaker.before_call("quiet") is False
    breaker.after_call("quiet", True)

    assert not breaker.is_open("quiet") and breaker._states == {}


def test_it_opens_on_the_nth_failure_in_a_row_and_not_before() -> None:
    breaker, _ = breaker_with(failures=3)

    fail(breaker, "m", 2)
    assert not breaker.is_open("m")
    breaker.before_call("m")  # still let through

    breaker.after_call("m", False)
    assert breaker.is_open("m")


def test_an_answer_ends_the_row_of_failures() -> None:
    breaker, _ = breaker_with(failures=3)

    fail(breaker, "m", 2)
    breaker.after_call("m", True)
    fail(breaker, "m", 2)

    assert not breaker.is_open("m"), "two, an answer, two: never three in a row"


def test_a_call_with_no_verdict_neither_counts_nor_ends_the_row() -> None:
    breaker, _ = breaker_with(failures=3)

    fail(breaker, "m", 2)
    breaker.after_call("m", None)
    assert not breaker.is_open("m")
    fail(breaker, "m", 1)

    assert breaker.is_open("m")


def test_an_open_breaker_refuses_with_the_time_that_is_left() -> None:
    breaker, clock = breaker_with(failures=2, open_seconds=30)
    fail(breaker, "m", 2)

    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")
    assert refused.value.retry_after == 30 and refused.value.endpoint == "m"

    clock.advance(12.4)
    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")
    assert refused.value.retry_after == 18, "what is left, rounded up"


def test_it_is_per_model_one_open_breaker_leaves_the_others_alone() -> None:
    breaker, _ = breaker_with(failures=2)
    fail(breaker, "down", 2)

    assert breaker.before_call("fine") is False
    with pytest.raises(ProviderCircuitOpen):
        breaker.before_call("down")


def test_after_the_open_time_exactly_one_call_is_let_through_to_test_the_model() -> None:
    breaker, clock = breaker_with(failures=2, open_seconds=30)
    fail(breaker, "m", 2)
    clock.advance(31)

    assert breaker.before_call("m") is True, "the test call"
    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")  # another call while the test is under way
    assert refused.value.retry_after == PROBE_WAIT_SECONDS


def test_a_test_call_that_is_answered_closes_the_breaker() -> None:
    breaker, clock = breaker_with(failures=2)
    fail(breaker, "m", 2)
    clock.advance(31)

    probe = breaker.before_call("m")
    breaker.after_call("m", True, probe)

    assert not breaker.is_open("m") and breaker.before_call("m") is False
    fail(breaker, "m", 1)
    assert not breaker.is_open("m"), "the row of failures starts again from nothing"


def test_a_test_call_that_fails_opens_it_again_for_the_whole_time() -> None:
    breaker, clock = breaker_with(failures=2, open_seconds=30)
    fail(breaker, "m", 2)
    clock.advance(31)

    probe = breaker.before_call("m")
    breaker.after_call("m", False, probe)

    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")
    assert refused.value.retry_after == 30


def test_a_test_call_that_ends_with_no_verdict_leaves_the_next_call_to_be_the_test() -> None:
    breaker, clock = breaker_with(failures=2)
    fail(breaker, "m", 2)
    clock.advance(31)

    probe = breaker.before_call("m")
    breaker.after_call("m", None, probe)  # for instance, refused by the provider limits

    assert breaker.before_call("m") is True


def test_a_late_failure_does_not_stretch_an_open_breaker() -> None:
    breaker, clock = breaker_with(failures=2, open_seconds=30)
    fail(breaker, "m", 2)
    clock.advance(20)

    breaker.after_call("m", False)  # a call that began before it opened, ending now

    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")
    assert refused.value.retry_after == 10


def test_a_late_answer_does_not_close_an_open_breaker() -> None:
    breaker, _ = breaker_with(failures=2)
    fail(breaker, "m", 2)

    breaker.after_call("m", True)  # a call that began before it opened

    assert breaker.is_open("m"), "only the test call decides"


def test_the_open_time_is_varied_by_a_quarter_either_way_so_replicas_do_not_test_together() -> None:
    shortest, _ = breaker_with(failures=1, open_seconds=40, rng=lambda: 0.0)
    longest, _ = breaker_with(failures=1, open_seconds=40, rng=lambda: 1.0)
    fail(shortest, "m")
    fail(longest, "m")

    with pytest.raises(ProviderCircuitOpen) as short:
        shortest.before_call("m")
    with pytest.raises(ProviderCircuitOpen) as long:
        longest.before_call("m")

    assert (short.value.retry_after, long.value.retry_after) == (30, 50)


def test_a_person_is_never_told_to_wait_more_than_the_longest_time_the_app_names() -> None:
    breaker, _ = breaker_with(failures=1, open_seconds=600)
    fail(breaker, "m")

    with pytest.raises(ProviderCircuitOpen) as refused:
        breaker.before_call("m")

    assert refused.value.retry_after == 60


def test_zero_failures_turns_the_breaker_off() -> None:
    breaker, _ = breaker_with(failures=0)

    fail(breaker, "m", 50)

    assert breaker.before_call("m") is False and breaker._states == {}


def test_it_can_be_reconfigured_and_reset() -> None:
    breaker, _ = breaker_with(failures=5)
    breaker.configure(2, 30.0)
    fail(breaker, "m", 2)
    assert breaker.is_open("m")

    breaker.reset()

    assert not breaker.is_open("m") and breaker.before_call("m") is False


def test_its_state_is_in_the_metrics() -> None:
    breaker, clock = breaker_with(failures=2)
    opened = count("provider_breaker_opened_total", model="metric-model")

    fail(breaker, "metric-model", 2)
    assert count("provider_breaker_open", model="metric-model") == 1
    assert count("provider_breaker_opened_total", model="metric-model") == opened + 1

    clock.advance(31)
    probe = breaker.before_call("metric-model")
    breaker.after_call("metric-model", True, probe)
    assert count("provider_breaker_open", model="metric-model") == 0


def test_the_message_for_the_log_does_not_contain_the_word_a_caller_reads_as_a_reason_to_retry() -> (
    None
):
    # graphs/model_routing.py calls again, without it, when an error mentions "temperature"
    assert "temperature" not in str(ProviderCircuitOpen("chat-fast", 20)).lower()


# ── the guard: the breaker and the counts at the one place a model is called ─


class Completions:
    """What ``chat.completions`` is: ``handler(kwargs)`` returns the answer or raises what the SDK would."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.handler(kwargs)


@pytest.fixture
def world(monkeypatch):
    clock = Clock()
    breaker = EndpointBreaker(3, 30.0, clock=clock, rng=lambda: 0.5)
    monkeypatch.setattr(llm_module, "breaker", breaker)
    checked: list = []
    state = SimpleNamespace(clock=clock, breaker=breaker, checked=checked, refuse=False)

    def check(endpoint):
        checked.append(endpoint)
        if state.refuse:
            raise ProviderBusy("m1", "rpm", 5)

    monkeypatch.setattr(llm_module, "check_provider_limits", check)
    return state


def guarded(handler, known=None):
    completions = Completions(handler)
    client = llm_module._guarded(
        SimpleNamespace(chat=SimpleNamespace(completions=completions)), None, known
    )
    return client, completions


def call(client, model: str = "m1", **kwargs):
    return client.chat.completions.create(model=model, messages=[], **kwargs)


def test_three_failed_calls_in_a_row_and_the_fourth_is_refused_before_anything_is_spent(world):
    def down(kwargs):
        raise server_error()

    client, completions = guarded(down)
    for _ in range(3):
        with pytest.raises(InternalServerError):
            call(client)

    with pytest.raises(ProviderCircuitOpen) as refused:
        call(client)

    assert len(completions.calls) == 3, "the fourth was never sent"
    assert len(world.checked) == 3, (
        "and it was not counted as a request against the provider's figures"
    )
    assert refused.value.retry_after == 30


def test_an_open_breaker_is_told_to_the_person_as_not_answering_with_a_time_to_retry() -> None:
    problem = describe_provider_error(ProviderCircuitOpen("m1", 18))

    assert (problem.status, problem.message, problem.retry_after, problem.kind) == (
        503,
        UNAVAILABLE_MESSAGE,
        18,
        "circuit_open",
    )


def test_a_refused_call_is_counted_as_a_provider_problem_of_its_own_kind() -> None:
    from ai_engineer_lab.clients.provider_limits import provider_problem

    before = count("provider_problems_total", kind="circuit_open")

    provider_problem(ProviderCircuitOpen("m1", 5))

    assert count("provider_problems_total", kind="circuit_open") == before + 1


def test_a_model_that_is_busy_is_never_left_alone_it_answered(world):
    def busy(kwargs):
        raise busy_error()

    client, completions = guarded(busy)
    for _ in range(10):
        with pytest.raises(RateLimitError):
            call(client)

    assert not world.breaker.is_open("m1") and len(completions.calls) == 10


def test_a_request_the_model_refuses_as_wrong_is_never_a_reason_to_leave_it_alone(world):
    def wrong(kwargs):
        raise bad_request()

    client, _ = guarded(wrong)
    for _ in range(10):
        with pytest.raises(BadRequestError):
            call(client)

    assert not world.breaker.is_open("m1")


def test_the_other_models_go_on_while_one_is_left_alone(world):
    def handler(kwargs):
        if kwargs["model"] == "down":
            raise server_error()
        return "answer"

    client, _ = guarded(handler)
    for _ in range(3):
        with pytest.raises(InternalServerError):
            call(client, "down")

    with pytest.raises(ProviderCircuitOpen):
        call(client, "down")
    assert call(client, "fine") == "answer"


def test_when_the_model_answers_its_test_call_everything_goes_through_again(world):
    state = {"down": True}

    def handler(kwargs):
        if state["down"]:
            raise server_error()
        return "answer"

    client, _ = guarded(handler)
    for _ in range(3):
        with pytest.raises(InternalServerError):
            call(client)
    with pytest.raises(ProviderCircuitOpen):
        call(client)

    world.clock.advance(31)
    state["down"] = False

    assert call(client) == "answer", "the test call"
    assert call(client) == "answer"
    assert not world.breaker.is_open("m1")


def test_when_the_test_call_fails_the_model_is_left_alone_for_another_whole_time(world):
    def down(kwargs):
        raise server_error()

    client, completions = guarded(down)
    for _ in range(3):
        with pytest.raises(InternalServerError):
            call(client)
    world.clock.advance(31)

    with pytest.raises(InternalServerError):  # the test call was sent, and failed
        call(client)
    with pytest.raises(ProviderCircuitOpen) as refused:
        call(client)

    assert len(completions.calls) == 4 and refused.value.retry_after == 30


def test_a_test_call_the_provider_limits_refuse_does_not_use_up_the_test(world):
    state = {"down": True}

    def handler(kwargs):
        if state["down"]:
            raise server_error()
        return "answer"

    client, _ = guarded(handler)
    for _ in range(3):
        with pytest.raises(InternalServerError):
            call(client)
    world.clock.advance(31)
    state["down"] = False

    world.refuse = True
    with pytest.raises(ProviderBusy):
        call(client)
    world.refuse = False

    assert call(client) == "answer", "still the test call: the model was never asked"
    assert not world.breaker.is_open("m1")


def test_a_bug_in_the_call_is_no_verdict_on_the_model(world):
    def broken(kwargs):
        raise ValueError("ours")

    client, _ = guarded(broken)
    for _ in range(10):
        with pytest.raises(ValueError):
            call(client)

    assert not world.breaker.is_open("m1")


def test_a_call_made_again_without_a_rejected_setting_is_one_logical_call_and_one_verdict(world):
    seen = []

    def handler(kwargs):
        seen.append(dict(kwargs))
        if "temperature" in kwargs:
            body = {"detail": "`temperature` is deprecated for this model."}
            raise BadRequestError(
                "bad", response=httpx.Response(400, request=REQUEST, json=body), body=body
            )
        return "answer"

    client, _ = guarded(handler)
    before = count("provider_calls_total", model="m-temperature")

    assert call(client, "m-temperature", temperature=0) == "answer"

    assert len(seen) == 2 and "temperature" not in seen[1]
    assert count("provider_calls_total", model="m-temperature") == before + 1


def test_a_model_name_the_app_does_not_know_is_counted_as_other_not_as_a_series_of_its_own(world):
    client, _ = guarded(lambda kwargs: "answer", known=frozenset({"known-model"}))
    other = count("provider_calls_total", model="other")

    call(client, "known-model")
    call(client, "made-up-by-a-caller")

    assert count("provider_calls_total", model="other") == other + 1
    assert (
        REGISTRY.get_sample_value("provider_calls_total", {"model": "made-up-by-a-caller"}) is None
    )
    assert count("provider_calls_total", model="known-model") >= 1


def test_a_model_the_organization_may_not_use_is_refused_before_the_breaker_is_asked(world):
    from ai_engineer_lab.clients.llm import ModelNotAllowed, restrict_models

    client, completions = guarded(lambda kwargs: "answer")
    restrict_models(frozenset({"allowed"}))
    try:
        with pytest.raises(ModelNotAllowed):
            call(client, "not-allowed")
    finally:
        restrict_models(None)

    assert completions.calls == [] and world.checked == []


# ── the app: how a refusal reaches a person and a job ────────────────────────


def test_the_api_answers_a_refused_call_as_503_with_retry_after_not_as_a_500() -> None:
    app = FastAPI()
    app.add_exception_handler(ProviderCircuitOpen, provider_problem_handler)

    @app.get("/ask")
    def ask():
        raise ProviderCircuitOpen("m1", 12)

    response = TestClient(app).get("/ask")

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "12"
    assert response.json()["detail"] == UNAVAILABLE_MESSAGE
    assert "m1" not in response.text, "no model or provider is named to the person"


def test_the_real_app_registers_the_handler_for_it() -> None:
    from ai_engineer_lab.api.main import app

    assert ProviderCircuitOpen in app.exception_handlers


def test_a_job_that_meets_an_open_breaker_waits_and_does_not_lose_an_attempt() -> None:
    error = classify(ProviderCircuitOpen("m1", 20))

    assert isinstance(error, TransientError)
    assert error.code == "provider_unavailable"
    assert error.retry_after == 20
    assert error.spends_attempt is False


def test_a_job_whose_model_was_called_and_did_not_answer_does_lose_an_attempt() -> None:
    error = classify(APITimeoutError(request=REQUEST))

    assert error.code == "provider_unavailable" and error.spends_attempt is True
