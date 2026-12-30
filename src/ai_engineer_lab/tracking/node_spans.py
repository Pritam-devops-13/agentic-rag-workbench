"""One MLflow span per agent step, with the tokens that step spent.

The API opens a ``chat-agent`` trace around an agent run. Decorating a graph node with
``traced_node`` adds a child span for it, so the trace shows where the time and the tokens went:
which step asked the model, how often it retried, what the tool returned.

Nothing happens when no trace is open (an agent run from a script, or in a test), so the same nodes
serve both uses, and no stray traces are created in whatever experiment happens to be active.

The span carries the text of the step's trace line (for example the tool call or the answer). That
text can contain what the user typed, so it passes through the redactor set with ``use_redactor``;
the API sets one that removes emails, keys and similar before anything is stored.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import mlflow
from mlflow.entities import SpanType

from ai_engineer_lab.clients.usage import stage
from ai_engineer_lab.core._types import is_real_int

TOKEN_USAGE_ATTRIBUTE = "mlflow.chat.tokenUsage"

_redactor: ContextVar[Callable[[str], str]] = ContextVar(
    "agent_span_redactor", default=lambda text: text
)


@contextmanager
def use_redactor(redact: Callable[[str], str]) -> Iterator[None]:
    """Apply ``redact`` to the text of every agent span opened inside the block."""
    token = _redactor.set(redact)
    try:
        yield
    finally:
        _redactor.reset(token)


def token_usage(total: int) -> dict[str, int]:
    """The usage MLflow reads from a span. Only a total is known for an agent step."""
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": total}


def _record_span_details(
    span: Any, tokens_before: int, lines_before: int, result: Any
) -> None:
    # A node returns a plain dict, or a Command carrying one in `.update`.
    update = result if isinstance(result, dict) else (getattr(result, "update", None) or {})
    raw_after = update.get("total_tokens")
    tokens_after = raw_after if is_real_int(raw_after) else tokens_before
    spent = tokens_after - tokens_before
    if spent > 0:
        span.set_attribute(TOKEN_USAGE_ATTRIBUTE, token_usage(spent))
    new_lines = update.get("trace", [])[lines_before:]
    if new_lines:
        redact = _redactor.get()
        span.set_outputs({"step": [redact(line) for line in new_lines]})
    goto = getattr(result, "goto", None)
    if goto:
        span.set_attribute("next_step", str(goto))


def traced_node(name: str, span_type: str = SpanType.CHAIN) -> Callable[[Callable], Callable]:
    """Wrap a graph node so that it appears as a child span of the open trace."""

    def decorator(node: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(node)
        def wrapper(state: dict, *args: Any, **kwargs: Any) -> Any:
            # Whatever model calls the node makes are attributed to it (clients/usage.py).
            with stage(name):
                if mlflow.get_current_active_span() is None:
                    return node(state, *args, **kwargs)
                with mlflow.start_span(name=name, span_type=span_type) as span:
                    raw_before = state.get("total_tokens", 0)
                    tokens_before = raw_before if is_real_int(raw_before) else 0
                    lines_before = len(state.get("trace", []))
                    result = node(state, *args, **kwargs)
                    _record_span_details(span, tokens_before, lines_before, result)
                return result

        return wrapper

    return decorator
