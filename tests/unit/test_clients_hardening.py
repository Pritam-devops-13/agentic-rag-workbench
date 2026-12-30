"""Unit tests for clients Phase 1 & 2 hardening and web_search decomposition."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from ai_engineer_lab.clients import (
    cache,
    chat_history,
    conversation_title,
    conversations,
    jobs,
    llm,
    openai_stream,
    provider_limits,
    redis_state,
    style_call,
    usage,
    web_search,
)
from ai_engineer_lab.clients.provider_limits import RETRY_DEFAULT_SECONDS, ProviderHTTPError
from ai_engineer_lab.core import cancellation, deadline
from ai_engineer_lab.core.config import GatewayEndpoint
from ai_engineer_lab.core.reply_style import ReplyStyle

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_jobs_api_handles_html_503_via_error_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="<html>503 Service Unavailable</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = jobs.JobsApi(client, "http://api.local")
        with pytest.raises(jobs.JobsUnavailable, match="HTTP 503"):
            await api.recent()


@pytest.mark.parametrize("header", ["inf", "-inf", "nan", "not-a-number"])
def test_provider_limits_retry_after_handles_non_finite_values(header: str) -> None:
    class FakeError(Exception):
        def __init__(self, value: str) -> None:
            self.retry_header = value

    assert provider_limits._retry_after(FakeError(header)) == RETRY_DEFAULT_SECONDS


def test_llm_guarded_bounds_parameter_retries() -> None:
    calls = 0

    def always_refuses(*args, **kwargs):
        nonlocal calls
        calls += 1
        err = RuntimeError("temperature is unsupported")
        err.status_code = 400  # type: ignore[attr-defined]
        raise err

    fake_client = SimpleNamespace(
        timeout=10.0,
        chat=SimpleNamespace(completions=SimpleNamespace(create=always_refuses)),
    )
    guarded = llm._guarded(fake_client)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        guarded.chat.completions.create(model="m", messages=[], temperature=0.5)
    assert calls <= llm.MAX_PARAM_RETRIES


def test_web_search_post_disables_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake_post(url: str, **kwargs):
        seen.update(url=url, **kwargs)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(web_search.httpx, "post", fake_post)
    settings = SimpleNamespace(
        llm_base_url="http://gateway/gateway/mlflow/v1",
        llm_gateway_workspace="ws_1",
        web_search_timeout_seconds=10.0,
    )
    assert web_search._post(settings, "/openai/v1/responses", {"model": "m"}) == {"ok": True}
    assert seen["follow_redirects"] is False


def test_web_search_parsers_ignore_malformed_non_dict_blocks() -> None:
    anth, paused = web_search.read_anthropic(
        {
            "content": [
                "not-a-dict",
                {"type": "text", "text": "hello", "citations": ["bad"]},
                {"type": "server_tool_use", "name": "web_search", "input": "bad"},
            ],
            "usage": "not-a-dict",
        }
    )
    assert anth.text == "hello" and paused is False

    oai = web_search.read_openai(
        {
            "status": "completed",
            "output": [
                "not-a-dict",
                {"type": "web_search_call", "action": "bad"},
                {"type": "message", "content": ["bad", {"type": "output_text", "text": "ok", "annotations": "bad"}]},
            ],
            "usage": "bad",
            "incomplete_details": "bad",
        }
    )
    assert oai.text == "ok"


def test_trim_history_skips_non_string_content() -> None:
    messages = [
        {"role": "user", "content": None},  # type: ignore[dict-item]
        {"role": "user", "content": 123},  # type: ignore[dict-item]
        {"role": "user", "content": "valid"},
    ]
    assert chat_history.trim_history(messages) == [{"role": "user", "content": "valid"}]


def test_generate_title_returns_none_on_empty_choices() -> None:
    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = SimpleNamespace(choices=[])
    settings = SimpleNamespace(chat_title_model="", llm_model="m")
    assert conversation_title.generate_title("q", "a", settings, client=fake_client) is None  # type: ignore[arg-type]


def test_create_with_style_over_guarded_reports_real_ignored_and_cap() -> None:
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(dict(kwargs))
        if "top_p" in kwargs:
            err = RuntimeError("Cannot set both 'temperature' and 'top_p' parameters.")
            err.status_code = 422  # type: ignore[attr-defined]
            raise err
        if "max_tokens" in kwargs:
            err = RuntimeError("max_tokens is not supported by this model")
            err.status_code = 400  # type: ignore[attr-defined]
            raise err
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    raw = SimpleNamespace(timeout=10.0, chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    guarded = llm._guarded(raw)  # type: ignore[arg-type]
    both = ReplyStyle("custom", temperature=0.6, top_p=0.9, max_tokens=200)

    _, ignored, cap = style_call.create_with_style(
        guarded, model="m", messages=[{"role": "user", "content": "hi"}], style=both
    )

    assert ignored == ["top_p", "max_tokens"]
    assert cap is None
    assert len(calls) == 3


def test_open_stream_over_guarded_preserves_ignored_and_handles_first_chunk_error() -> None:
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(dict(kwargs))
        if "top_p" in kwargs:
            err = RuntimeError("Cannot set both 'temperature' and 'top_p' parameters.")
            err.status_code = 422  # type: ignore[attr-defined]
            raise err
        if "stream_options" in kwargs:

            def failing_iter():
                raise RuntimeError("stream_options is unsupported")
                yield  # pragma: no cover

            return failing_iter()
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))])])

    raw = SimpleNamespace(timeout=10.0, chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    guarded = llm._guarded(raw)  # type: ignore[arg-type]
    both = ReplyStyle("custom", temperature=0.5, top_p=0.9)

    stream, ignored = openai_stream.open_stream(
        guarded, model="m", messages=[{"role": "user", "content": "hi"}], style=both
    )

    assert list(stream)
    assert ignored == ["top_p"]
    assert len(calls) == 3
    assert "top_p" not in calls[-1] and "stream_options" not in calls[-1]


def test_guarded_does_not_drop_max_tokens_or_top_p_on_unrelated_errors() -> None:
    calls: list[dict] = []

    def range_error(**kwargs):
        calls.append(dict(kwargs))
        err = RuntimeError("max_tokens must be <= 4096")
        err.status_code = 400  # type: ignore[attr-defined]
        raise err

    raw = SimpleNamespace(timeout=10.0, chat=SimpleNamespace(completions=SimpleNamespace(create=range_error)))
    guarded = llm._guarded(raw)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="must be <= 4096"):
        guarded.chat.completions.create(model="m", messages=[], max_tokens=99999, temperature=0.5, top_p=0.9)

    assert len(calls) == 1


def test_scoped_allowed_models_restores_previous_state_on_exception() -> None:
    llm.restrict_models(frozenset({"outer"}))
    try:
        with pytest.raises(RuntimeError), llm.scoped_allowed_models(frozenset({"inner"})):
            assert llm.is_model_allowed("inner") is True
            assert llm.is_model_allowed("outer") is False
            raise RuntimeError("boom")
        assert llm.is_model_allowed("outer") is True
        assert llm.is_model_allowed("inner") is False
    finally:
        llm.restrict_models(None)


def test_web_answer_respects_cancellation_and_deadline_and_attaches_partial_answer() -> None:
    ep = GatewayEndpoint(name="Haiku_model", provider="anthropic", model="claude", secret_value={"k": "v"}, web_search=True)
    settings = SimpleNamespace(
        llm_base_url="http://gateway/gateway/mlflow/v1",
        llm_gateway_workspace="ws",
        web_search_enabled=True,
        web_search_max_uses=2,
        web_search_allowed_domains=(),
        web_search_timeout_seconds=30.0,
    )

    with cancellation.cancellable(lambda: True), pytest.raises(cancellation.RunCancelled):
        web_search.web_answer(settings, ep, messages=[{"role": "user", "content": "q"}], instructions=None, max_output_tokens=256)

    with deadline.run_deadline(0.2), pytest.raises(deadline.DeadlineExceeded):
        web_search.web_answer(settings, ep, messages=[{"role": "user", "content": "q"}], instructions=None, max_output_tokens=256)

    round_num = 0

    def flaky_post(path: str, body: dict) -> dict:
        nonlocal round_num
        round_num += 1
        if round_num == 1:
            return {
                "stop_reason": "pause_turn",
                "content": [{"type": "server_tool_use", "name": "web_search", "input": {"query": "q"}}],
                "usage": {"input_tokens": 100, "output_tokens": 20, "server_tool_use": {"web_search_requests": 1}},
            }
        raise ProviderHTTPError(503, "down")

    with pytest.raises(ProviderHTTPError) as exc_info:
        web_search.web_answer(
            settings,
            ep,
            messages=[{"role": "user", "content": "q"}],
            instructions=None,
            max_output_tokens=256,
            post=flaky_post,
        )
    partial = exc_info.value.partial_answer  # type: ignore[attr-defined]
    assert partial.searches == 1
    assert partial.total_tokens == 120


def test_provider_limits_uses_injected_and_configured_checker() -> None:
    ep = GatewayEndpoint(name="m", provider="openai", model="gpt", secret_value={"k": "v"}, rpm=5)
    seen: list[str] = []
    denial = SimpleNamespace(scope="rpm", used=5, limit=5, retry_after_seconds=12)

    with pytest.raises(provider_limits.ProviderBusy) as exc_info:
        provider_limits.check_provider_limits(ep, checker=lambda e: (seen.append(e.name), denial)[1])
    assert exc_info.value.retry_after == 12
    assert seen == ["m"]

    provider_limits.configure_limit_checker(lambda e: (seen.append(f"cfg:{e.name}"), None)[1])
    try:
        provider_limits.check_provider_limits(ep)
    finally:
        provider_limits.configure_limit_checker(None)
    assert seen == ["m", "cfg:m"]


def test_redis_health_stale_inflight_answer_does_not_clear_newer_failure() -> None:
    now = [10.0]
    health = redis_state.RedisHealth(clock=lambda: now[0])
    epoch = health.snapshot()
    health.failed(30.0)
    assert health.is_open() is True
    health.answered(expected_epoch=epoch)
    assert health.is_open() is True
    health.answered()
    assert health.is_open() is False


def test_prompt_cache_plan_scopes_semantic_key_by_tenant_and_namespace() -> None:
    plan_a = cache.build_prompt_cache_plan(
        model="m",
        system_prompt="sys",
        retrieved_context="ctx",
        user_prompt="q",
        namespace="docs",
        tenant_id="tenant-a",
    )
    plan_b = cache.build_prompt_cache_plan(
        model="m",
        system_prompt="sys",
        retrieved_context="ctx",
        user_prompt="q",
        namespace="docs",
        tenant_id="tenant-b",
    )
    assert plan_a.semantic_scope != plan_b.semantic_scope
    assert plan_a.prompt_cache_key != plan_b.prompt_cache_key
    assert plan_a.semantic_scope.startswith("tenant-a:docs:")


def test_usage_measure_accepts_injected_cost_fn() -> None:
    with usage.measure(cost_fn=lambda model, inp, out: (inp + out) * 0.001) as meter:
        usage.record(SimpleNamespace(prompt_tokens=10, completion_tokens=5), model="m", stage="s")
    assert meter.total_tokens == 15
    assert meter.total_cost_usd == 0.015


@pytest.mark.asyncio
async def test_api_clients_percent_encode_dynamic_ids_and_forward_idempotency_key() -> None:
    seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.raw_path.decode("ascii"), request.headers.get("Idempotency-Key")))
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(202, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        convs = conversations.ConversationsApi(client, "http://api.local")
        await convs.get("a/b?c#d")
        await convs.delete("x/y")
        jobs_api = jobs.JobsApi(client, "http://api.local")
        await jobs_api.cancel("j/1?z")
        await jobs.upload_document(
            client, "http://api.local", "a.txt", b"hi", "text/plain", idempotency_key="idem-1"
        )

    assert seen == [
        ("GET", "/conversations/a%2Fb%3Fc%23d?limit=100", None),
        ("DELETE", "/conversations/x%2Fy", None),
        ("POST", "/jobs/j%2F1%3Fz/cancel", None),
        ("POST", "/rag/documents", "idem-1"),
    ]
