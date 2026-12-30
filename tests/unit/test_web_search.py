"""Web search (clients/web_search.py): a chat question answered with the web, and the ``web_search`` tool an agent may call.

The provider runs the search; the gateway passes the call through. These tests keep the wire shapes honest (the requests built, the
responses read, the pages a person is shown), and the parts around them: what is counted, logged and stored for every search, the
limits an operator sets, and that an agent's tool is offered, timed and capped like the other tools."""

from __future__ import annotations

import copy
import json
from contextvars import ContextVar
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from prometheus_client import REGISTRY
from pydantic import ValidationError
from tests.unit.test_chat_agent_stream import events as agent_events
from tests.unit.test_chat_agent_version import (
    api,  # noqa: F401  (the fixture of the agent stream tests)
)
from tests.unit.test_chat_metrics import SETTINGS, event_names, llm, tracking  # noqa: F401

import ai_engineer_lab.api.routes as routes
import ai_engineer_lab.clients.web_search as web
import ai_engineer_lab.clients.web_search_links as web_links
import ai_engineer_lab.clients.web_search_providers as web_providers
from ai_engineer_lab.api.routes import ChatRequest
from ai_engineer_lab.clients.llm import restrict_models, use_llm_model
from ai_engineer_lab.clients.provider_limits import (
    ProviderBusy,
    ProviderHTTPError,
    ProviderUnreachable,
    describe_provider_error,
)
from ai_engineer_lab.clients.usage import measure
from ai_engineer_lab.core.config import GatewayEndpoint, Settings
from ai_engineer_lab.core.pricing import ModelPrice, search_cost_usd
from ai_engineer_lab.core.switches import SwitchState
from ai_engineer_lab.graphs.guards import safe_run_tool
from ai_engineer_lab.graphs.tools import TOOLS, run_tool, tool_catalog, tool_timeout

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _switch_is_on(monkeypatch):
    """The run-time switch is read from Redis; these tests are about the search, so it is on (tests/unit/test_chat_hardening.py covers it)."""
    monkeypatch.setattr(web, "switch_state", lambda *args, **kwargs: SwitchState())


def endpoint(name: str = "Haiku_model", provider: str = "anthropic", **fields) -> GatewayEndpoint:
    return GatewayEndpoint(
        name=name,
        provider=provider,
        model="claude-haiku-5-5" if provider == "anthropic" else "gpt-6-luna",
        secret_env={"api_key": "KEY"},
        web_search=True,
        **fields,
    )


HAIKU = endpoint()
LUNA = endpoint("Luna_model", "openai")
PRICE = ModelPrice(input_per_1k=0.0001, output_per_1k=0.0005, search_per_1k=10)

# What the gateway's Anthropic passthrough answered for one searched question (the shape of a real response).
ANTHROPIC = {
    "model": "claude-haiku-5-5",
    "role": "assistant",
    "stop_reason": "end_turn",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {
            "type": "server_tool_use",
            "id": "srv_1",
            "name": "web_search",
            "input": {"query": "top news today"},
        },
        {
            "type": "web_search_tool_result",
            "tool_use_id": "srv_1",
            "content": [
                {
                    "type": "web_search_result",
                    "title": "School news",
                    "url": "https://www.careerindia.com/news/a?utm=1",
                    "encrypted_content": "x",
                    "page_age": "0 days ago",
                },
                {
                    "type": "web_search_result",
                    "title": "Top stories",
                    "url": "https://www.euronews.com/top",
                    "encrypted_content": "y",
                    "page_age": None,
                },
                {
                    "type": "web_search_result",
                    "title": "Evil",
                    "url": "javascript:alert(1)",
                    "encrypted_content": "z",
                    "page_age": None,
                },
            ],
        },
        {"type": "text", "text": "Schools reopen "},
        {
            "type": "text",
            "text": "after the restrictions ended",
            "citations": [
                {
                    "type": "web_search_result_location",
                    "cited_text": "...",
                    "url": "https://www.careerindia.com/news/a?utm=1",
                    "title": "School news",
                    "encrypted_index": "e",
                },
                {
                    "type": "web_search_result_location",
                    "cited_text": "...",
                    "url": "https://www.careerindia.com/news/a?utm=1",
                    "title": "School news",
                    "encrypted_index": "e2",
                },
            ],
        },
        {"type": "text", "text": "."},
    ],
    "usage": {
        "input_tokens": 12845,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 708,
        "server_tool_use": {"web_search_requests": 1},
    },
}

OPENAI = {
    "status": "completed",
    "output": [
        {
            "type": "web_search_call",
            "id": "ws_1",
            "status": "completed",
            "action": {"type": "search", "query": "latest python version"},
        },
        {
            "type": "web_search_call",
            "id": "ws_2",
            "status": "completed",
            "action": {"type": "search", "query": "latest python version"},
        },
        {
            "type": "message",
            "role": "assistant",
            "content": [
                {
                    "type": "output_text",
                    "text": "Python 3.14 is out ([python.org](https://www.python.org/downloads/?utm_source=openai)). It is stable.",
                    "annotations": [
                        {
                            "type": "url_citation",
                            "start_index": 20,
                            "end_index": 80,
                            "url": "https://www.python.org/downloads/?utm_source=openai",
                            "title": "Download Python",
                        }
                    ],
                }
            ],
        },
    ],
    "usage": {"input_tokens": 9000, "output_tokens": 300, "total_tokens": 9300},
}

GATEWAY = SimpleNamespace(
    llm_base_url="http://mlflow:5000/gateway/mlflow/v1",
    llm_gateway_workspace="default",
    web_search_max_uses=3,
    web_search_timeout_seconds=30.0,
    web_search_allowed_domains=(),
)


# ── reading the answers ──────────────────────────────────────────────────────


def test_an_anthropic_answer_is_read_into_text_sources_queries_and_what_it_spent() -> None:
    answer, paused = web.read_anthropic(ANTHROPIC)

    assert paused is False
    assert (
        answer.text == "Schools reopen after the restrictions ended."
    )  # the pieces join with nothing between them
    assert answer.sources == [
        web.Source("School news", "https://www.careerindia.com/news/a?utm=1")
    ]  # cited twice, listed once
    assert answer.queries == ["top news today"]
    assert [page.title for page in answer.returned] == [
        "School news",
        "Top stories",
    ]  # every page returned, and never a javascript: one
    assert (answer.searches, answer.failed_searches) == (1, 0)
    assert (answer.input_tokens, answer.output_tokens, answer.total_tokens) == (12845, 708, 13553)
    assert answer.finish_reason is None and answer.outcome == "ok"


def test_searches_are_counted_from_the_providers_own_count_and_failed_ones_are_not_billed() -> None:
    failed = {
        "stop_reason": "end_turn",
        "content": [
            {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "q"}},
            {
                "type": "web_search_tool_result",
                "tool_use_id": "s",
                "content": {"type": "web_search_tool_result_error", "error_code": "unavailable"},
            },
            {"type": "text", "text": "From what I know."},
        ],
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }

    answer, _ = web.read_anthropic(failed)

    assert (answer.searches, answer.failed_searches) == (0, 1)
    assert answer.search_failed and answer.outcome == "search_failed"
    assert answer.queries == ["q"]  # what it tried is on the record too


def test_a_model_that_did_not_search_is_no_search() -> None:
    answer, _ = web.read_anthropic(
        {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "Hi."}],
            "usage": {"input_tokens": 5, "output_tokens": 2},
        }
    )

    assert answer.searches == 0 and answer.outcome == "no_search" and not answer.search_failed


def test_a_paused_turn_and_a_cut_off_answer_are_told_apart() -> None:
    assert web.read_anthropic({"stop_reason": "pause_turn", "content": []})[1] is True
    assert (
        web.read_anthropic({"stop_reason": "max_tokens", "content": []})[0].finish_reason
        == "length"
    )
    assert (
        web.read_anthropic({"stop_reason": "refusal", "content": []})[0].finish_reason == "refusal"
    )


def test_an_openai_answer_loses_the_inline_citations_and_the_tracking_parameter() -> None:
    answer = web.read_openai(OPENAI)

    assert (
        answer.text == "Python 3.14 is out. It is stable."
    )  # the sources are listed under the answer instead
    assert answer.sources == [web.Source("Download Python", "https://www.python.org/downloads/")]
    assert answer.queries == ["latest python version"]  # the repeated query is one query
    assert (answer.searches, answer.input_tokens, answer.output_tokens) == (2, 9000, 300)


def test_text_that_is_not_an_inline_citation_is_left_exactly_as_it_is() -> None:
    text = "See ([a](https://other.example/x)) for more."

    assert web_providers._without_inline_citations(text, ["https://www.python.org/downloads/"]) == text


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("https://a.example/p?utm_source=openai", "https://a.example/p"),
        ("https://a.example/p?utm_source=openai&x=1", "https://a.example/p?x=1"),
        ("https://a.example/p?x=1&utm_source=openai", "https://a.example/p?x=1"),
        ("https://a.example/p?x=1&utm_source=openai&y=2", "https://a.example/p?x=1&y=2"),
        ("https://a.example/p#top", "https://a.example/p#top"),
    ],
)
def test_the_openai_tracking_parameter_is_taken_off_an_address(raw: str, clean: str) -> None:
    assert web_links._clean_url(raw) == clean


def test_an_openai_response_that_failed_is_told_like_a_provider_error() -> None:
    with pytest.raises(ProviderHTTPError) as busy:
        web.read_openai({"status": "failed", "error": {"code": "rate_limit_exceeded"}})
    with pytest.raises(ProviderHTTPError) as down:
        web.read_openai({"status": "failed", "error": {"code": "server_error"}})

    assert describe_provider_error(busy.value).status == 429
    assert describe_provider_error(down.value).status == 503


@pytest.mark.parametrize(
    "url",
    ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "/relative", "", None, 5],
)
def test_only_a_plain_web_page_can_be_a_source(url) -> None:
    found: list[web.Source] = []

    web_links._add_source(found, set(), "t", url)

    assert found == []


def test_a_source_without_a_title_is_named_by_its_site() -> None:
    found: list[web.Source] = []

    web_links._add_source(found, set(), "", "https://www.example.org/a")

    assert found == [web.Source("www.example.org", "https://www.example.org/a")]


# ── the requests ─────────────────────────────────────────────────────────────


def test_the_anthropic_request_names_the_gateway_endpoint_and_the_search_tool_and_sends_no_sampling() -> (
    None
):
    body = web.anthropic_request(
        HAIKU,
        messages=[{"role": "user", "content": "q"}],
        instructions="Be brief.",
        max_output_tokens=2048,
        max_uses=3,
    )

    assert (
        body["model"] == "Haiku_model"
    )  # the gateway's endpoint name, not the provider's model id
    assert body["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]
    assert body["system"] == "Be brief." and body["max_tokens"] == 2048
    assert not {"temperature", "top_p", "top_k"} & set(body)


def test_the_openai_request_keeps_the_conversation_off_the_providers_servers() -> None:
    body = web.openai_request(
        LUNA,
        messages=[{"role": "user", "content": "q"}],
        instructions=None,
        max_output_tokens=8192,
        max_uses=3,
    )

    assert body["model"] == "Luna_model" and body["store"] is False
    assert body["tools"] == [{"type": "web_search"}]
    assert body["max_tool_calls"] == 3 and "instructions" not in body


def test_the_sites_a_search_may_use_go_to_the_provider_in_its_own_form() -> None:
    domains = ["reuters.com", "bbc.co.uk"]

    anthropic = web.anthropic_request(
        HAIKU,
        messages=[],
        instructions=None,
        max_output_tokens=1,
        max_uses=1,
        allowed_domains=domains,
    )
    openai = web.openai_request(
        LUNA,
        messages=[],
        instructions=None,
        max_output_tokens=1,
        max_uses=1,
        allowed_domains=domains,
    )

    assert anthropic["tools"][0]["allowed_domains"] == domains
    assert openai["tools"][0]["filters"] == {"allowed_domains": domains}
    assert (
        "allowed_domains"
        not in web.anthropic_request(
            HAIKU, messages=[], instructions=None, max_output_tokens=1, max_uses=1
        )["tools"][0]
    )


def test_the_passthrough_routes_hang_off_the_chat_route_of_the_same_gateway() -> None:
    assert web.gateway_root(GATEWAY) == "http://mlflow:5000/gateway"
    with pytest.raises(ValueError, match="must end with"):
        web.gateway_root(SimpleNamespace(llm_base_url="http://elsewhere/v1"))


# ── the call ─────────────────────────────────────────────────────────────────


class Wire:
    """Stands in for ``httpx.post``: answers in turn, and remembers what was sent."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.sent: list[dict] = []

    def __call__(self, url, json=None, headers=None, timeout=None, follow_redirects=False):
        # A copy: the code under test edits the body it sends when it asks again, and the record must keep what was sent.
        self.sent.append(
            {"url": url, "json": copy.deepcopy(json), "headers": headers, "timeout": timeout}
        )
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, payload = answer
        return httpx.Response(status, json=payload, request=httpx.Request("POST", url))


@pytest.fixture
def wire(monkeypatch):
    def install(*answers) -> Wire:
        fake = Wire(*answers)
        monkeypatch.setattr(web.httpx, "post", fake)
        monkeypatch.setattr(
            web, "check_provider_limits", lambda ep: fake.sent.append({"limits": ep.name})
        )
        return fake

    return install


def ask(endpoint_: GatewayEndpoint = HAIKU, settings=GATEWAY, **kwargs) -> web.WebAnswer:
    return web.web_answer(
        settings,
        endpoint_,
        messages=[{"role": "user", "content": "q"}],
        instructions=None,
        max_output_tokens=1024,
        **kwargs,
    )


def test_an_anthropic_search_goes_to_the_passthrough_route_with_the_workspace(wire) -> None:
    fake = wire((200, ANTHROPIC))

    answer = ask()

    call = fake.sent[1]
    assert call["url"] == "http://mlflow:5000/gateway/anthropic/v1/messages"
    assert call["headers"]["x-mlflow-workspace"] == "default"
    assert call["json"]["model"] == "Haiku_model"
    assert answer.text.startswith("Schools reopen")
    assert fake.sent[0] == {
        "limits": "Haiku_model"
    }  # the model's own per-minute figures are checked first, once


def test_an_openai_search_goes_to_the_responses_route(wire) -> None:
    fake = wire((200, OPENAI))

    answer = ask(LUNA)

    assert fake.sent[1]["url"] == "http://mlflow:5000/gateway/openai/v1/responses"
    assert answer.searches == 2


def test_the_operators_site_limit_is_sent_with_the_call(wire) -> None:
    fake = wire((200, ANTHROPIC))

    ask(
        settings=SimpleNamespace(
            **{**vars(GATEWAY), "web_search_allowed_domains": ("reuters.com",)}
        )
    )

    assert fake.sent[1]["json"]["tools"][0]["allowed_domains"] == ["reuters.com"]


def test_a_paused_turn_is_continued_with_the_providers_own_content_and_the_totals_add_up(
    wire,
) -> None:
    paused = {
        "stop_reason": "pause_turn",
        "content": [
            {"type": "text", "text": "Looking. "},
            {
                "type": "server_tool_use",
                "id": "s",
                "name": "web_search",
                "input": {"query": "first"},
            },
        ],
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }
    rest = {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": "Done."}],
        "usage": {"input_tokens": 200, "output_tokens": 20},
    }
    fake = wire((200, paused), (200, rest))

    answer = ask()

    assert (
        answer.text == "Looking. Done."
        and answer.input_tokens == 300
        and answer.output_tokens == 30
    )
    assert answer.queries == ["first"]
    second = fake.sent[2]["json"]["messages"]
    assert second[-1] == {
        "role": "assistant",
        "content": paused["content"],
    }  # unchanged, as the provider asks
    assert (
        sum(1 for sent in fake.sent if "limits" in sent) == 1
    )  # one request against the model's figures, not one per round


def test_a_search_that_never_stops_pausing_ends_as_cut_off(wire) -> None:
    paused = {
        "stop_reason": "pause_turn",
        "content": [],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    wire(*[(200, paused)] * web.MAX_ROUNDS)

    assert ask().finish_reason == "length"


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ((429, {"error": "slow down"}), 429),
        ((529, {"error": "overloaded"}), 503),
        ((500, {"error": "rate_limit"}), 429),
    ],
)
def test_a_provider_error_is_told_as_busy_or_not_answering(wire, answer, status) -> None:
    wire(answer)

    with pytest.raises(ProviderHTTPError) as caught:
        ask()

    assert describe_provider_error(caught.value).status == status


def test_a_call_that_gets_no_answer_is_not_answering(wire) -> None:
    wire(httpx.ConnectTimeout("slow"))

    with pytest.raises(ProviderUnreachable) as caught:
        ask()

    assert describe_provider_error(caught.value).status == 503


def test_a_provider_that_will_not_search_is_told_as_that_and_not_as_a_failure(wire) -> None:
    wire((400, {"error": {"message": "web search is not enabled for this organization"}}))

    with pytest.raises(web.WebSearchNotAvailable, match="not available"):
        ask()


def test_another_bad_request_is_not_mistaken_for_it(wire) -> None:
    wire((400, {"error": {"message": "max_tokens is too large"}}))

    with pytest.raises(ProviderHTTPError):
        ask()


def test_a_model_that_takes_no_cap_on_searches_is_asked_again_without_it(wire) -> None:
    fake = wire((400, {"error": {"message": "Unknown parameter: max_tool_calls"}}), (200, OPENAI))

    answer = ask(LUNA)

    assert answer.searches == 2
    assert "max_tool_calls" in fake.sent[1]["json"] and "max_tool_calls" not in fake.sent[2]["json"]


def test_a_site_limit_the_provider_will_not_take_fails_the_search_and_is_never_dropped(
    wire,
) -> None:
    fake = wire((400, {"error": {"message": "Unknown parameter: tools[0].filters"}}))

    with pytest.raises(ProviderHTTPError):
        ask(
            LUNA,
            settings=SimpleNamespace(
                **{**vars(GATEWAY), "web_search_allowed_domains": ("reuters.com",)}
            ),
        )

    assert (
        len([sent for sent in fake.sent if "url" in sent]) == 1
    )  # no second try without the limit


def test_a_model_the_organization_may_not_use_is_not_called(wire) -> None:
    fake = wire((200, ANTHROPIC))
    restrict_models(frozenset({"Luna_model"}))
    try:
        with pytest.raises(Exception, match="not available to your organization"):
            ask()
    finally:
        restrict_models(None)

    assert fake.sent == []


def test_a_model_whose_figures_are_used_up_is_refused_before_the_call(wire, monkeypatch) -> None:
    fake = wire((200, ANTHROPIC))

    def refuse(_endpoint):
        raise ProviderBusy("Haiku_model", "rpm", 7)

    monkeypatch.setattr(web, "check_provider_limits", refuse)

    with pytest.raises(ProviderBusy):
        ask()

    assert fake.sent == []


# ── the record of every search ───────────────────────────────────────────────


class Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, dict]] = []

    def info(self, message, extra=None):
        self.lines.append((message, extra["fields"]))


@pytest.fixture
def log(monkeypatch) -> Log:
    fake = Log()
    monkeypatch.setattr(
        "ai_engineer_lab.core.logging_config.configure_logging", lambda *a, **k: fake
    )
    return fake


def counted(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_every_search_is_counted_and_written_to_the_log_with_its_queries_and_pages(log) -> None:
    answer, _ = web.read_anthropic(ANTHROPIC)
    labels = {"source": "chat", "model": "Haiku_model"}
    calls, searches, sources = (
        counted("web_search_calls_total", outcome="ok", **labels),
        counted("web_searches_total", **labels),
        counted("web_search_sources_total", **labels),
    )

    web.record_web_search(
        source="chat",
        endpoint=HAIKU,
        outcome="ok",
        answer=answer,
        request_id="req-9",
        tenant_id="org_1",
        user_id="u1",
        latency_s=1.5,
    )

    assert counted("web_search_calls_total", outcome="ok", **labels) == calls + 1
    assert counted("web_searches_total", **labels) == searches + 1
    assert counted("web_search_sources_total", **labels) == sources + 1
    message, fields = log.lines[0]
    assert message == "web_search"
    assert (
        fields["event"],
        fields["source"],
        fields["request_id"],
        fields["tenant_id"],
        fields["user_id"],
    ) == ("web_search", "chat", "req-9", "org_1", "u1")
    assert (fields["model"], fields["provider"], fields["outcome"], fields["latency_ms"]) == (
        "Haiku_model",
        "anthropic",
        "ok",
        1500.0,
    )
    assert fields["queries"] == ["top news today"]
    assert fields["returned"] == [
        "https://www.careerindia.com/news/a",
        "https://www.euronews.com/top",
    ]
    assert fields["cited"] == [
        "https://www.careerindia.com/news/a"
    ]  # addresses without their query strings
    assert (fields["searches"], fields["input_tokens"], fields["output_tokens"]) == (1, 12845, 708)


def test_what_is_written_down_has_its_personal_data_replaced_and_its_length_bounded(log) -> None:
    answer = web.WebAnswer(
        text="x", queries=["weather for alice@example.com " + "very long " * 100]
    )

    web.record_web_search(
        source="agent",
        endpoint=LUNA,
        outcome="ok",
        answer=answer,
        asked="mail bob@example.com about it",
    )

    fields = log.lines[0][1]
    assert "alice@example.com" not in json.dumps(fields) and "bob@example.com" not in json.dumps(
        fields
    )
    assert len(fields["queries"][0]) <= web.LOGGED_QUERY_CHARS
    assert fields["asked"].startswith("mail ")


def test_a_search_that_failed_is_on_the_record_too(log) -> None:
    labels = {"source": "chat", "model": "Luna_model", "outcome": "unavailable"}
    before = counted("web_search_calls_total", **labels)

    web.record_web_search(
        source="chat",
        endpoint=LUNA,
        outcome="unavailable",
        error="ProviderUnreachable",
        request_id="r",
    )

    assert counted("web_search_calls_total", **labels) == before + 1
    assert (
        log.lines[0][1]["outcome"] == "unavailable"
        and log.lines[0][1]["error"] == "ProviderUnreachable"
    )
    assert "queries" not in log.lines[0][1]


def test_a_record_that_cannot_be_written_never_costs_the_answer(monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("ai_engineer_lab.core.logging_config.configure_logging", broken)

    web.record_web_search(source="chat", endpoint=HAIKU, outcome="ok")  # does not raise


# ── what the settings allow ──────────────────────────────────────────────────


def test_only_the_providers_with_a_passthrough_search_tool_may_be_given_web_search() -> None:
    assert endpoint(provider="anthropic").web_search and endpoint(provider="openai").web_search
    with pytest.raises(ValidationError, match="web_search is supported for"):
        GatewayEndpoint(
            name="g", provider="gemini", model="m", secret_env={"api_key": "K"}, web_search=True
        )


def test_a_model_may_not_search_unless_it_is_set_to() -> None:
    plain = GatewayEndpoint(name="p", provider="anthropic", model="m", secret_env={"api_key": "K"})

    assert plain.web_search is False


def test_searches_are_priced_apart_from_tokens_and_an_unpriced_model_costs_nothing_extra() -> None:
    settings = SimpleNamespace(llm_pricing={"Haiku_model": PRICE})

    assert search_cost_usd(settings, "Haiku_model", 3) == pytest.approx(0.03)
    assert search_cost_usd(settings, "Haiku_model", 0) == 0.0
    assert search_cost_usd(settings, "Other", 3) == 0.0
    assert search_cost_usd(SimpleNamespace(), "Haiku_model", 3) == 0.0
    assert ModelPrice(input_per_1k=1, output_per_1k=1).search_per_1k == 0


@pytest.mark.parametrize(
    ("value", "domains"),
    [
        ("reuters.com", ["reuters.com"]),
        ("Reuters.com, bbc.co.uk", ["reuters.com", "bbc.co.uk"]),
        ('["a.example"]', ["a.example"]),
    ],
)
def test_the_allowed_sites_are_bare_domains_in_a_list_or_separated_names(
    value: str, domains: list[str]
) -> None:
    assert (
        Settings(_env_file=None, web_search_allowed_domains=value).web_search_allowed_domains
        == domains
    )
    assert Settings(_env_file=None).web_search_allowed_domains == []


@pytest.mark.parametrize("value", ["https://reuters.com", "reuters", "bad domain"])
def test_an_allowed_site_that_is_not_a_bare_domain_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="bare domain"):
        Settings(_env_file=None, web_search_allowed_domains=value)


# ── the agent tool ───────────────────────────────────────────────────────────


def tool_settings(*endpoints, **extra):
    return SimpleNamespace(
        llm_model="Haiku_model",
        llm_gateway_endpoints=list(endpoints),
        llm_min_output_tokens={},
        llm_pricing={"Haiku_model": PRICE, "Luna_model": PRICE},
        guardrails_mode="enforce",
        web_search_enabled=True,
        **extra,
    )


@pytest.fixture
def tool(monkeypatch):
    """The tool with a configured model and a canned answer; returns what the search was asked."""
    asked: list[dict] = []

    def install(settings=None, answer=None, error=None):
        settings = settings or tool_settings(HAIKU)
        monkeypatch.setattr("ai_engineer_lab.core.config.get_settings", lambda: settings)

        def fake(_settings, ep, **kwargs):
            asked.append({"endpoint": ep.name, **kwargs})
            if error:
                raise error
            return answer or web.read_anthropic(ANTHROPIC)[0]

        monkeypatch.setattr(web, "web_answer", fake)
        return asked

    return install


def test_the_tool_is_in_the_registry_with_a_timeout_that_fits_a_search() -> None:
    assert "web_search" in TOOLS and tool_timeout("web_search") == 60.0
    assert tool_timeout("calculator") == 5.0 and tool_timeout("no-such-tool") == 5.0


def test_an_agent_is_offered_the_tool_only_while_some_model_is_set_up_to_search(
    monkeypatch,
) -> None:
    monkeypatch.setattr(web, "search_is_set_up", lambda settings=None: False)
    assert "web_search" not in tool_catalog() and "calculator" in tool_catalog()
    assert "web_search" not in tool_catalog({"calculator", "web_search"})

    monkeypatch.setattr(web, "search_is_set_up", lambda settings=None: True)
    assert "web_search:" in tool_catalog() and "web_search:" in tool_catalog({"web_search"})


def test_the_tool_answers_with_the_text_and_its_sources(tool) -> None:
    asked = tool()

    result = run_tool("web_search", "top news today")

    assert result.startswith(web.UNTRUSTED_NOTE)  # what an agent reads says what it is
    assert "Schools reopen after the restrictions ended." in result
    assert "Sources:\n- School news (https://www.careerindia.com/news/a?utm=1)" in result
    assert asked[0]["messages"] == [{"role": "user", "content": "top news today"}]
    assert asked[0]["instructions"] == web.AGENT_SEARCH_INSTRUCTIONS


def test_what_the_tool_spends_is_metered_with_the_search_fee_added(tool) -> None:
    tool()
    with measure() as meter:
        run_tool("web_search", "q")

    assert (meter.input_tokens, meter.output_tokens) == (12845, 708)
    assert meter.detail[0]["stage"] == "web_search" and meter.detail[0]["model"] == "Haiku_model"
    assert meter.total_cost_usd == pytest.approx(12845 / 1000 * 0.0001 + 708 / 1000 * 0.0005 + 0.01)


def test_the_run_collects_the_sources_queries_and_tokens_and_caps_how_often_the_tool_may_be_used(
    tool,
) -> None:
    tool()
    with web.collect_web_search(2, request_id="req-1", tenant_id="org_1", user_id="u1") as run:
        first = run_tool("web_search", "one")
        second = run_tool("web_search", "two")
        third = run_tool("web_search", "three")

    assert "Schools reopen" in first and "Schools reopen" in second
    assert third.startswith("tool error: this run has already made 2 web searches")
    assert (run.calls, run.searches, run.tokens) == (2, 2, 2 * 13553)
    assert run.source_dicts() == [
        {"title": "School news", "url": "https://www.careerindia.com/news/a?utm=1"}
    ]  # once, not twice
    assert run.queries == ["top news today", "top news today"]


def test_the_tool_says_so_when_no_model_may_search_or_it_has_nothing_to_search_for(tool) -> None:
    tool(tool_settings())

    assert run_tool("web_search", "q").startswith("tool error: web search is not set up")
    assert run_tool("web_search", "  ").startswith("tool error: no search question")


def test_the_tool_searches_with_the_model_the_agent_is_using_when_it_may_search(tool) -> None:
    asked = tool(tool_settings(HAIKU, LUNA))

    run_tool("web_search", "q")
    with use_llm_model("Luna_model"):
        run_tool("web_search", "q")

    assert [call["endpoint"] for call in asked] == ["Haiku_model", "Luna_model"]


def test_the_tool_never_picks_a_model_the_organization_may_not_use(tool) -> None:
    asked = tool(tool_settings(HAIKU, LUNA))
    restrict_models(frozenset({"Luna_model"}))
    try:
        run_tool("web_search", "q")
    finally:
        restrict_models(None)

    assert asked[0]["endpoint"] == "Luna_model"


@pytest.mark.parametrize(
    ("error", "words", "outcome"),
    [
        (ProviderBusy("Haiku_model", "rpm", 5), "busy", "busy"),
        (ProviderHTTPError(529, "overloaded"), "not answering", "unavailable"),
        (web.WebSearchNotAvailable(web.NOT_AVAILABLE_MESSAGE), "not available", "refused"),
    ],
)
def test_a_search_that_cannot_be_made_comes_back_as_a_tool_error_the_agent_can_answer_around(
    tool, log, error, words, outcome
) -> None:
    tool(error=error)

    result = run_tool("web_search", "q")

    assert result.startswith("tool error:") and words in result
    assert log.lines[0][1]["outcome"] == outcome and log.lines[0][1]["source"] == "agent"


def test_a_failure_that_is_a_bug_is_not_hidden(tool, log) -> None:
    tool(error=KeyError("oops"))

    with pytest.raises(KeyError):
        run_tool("web_search", "q")

    assert log.lines[0][1]["outcome"] == "error"


def test_every_use_of_the_tool_is_recorded_with_what_the_agent_asked_and_whose_run_it_is(
    tool, log
) -> None:
    tool()

    with web.collect_web_search(3, request_id="req-1", tenant_id="org_1", user_id="u1"):
        run_tool("web_search", "latest news")

    fields = log.lines[0][1]
    assert (
        fields["source"],
        fields["asked"],
        fields["request_id"],
        fields["tenant_id"],
        fields["user_id"],
    ) == ("agent", "latest news", "req-1", "org_1", "u1")
    assert fields["queries"] == ["top news today"] and fields["outcome"] == "ok"


# ── the tool runs inside its run ─────────────────────────────────────────────


def test_a_tool_runs_in_a_copy_of_the_runs_context() -> None:
    marker: ContextVar[str] = ContextVar("marker", default="outside")
    marker.set("the run")

    assert (
        safe_run_tool(lambda _: marker.get(), "") == "the run"
    )  # the model override, the allowed models and the collector reach it


# ── a chat question answered with the web ────────────────────────────────────

WEB_SETTINGS = SimpleNamespace(
    **{
        **vars(SETTINGS),
        "llm_pricing": {"Haiku_model": PRICE},
        "llm_min_output_tokens": {"Haiku_model": 8192},
    }
)


class NotAsked:
    """The plain chat client: a searched answer must never go through it."""

    class chat:
        class completions:
            @staticmethod
            def create(**kwargs):
                raise AssertionError("the chat completions route was used for a web search")


class Session:
    key = "conv-1"

    def __init__(self) -> None:
        self.saved: list[dict] = []

    def save(self, question, answer, *, source, answer_metadata=None, **_):
        self.saved.append({"question": question, "answer": answer, "metadata": answer_metadata})
        return {"history_saved": True, "conversation_id": "conv-1", "message_seq": 2}


@pytest.fixture
def searched(monkeypatch, tracking):  # noqa: F811
    """Chat with the web: returns a function that runs a question and the lists of what was asked, counted and recorded."""
    asked: list[dict] = []
    recorded: list[dict] = []
    tokens: list[dict] = []
    monkeypatch.setattr(routes, "record_web_search", lambda **kw: recorded.append(kw))
    monkeypatch.setattr(
        routes,
        "record_tokens",
        lambda tracker, user, count, rid, tenant, usage=None: tokens.append(
            {"count": count, "usage": usage}
        ),
    )

    def run(
        question="what is in the news?",
        *,
        answer=None,
        error=None,
        endpoint_=HAIKU,
        history=None,
        session=None,
        style=None,
        tenant_id="org_1",
    ):
        def fake(_settings, ep, **kwargs):
            asked.append({"endpoint": ep.name, **kwargs})
            if error:
                raise error
            return answer or web.read_anthropic(ANTHROPIC)[0]

        monkeypatch.setattr(routes, "web_answer", fake)
        return list(
            routes._stream_chat(
                question,
                tenant_id=tenant_id,
                request_id="req-1",
                user_id="user-1",
                settings=WEB_SETTINGS,
                llm_client=NotAsked,
                tracker=None,
                cache=SimpleNamespace(
                    lookup=lambda *a, **k: pytest.fail(
                        "a searched answer must not come from the cache"
                    )
                ),
                use_cache=True,
                model=endpoint_.name,
                history=history,
                history_session=session,
                style=style,
                web_search=endpoint_,
            )
        )

    run.asked, run.recorded, run.tokens = asked, recorded, tokens
    return run


def test_a_searched_answer_is_told_as_status_then_the_answer_then_done_with_its_sources(
    searched,
) -> None:
    events = searched()

    assert event_names(events) == ["status", "ttft", "token", "done"]
    assert events[0].data == {"stage": "searching"}
    assert events[2].data == {"content": "Schools reopen after the restrictions ended."}
    done = events[3].data
    assert done["sources"] == [
        {"title": "School news", "url": "https://www.careerindia.com/news/a?utm=1"}
    ]
    assert done["web_search"] == {"searches": 1, "failed": False}
    assert (
        done["model"],
        done["total_tokens"],
        done["input_tokens"],
        done["output_tokens"],
        done["cached"],
    ) == ("Haiku_model", 13553, 12845, 708, False)
    assert done["incomplete"] is None


def test_it_is_not_taken_from_the_cache_and_is_not_asked_of_the_chat_route(searched) -> None:
    searched()  # NotAsked and the cache would fail the test if either were used


def test_it_is_asked_with_the_conversation_the_cap_and_the_styles_wording(searched) -> None:
    style = SimpleNamespace(
        name="precise",
        instruction="Be brief.",
        kwargs=lambda: {"max_tokens": 1024},
        cache_key=lambda: "p",
        cacheable=True,
    )
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]

    searched(history=history, style=style)

    call = searched.asked[0]
    assert call["messages"] == [*history, {"role": "user", "content": "what is in the news?"}]
    assert call["instructions"] == "Be brief."
    assert (
        call["max_output_tokens"] == 8192
    )  # the style's 1024, raised to what this model needs to think and write


def test_the_cost_is_the_tokens_and_the_searches_and_the_ledger_says_so(searched) -> None:
    searched()

    usage = searched.tokens[0]["usage"][0]
    expected = 12845 / 1000 * 0.0001 + 708 / 1000 * 0.0005 + 0.01
    assert searched.tokens[0]["count"] == 13553
    assert usage.cost_usd == pytest.approx(expected)
    assert (usage.model, usage.source, usage.input_tokens, usage.output_tokens) == (
        "Haiku_model",
        "chat",
        12845,
        708,
    )


def test_the_run_in_mlflow_keeps_what_was_searched_and_every_page_returned(
    searched,
    tracking,  # noqa: F811
) -> None:
    searched()

    run = tracking.runs[0]
    assert run["params"]["web_search"] == "true" and run["metrics"]["web_searches"] == 1.0
    record = run["dicts"]["web_search.json"]
    assert record["queries"] == ["top news today"]
    assert [page["title"] for page in record["returned"]] == ["School news", "Top stories"]
    assert record["cited"] == [
        {"title": "School news", "url": "https://www.careerindia.com/news/a?utm=1"}
    ]
    attributes = tracking.spans[0]["start"]["attributes"]
    assert (
        attributes["chat.web_searches"] == 1 and attributes["chat.web_queries"] == "top news today"
    )
    assert tracking.spans[0]["start"]["tags"]["web_search"] == "true"


def test_every_call_is_recorded_with_who_asked(searched) -> None:
    searched()

    call = searched.recorded[0]
    assert (
        call["source"],
        call["outcome"],
        call["request_id"],
        call["tenant_id"],
        call["user_id"],
    ) == ("chat", "ok", "req-1", "org_1", "user-1")
    assert call["endpoint"].name == "Haiku_model" and call["answer"].queries == ["top news today"]


def test_the_saved_answer_keeps_its_sources_and_what_was_searched(searched) -> None:
    session = Session()

    events = searched(session=session)

    metadata = session.saved[0]["metadata"]
    assert metadata["sources"] == [
        {"title": "School news", "url": "https://www.careerindia.com/news/a?utm=1"}
    ]
    assert metadata["web_search"] == {"searches": 1, "failed": False, "queries": ["top news today"]}
    assert events[-1].data["conversation_id"] == "conv-1"
    assert (
        "queries" not in events[-1].data["web_search"]
    )  # what was searched for is kept, not sent to the screen


def test_personal_data_in_what_was_searched_for_is_replaced_before_it_is_stored(
    searched,
    tracking,  # noqa: F811
) -> None:
    answer = web.WebAnswer(
        text="ok",
        queries=["profile of alice@example.com"],
        searches=1,
        input_tokens=5,
        output_tokens=5,
    )
    session = Session()

    searched(answer=answer, session=session)

    stored = json.dumps([tracking.runs[0]["dicts"], session.saved[0]["metadata"]])
    assert "alice@example.com" not in stored


def test_the_answer_is_filtered_like_any_other_and_an_email_in_it_is_replaced(searched) -> None:
    answer = web.WebAnswer(
        text="Write to bob@example.com.", searches=1, input_tokens=5, output_tokens=5
    )

    events = searched(answer=answer)

    assert "bob@example.com" not in events[2].data["content"]


def test_a_search_that_failed_says_so_and_has_no_sources(searched) -> None:
    answer = web.WebAnswer(
        text="From what I know.", failed_searches=1, input_tokens=5, output_tokens=5, queries=["q"]
    )

    events = searched(answer=answer)

    done = events[-1].data
    assert done["web_search"] == {"searches": 0, "failed": True} and done["sources"] == []
    assert searched.recorded[0]["outcome"] == "search_failed"


def test_an_answer_that_came_back_empty_is_told_so_and_is_not_saved(searched) -> None:
    session = Session()

    events = searched(
        answer=web.WebAnswer(text="", input_tokens=5, output_tokens=0), session=session
    )

    assert event_names(events) == ["status", "ttft", "done"]
    assert events[-1].data["incomplete"] == "empty" and events[-1].data["history_saved"] is False
    assert session.saved == []


@pytest.mark.parametrize(
    ("error", "status", "outcome"),
    [
        (ProviderBusy("Haiku_model", "rpm", 7), 429, "busy"),
        (ProviderHTTPError(503, "down"), 503, "unavailable"),
        (ProviderUnreachable("t"), 503, "unavailable"),
        (web.WebSearchNotAvailable(web.NOT_AVAILABLE_MESSAGE), 422, "refused"),
    ],
)
def test_a_search_that_cannot_be_made_is_an_error_event_with_a_status_and_is_recorded(
    searched, error, status, outcome
) -> None:
    events = searched(error=error)

    assert event_names(events) == ["status", "error"]
    assert events[1].data["status"] == status
    assert (
        searched.recorded[0]["outcome"] == outcome
        and searched.recorded[0]["error"] == type(error).__name__
    )
    if status == 429:
        assert events[1].data["retry_after"] == 7


def test_a_bug_in_the_search_gives_the_person_a_reference_not_the_reason(searched) -> None:
    events = searched(error=RuntimeError("secret internals"))

    assert events[1].data["message"] == "The model could not answer. Reference: req-1"
    assert searched.recorded[0]["outcome"] == "error"


# ── who may ask for the web ──────────────────────────────────────────────────


def test_a_question_asks_for_the_web_only_when_it_says_so_and_the_model_may_search() -> None:
    plain = GatewayEndpoint(
        name="Plain", provider="anthropic", model="m", secret_env={"api_key": "K"}
    )
    settings = SimpleNamespace(
        llm_gateway_endpoints=[HAIKU, plain],
        llm_endpoints=["Haiku_model", "Plain"],
        llm_model="Haiku_model",
    )

    assert routes.chat_web_search(ChatRequest(question="q"), settings, "Haiku_model") is None
    assert (
        routes.chat_web_search(ChatRequest(question="q", web_search=True), settings, "Haiku_model")
        is HAIKU
    )
    with pytest.raises(HTTPException) as refused:
        routes.chat_web_search(ChatRequest(question="q", web_search=True), settings, "Plain")
    assert refused.value.status_code == 422 and "cannot search the web" in refused.value.detail


def test_the_model_list_says_which_models_may_search() -> None:
    plain = GatewayEndpoint(
        name="Plain", provider="anthropic", model="m", secret_env={"api_key": "K"}
    )
    settings = SimpleNamespace(
        llm_model="Haiku_model",
        llm_endpoints=["Haiku_model", "Luna_model", "Plain"],
        llm_gateway_endpoints=[HAIKU, LUNA, plain],
    )

    assert routes.chat_models(settings=settings).web_search == ["Haiku_model", "Luna_model"]
    settings.llm_endpoints = [
        "Haiku_model",
        "Plain",
    ]  # a model the organization may not use is not offered
    assert routes.chat_models(settings=settings).web_search == ["Haiku_model"]
    settings.llm_gateway_endpoints = [plain]
    assert routes.chat_models(settings=settings).web_search == []


# ── an agent run that searched ───────────────────────────────────────────────


def test_an_agent_run_that_searched_says_what_it_cited_and_counts_what_the_search_spent(
    api,  # noqa: F811
    monkeypatch,
) -> None:
    # The whole settings object, not a stand-in: the request's own checks (authorization) read it too.
    settings = Settings(
        _env_file=None,
        llm_gateway_endpoints=[HAIKU],
        llm_model="Haiku_model",
        llm_pricing={"Haiku_model": PRICE},
    )
    monkeypatch.setattr("ai_engineer_lab.core.config.get_settings", lambda: settings)
    monkeypatch.setattr(web, "web_answer", lambda _s, ep, **kw: web.read_anthropic(ANTHROPIC)[0])
    log = Log()
    monkeypatch.setattr(
        "ai_engineer_lab.core.logging_config.configure_logging", lambda *a, **k: log
    )

    def run(question, **kwargs):
        result = run_tool("web_search", "top news today")  # what the agent's tool step does
        return {
            "final_answer": "Schools reopen.",
            "trace": [result[:20]],
            "chain": ["billing"],
            "agent_versions": {},
            "prompt_versions": {},
            "total_tokens": 7,
        }

    monkeypatch.setattr(routes, "run_supervisor", run)

    found = dict(agent_events(api.as_role("member")))

    done = found["done"]
    assert done["sources"] == [
        {"title": "School news", "url": "https://www.careerindia.com/news/a?utm=1"}
    ]
    assert done["web_searches"] == 1
    assert done["total_tokens"] == 7 + 13553  # the run's own tokens and the search's
    assert done["cost_usd"] == pytest.approx(12845 / 1000 * 0.0001 + 708 / 1000 * 0.0005 + 0.01)
    searches = [
        fields for message, fields in log.lines if message == "web_search"
    ]  # the request log shares this logger
    assert (
        len(searches) == 1
        and searches[0]["source"] == "agent"
        and searches[0]["queries"] == ["top news today"]
    )
    assert {"request_id", "tenant_id", "user_id"} <= set(
        searches[0]
    )  # whose run it was (no sign-in here, so no organization)


def test_an_agent_run_that_did_not_search_has_no_sources(api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(
        routes,
        "run_supervisor",
        lambda question, **kw: {
            "final_answer": "ok",
            "trace": [],
            "chain": ["billing"],
            "agent_versions": {},
            "prompt_versions": {},
            "total_tokens": 3,
        },
    )

    done = dict(agent_events(api.as_role("member")))["done"]

    assert done["sources"] is None and done["web_searches"] is None and done["total_tokens"] == 3
