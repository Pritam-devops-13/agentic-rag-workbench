"""Anthropic Messages and OpenAI Responses request builders, parsers, and adapter registry for web search."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from ai_engineer_lab.clients._common import is_real_int
from ai_engineer_lab.clients.provider_limits import ProviderHTTPError
from ai_engineer_lab.clients.web_search_links import (
    MAX_RETURNED,
    Source,
    WebAnswer,
    _add_source,
)
from ai_engineer_lab.core.config import GatewayEndpoint

ANTHROPIC_TOOL = "web_search_20250305"
ANTHROPIC_PATH = "/anthropic/v1/messages"
OPENAI_PATH = "/openai/v1/responses"
MAX_QUERIES = 10
MAX_ROUNDS = 3

WebSearchPost = Callable[[str, dict[str, Any]], dict[str, Any]]


class WebSearchAdapter(Protocol):
    """Provider-specific execution contract for passthrough web search."""

    def run(
        self,
        endpoint: GatewayEndpoint,
        *,
        post: WebSearchPost,
        messages: list[dict[str, Any]],
        instructions: str | None,
        max_output_tokens: int,
        max_uses: int,
        allowed_domains: Sequence[str] = (),
    ) -> WebAnswer: ...


def anthropic_request(
    endpoint: GatewayEndpoint,
    *,
    messages: list[dict[str, Any]],
    instructions: str | None,
    max_output_tokens: int,
    max_uses: int,
    allowed_domains: Sequence[str] = (),
) -> dict[str, Any]:
    """The Messages API body. No sampling settings are sent: current Claude models reject non-defaults."""
    tool: dict[str, Any] = {"type": ANTHROPIC_TOOL, "name": "web_search", "max_uses": max_uses}
    if allowed_domains:
        tool["allowed_domains"] = list(allowed_domains)
    body: dict[str, Any] = {
        "model": endpoint.name,
        "max_tokens": max_output_tokens,
        "messages": messages,
        "tools": [tool],
    }
    if instructions:
        body["system"] = instructions
    return body


def read_anthropic(data: dict[str, Any]) -> tuple[WebAnswer, bool]:
    """One Messages API response as a ``WebAnswer``, and whether the provider paused a long turn."""
    texts: list[str] = []
    sources: list[Source] = []
    seen: set[str] = set()
    returned: list[Source] = []
    returned_seen: set[str] = set()
    queries: list[str] = []
    blocks = 0
    failed = 0
    raw_content = data.get("content")
    for block in raw_content if isinstance(raw_content, list) else ():
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if isinstance(text, str):
                texts.append(text)
            raw_citations = block.get("citations")
            for citation in raw_citations if isinstance(raw_citations, list) else ():
                if (
                    isinstance(citation, dict)
                    and citation.get("type") == "web_search_result_location"
                ):
                    _add_source(sources, seen, citation.get("title"), citation.get("url"))
        elif kind == "server_tool_use" and block.get("name") == "web_search":
            blocks += 1
            raw_input = block.get("input")
            query = raw_input.get("query") if isinstance(raw_input, dict) else None
            if isinstance(query, str) and query.strip():
                queries.append(query.strip())
        elif kind == "web_search_tool_result":
            content = block.get("content")
            if isinstance(content, dict) and content.get("type") == "web_search_tool_result_error":
                failed += 1
            elif isinstance(content, list):
                for result in content:
                    if isinstance(result, dict) and result.get("type") == "web_search_result":
                        _add_source(
                            returned,
                            returned_seen,
                            result.get("title"),
                            result.get("url"),
                            limit=MAX_RETURNED,
                        )
    raw_usage = data.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    server_tool_use = usage.get("server_tool_use")
    billed = (
        server_tool_use.get("web_search_requests")
        if isinstance(server_tool_use, dict)
        else None
    )
    searches = billed if is_real_int(billed) else max(blocks - failed, 0)
    stop = data.get("stop_reason")
    answer = WebAnswer(
        text="".join(texts),
        sources=sources,
        searches=searches,
        failed_searches=failed,
        input_tokens=int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        finish_reason="length" if stop == "max_tokens" else "refusal" if stop == "refusal" else None,
        queries=queries,
        returned=returned,
    )
    return answer, stop == "pause_turn"


def openai_request(
    endpoint: GatewayEndpoint,
    *,
    messages: list[dict[str, Any]],
    instructions: str | None,
    max_output_tokens: int,
    max_uses: int | None,
    allowed_domains: Sequence[str] = (),
) -> dict[str, Any]:
    """The Responses API body. ``store`` is off so the conversation is not kept at the provider."""
    tool: dict[str, Any] = {"type": "web_search"}
    if allowed_domains:
        tool["filters"] = {"allowed_domains": list(allowed_domains)}
    body: dict[str, Any] = {
        "model": endpoint.name,
        "input": messages,
        "tools": [tool],
        "max_output_tokens": max_output_tokens,
        "store": False,
    }
    if instructions:
        body["instructions"] = instructions
    if max_uses:
        body["max_tool_calls"] = max_uses
    return body


def _without_inline_citations(text: str, urls: list[str]) -> str:
    """Remove OpenAI inline ``([site](https://...))`` citations matching cited URLs."""
    original = text
    for url in urls:
        text = re.sub(r"[ \t]*\(\[[^\]]*\]\(" + re.escape(url) + r"\)\)", "", text)
    if text == original:
        return text
    return re.sub(r"[ \t]+([.,;:!?])", r"\1", re.sub(r"[ \t]{2,}", " ", text)).strip()


def read_openai(data: dict[str, Any]) -> WebAnswer:
    """One Responses API response as a ``WebAnswer``."""
    status = data.get("status")
    if status == "failed":
        error = str(data.get("error"))
        raise ProviderHTTPError(429 if "rate_limit" in error.lower() else 500, error)
    texts: list[str] = []
    sources: list[Source] = []
    seen: set[str] = set()
    searches = 0
    failed = 0
    queries: list[str] = []
    raw_output = data.get("output")
    for item in raw_output if isinstance(raw_output, list) else ():
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "web_search_call":
            if item.get("status") == "failed":
                failed += 1
            else:
                searches += 1
            raw_action = item.get("action")
            action = raw_action if isinstance(raw_action, dict) else {}
            if action.get("type") == "search":
                raw_queries = action.get("queries")
                asked = [
                    action.get("query"),
                    *(raw_queries if isinstance(raw_queries, list) else ()),
                ]
                queries.extend(q.strip() for q in asked if isinstance(q, str) and q.strip())
        elif kind == "message":
            raw_content = item.get("content")
            for part in raw_content if isinstance(raw_content, list) else ():
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                raw_annotations = part.get("annotations")
                cited = [
                    a
                    for a in (raw_annotations if isinstance(raw_annotations, list) else ())
                    if isinstance(a, dict) and a.get("type") == "url_citation"
                ]
                for annotation in cited:
                    _add_source(
                        sources,
                        seen,
                        annotation.get("title"),
                        annotation.get("url"),
                        clean=True,
                    )
                text = part.get("text")
                texts.append(
                    _without_inline_citations(
                        text if isinstance(text, str) else "",
                        [a["url"] for a in cited if isinstance(a.get("url"), str)],
                    )
                )
    raw_usage = data.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    incomplete = data.get("incomplete_details")
    reason = incomplete.get("reason") if isinstance(incomplete, dict) else None
    return WebAnswer(
        text="".join(texts),
        sources=sources,
        searches=searches,
        failed_searches=failed,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        finish_reason="length" if status == "incomplete" and reason == "max_output_tokens" else None,
        queries=list(dict.fromkeys(queries)),
        returned=list(sources),
    )


class AnthropicSearchAdapter:
    """Runs Anthropic Messages web search, continuing paused turns up to ``MAX_ROUNDS``."""

    def run(
        self,
        endpoint: GatewayEndpoint,
        *,
        post: WebSearchPost,
        messages: list[dict[str, Any]],
        instructions: str | None,
        max_output_tokens: int,
        max_uses: int,
        allowed_domains: Sequence[str] = (),
    ) -> WebAnswer:
        thread = list(messages)
        total = WebAnswer(text="")
        seen: set[str] = set()
        returned_seen: set[str] = set()
        for _ in range(MAX_ROUNDS):
            try:
                data = post(
                    ANTHROPIC_PATH,
                    anthropic_request(
                        endpoint,
                        messages=thread,
                        instructions=instructions,
                        max_output_tokens=max_output_tokens,
                        max_uses=max_uses,
                        allowed_domains=allowed_domains,
                    ),
                )
            except Exception as exc:
                # Preserve already-billed searches/tokens from earlier rounds so telemetry stays accurate.
                if total.searches or total.failed_searches or total.total_tokens:
                    exc.partial_answer = total  # type: ignore[attr-defined]
                raise
            part, paused = read_anthropic(data)
            total.text += part.text
            for source in part.sources:
                _add_source(total.sources, seen, source.title, source.url)
            for page in part.returned:
                _add_source(total.returned, returned_seen, page.title, page.url, limit=MAX_RETURNED)
            total.queries = [*total.queries, *part.queries][:MAX_QUERIES]
            total.searches += part.searches
            total.failed_searches += part.failed_searches
            total.input_tokens += part.input_tokens
            total.output_tokens += part.output_tokens
            total.finish_reason = part.finish_reason
            if not paused:
                break
            thread = [*thread, {"role": "assistant", "content": data.get("content") or []}]
        else:
            total.finish_reason = total.finish_reason or "length"
        return total


class OpenAISearchAdapter:
    """Runs OpenAI Responses web search, retrying once without ``max_tool_calls`` if refused."""

    def run(
        self,
        endpoint: GatewayEndpoint,
        *,
        post: WebSearchPost,
        messages: list[dict[str, Any]],
        instructions: str | None,
        max_output_tokens: int,
        max_uses: int,
        allowed_domains: Sequence[str] = (),
    ) -> WebAnswer:
        body = openai_request(
            endpoint,
            messages=messages,
            instructions=instructions,
            max_output_tokens=max_output_tokens,
            max_uses=max_uses,
            allowed_domains=allowed_domains,
        )
        try:
            return read_openai(post(OPENAI_PATH, body))
        except ProviderHTTPError as exc:
            if (
                exc.status_code == 400
                and "max_tool_calls" in exc.body.lower()
                and "max_tool_calls" in body
            ):
                del body["max_tool_calls"]
                return read_openai(post(OPENAI_PATH, body))
            raise


ADAPTERS: dict[str, WebSearchAdapter] = {
    "anthropic": AnthropicSearchAdapter(),
    "openai": OpenAISearchAdapter(),
}
