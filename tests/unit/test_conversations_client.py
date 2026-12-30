"""The console's client for saved conversations (httpx.MockTransport; no server)."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from ai_engineer_lab.clients.conversations import (
    ConversationsApi,
    answer_caption,
    label,
    messages_for_display,
)

pytestmark = pytest.mark.unit


def run(coroutine):
    return asyncio.run(coroutine)


def api_with(handler) -> tuple[ConversationsApi, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ConversationsApi(client, "http://gateway/"), client


def test_the_calls_go_to_the_conversation_endpoints() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.url.params.multi_items()))
        if request.method == "DELETE" and request.url.path == "/conversations":
            return httpx.Response(200, json={"deleted": 4})
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.method == "PATCH":
            return httpx.Response(200, json={"id": "c1", "title": "Fees"})
        if request.url.path == "/conversations":
            return httpx.Response(200, json=[{"id": "c1"}])
        return httpx.Response(
            200, json={"conversation": {"id": "c1"}, "messages": [], "has_earlier": False}
        )

    async def scenario():
        api, client = api_with(handler)
        async with client:
            return (
                await api.list(10),
                await api.get("c1", limit=5, before_seq=9),
                await api.rename("c1", "Fees"),
                await api.delete("c1"),
                await api.erase_mine(),
            )

    listed, got, renamed, deleted, erased = run(scenario())

    assert listed == [{"id": "c1"}] and got["has_earlier"] is False and renamed["title"] == "Fees"
    assert deleted is None and erased == 4
    assert calls == [
        ("GET", "/conversations", [("limit", "10")]),
        ("GET", "/conversations/c1", [("limit", "5"), ("before_seq", "9")]),
        ("PATCH", "/conversations/c1", []),
        ("DELETE", "/conversations/c1", []),
        ("DELETE", "/conversations", []),
    ]


def test_a_refusal_reaches_the_caller_as_a_status_error() -> None:
    async def scenario():
        api, client = api_with(lambda request: httpx.Response(404, json={"detail": "Not found."}))
        async with client:
            with pytest.raises(httpx.HTTPStatusError) as refused:
                await api.get("c1")
        return refused.value.response.status_code

    assert run(scenario()) == 404


def test_the_picker_label_says_what_it_is_about_how_big_and_when() -> None:
    text = label(
        {"title": "Refund policy", "message_count": 6, "updated_at": "2026-10-23T09:05:00Z"}
    )
    assert text == "Refund policy · 6 messages · 23 Oct 09:05"
    assert label({"title": "", "message_count": 1}) == "New conversation · 1 message"
    assert label({"title": "x", "message_count": 2, "updated_at": "garbage"}) == "x · 2 messages"


def test_stored_messages_become_the_consoles_own_list() -> None:
    detail = {
        "messages": [
            {
                "seq": 1,
                "role": "user",
                "content": "q",
                "source": "agent",
                "agent": None,
                "metadata": {},
            },
            {
                "seq": 2,
                "role": "assistant",
                "content": "a",
                "source": "agent",
                "agent": "agent",
                "metadata": {"model": "m"},
            },
            {"seq": 3, "role": "user", "content": "older row", "metadata": {}},
        ]
    }
    assert messages_for_display(detail) == [
        {"role": "user", "content": "q", "source": "agent", "metadata": {}},
        {
            "role": "assistant",
            "content": "a",
            "source": "agent",
            "metadata": {"model": "m", "agent": "agent"},
        },
        {"role": "user", "content": "older row", "source": "chat", "metadata": {}},
    ]


def test_the_line_under_a_stored_answer() -> None:
    caption = answer_caption(
        {"model": "m1", "total_tokens": 12, "cached": True, "trace_id": "tr-1", "truncated": True}
    )
    assert caption == "m1 · 12 tokens · from the cache · trace `tr-1` · shortened when stored"
    assert answer_caption({}) == ""


def test_an_agent_answer_names_its_agent_and_shows_the_split_and_the_cost() -> None:
    caption = answer_caption(
        {
            "agent": "agent",
            "model": "chat-general",
            "input_tokens": 1040,
            "output_tokens": 210,
            "total_tokens": 1250,
            "cost_usd": 0.0049,
        }
    )
    assert caption == "agent agent · chat-general · 1040 in / 210 out tokens · $0.0049"
    assert answer_caption({"total_tokens": 9}) == "9 tokens", "no split reported: just the total"
    assert answer_caption({"cost_usd": 0.0}) == "$0.0000", (
        "a free model shows zero; an unknown cost shows nothing"
    )
