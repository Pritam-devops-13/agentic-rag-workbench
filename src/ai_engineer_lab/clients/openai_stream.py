"""OpenAI chat-completion streaming negotiation with bounded parameter-fallback retries."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

from openai import OpenAI

from ai_engineer_lab.clients.style_call import (
    call_with_param_fallback,
    capture_param_fallbacks,
    style_kwargs,
)
from ai_engineer_lab.core.reply_style import ReplyStyle

_NOTHING = object()


def start_stream(
    llm_client: OpenAI,
    *,
    model: str,
    messages: list[dict[str, str]],
    kwargs: dict[str, Any],
    send_usage: bool,
) -> Iterator[Any]:
    """Open the model's stream and read its first chunk.

    A provider that refuses the request while streaming says so on the first read, not when the
    call is made, so that is where it has to be caught.
    """
    params: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        **kwargs,
    }
    if send_usage:
        params["stream_options"] = {"include_usage": True}
    stream = llm_client.chat.completions.create(**params)
    iterator = iter(stream)
    first = next(iterator, _NOTHING)
    return iterator if first is _NOTHING else itertools.chain([first], iterator)


def open_stream(
    llm_client: OpenAI,
    *,
    model: str,
    messages: list[dict[str, str]],
    style: ReplyStyle | None,
    send_usage: bool = True,
    min_output_tokens: int | None = None,
) -> tuple[Iterator[Any], list[str]]:
    """Start the model's answer, adapting to what the provider accepts, and report ignored fields.

    * ``stream_options`` (token usage at the end of the stream) is omitted if refused.
    * When a custom style sends both ``temperature`` and ``top_p`` and the provider allows only one,
      retries without ``top_p`` and records it in ``ignored``.
    * Newer models require ``max_completion_tokens`` instead of ``max_tokens`` or deprecate
      ``temperature`` / ``top_p``.
    """
    request_kwargs = style_kwargs(style, min_output_tokens)
    if send_usage:
        request_kwargs["stream_options"] = {"include_usage": True}
    allow_pair_drop = style is not None and style.name == "custom"

    def invoke(params: dict[str, Any]) -> Iterator[Any]:
        prior = state.effective_kwargs if state.active else None
        forwarded = {k: v for k, v in params.items() if k != "stream_options"}
        send = "stream_options" in params
        if prior is not None:
            for key in state.ignored:
                forwarded.pop(key, None)
            if "max_completion_tokens" in prior and "max_tokens" in forwarded:
                forwarded["max_completion_tokens"] = forwarded.pop("max_tokens")
            if state.drop_stream_options and "stream_options" not in prior:
                send = False
        return start_stream(
            llm_client, model=model, messages=messages, kwargs=forwarded, send_usage=send
        )

    # First-chunk refusals happen after ``llm._guarded`` returns, so the outer loop stays enabled
    # and merges any parameters ``_guarded`` already dropped before the stream started.
    with capture_param_fallbacks(
        allow_drop_top_p_on_conflict=allow_pair_drop,
        drop_stream_options=True,
    ) as state:
        stream, _, ignored = call_with_param_fallback(
            invoke,
            request_kwargs,
            max_retries=5,
            allow_drop_top_p_on_conflict=allow_pair_drop,
            drop_stream_options=True,
        )
    merged = list(dict.fromkeys([*state.ignored, *ignored]))
    return stream, merged
