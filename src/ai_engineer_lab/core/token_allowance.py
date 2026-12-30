"""The tokens a step of a run may still spend, checked *before* a model call is sent.

``graphs/guards.py: guard_token_budget`` looks back: it refuses a call when the run has *already* spent its budget. That stops
the next call but never the one that crosses the line, so a run with 5,900 of 6,000 tokens spent still sends a call that can
cost 4,000 more. This module looks forward. The graph node that is about to make a call says how many tokens the run has left
(``token_allowance``); the one place a model is actually called (``clients/llm.py: _guarded``) estimates what the call could
cost and refuses it (``TokenBudgetExceeded``) when that is more than is left. After a call that was sent, the tokens it used
are taken off what is left, so a step that makes several calls spends from one allowance.

What a call could cost is two figures added together:

* **The prompt**, estimated from its characters (``estimate_prompt_tokens``): a count by a tokenizer would need the provider's
  tokenizer, and the endpoints differ. Three characters to a token is on the safe side for English and is not for every
  language, which is why the figure is an *estimate*.
* **The answer**, which is bounded by ``max_tokens`` when the call has one. When it has none, the bound is an estimate too
  (``AGENT_OUTPUT_ESTIMATE_TOKENS``): the model may write more. An agent that must never exceed its budget sets ``max_tokens``.

So this is a guard with a margin of error, not a hard cap: it makes a run that cannot afford its next call stop where it is,
instead of finding out afterwards. The real spend is still what the provider reports, and it is still what is counted
(``state["total_tokens"]``, the usage record and the person's daily budget).

It is a ContextVar, like the run's deadline (core/deadline.py), so it follows the run onto the threads that copy its context
and is not seen by anything else on the process. Outside a ``token_allowance`` block nothing is checked, so a route that is not
an agent run, a background job and every existing caller behave exactly as before.

This module imports nothing from the app, so both the graph code and the client can use it without a cycle.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ai_engineer_lab.core._types import is_real_int

# Characters to a token, for the estimate. Lower is the safer side: it counts more tokens for the same text.
CHARS_PER_TOKEN = 3
# What a message costs beyond its text (the role and the framing the provider adds around it).
TOKENS_PER_MESSAGE = 4


class TokenBudgetExceeded(Exception):
    """A run's token spend is at or over its ceiling, or the next call would take it over.

    ``graphs/guards.py`` re-exports this name; it lives here so that the model client can raise it without importing a graph."""


@dataclass
class Allowance:
    remaining: int  # tokens the step may still spend; falls as calls are made
    default_output_tokens: int  # the bound on an answer when a call sets no max_tokens
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def snapshot_remaining(self) -> int:
        with self._lock:
            return self.remaining

    def consume(self, tokens: int) -> None:
        with self._lock:
            self.remaining -= tokens


_allowance: ContextVar[Allowance | None] = ContextVar("token_allowance", default=None)


@contextmanager
def token_allowance(remaining: int, *, default_output_tokens: int = 1024) -> Iterator[Allowance]:
    """Let the calls made inside this block spend at most ``remaining`` tokens in all.

    A nested block starts a new allowance and puts the outer one back on leaving: a step is given what the *run* has left, so
    the outer figure is never lower than the inner one in practice, and the inner one is the one that is checked."""
    allowance = Allowance(
        remaining=int(remaining), default_output_tokens=max(0, int(default_output_tokens))
    )
    token = _allowance.set(allowance)
    try:
        yield allowance
    finally:
        _allowance.reset(token)


def current() -> Allowance | None:
    return _allowance.get()


def estimate_prompt_tokens(messages: Iterable[Mapping[str, Any]] | None) -> int:
    """Tokens a list of chat messages is estimated to cost: a third of a token a character, plus a few per message.

    A message whose content is not text (a list of parts, as a vision message has) counts the text parts it has."""
    total = 0
    for message in messages or ():
        content = message.get("content") if isinstance(message, Mapping) else None
        if isinstance(content, str):
            chars = len(content)
        elif isinstance(content, list):
            chars = sum(
                len(part.get("text", ""))
                for part in content
                if isinstance(part, Mapping) and isinstance(part.get("text"), str)
            )
        else:
            chars = 0
        total += math.ceil(chars / CHARS_PER_TOKEN) + TOKENS_PER_MESSAGE
    return total


def check_call(
    messages: Iterable[Mapping[str, Any]] | None, max_output_tokens: int | None = None
) -> None:
    """Refuse a call that could take the step past its allowance. Does nothing outside a ``token_allowance`` block.

    Raises ``TokenBudgetExceeded`` naming both figures, so the log says whether the prompt or the answer bound is what did not
    fit. The message is for the log; what a person is told is chosen by the node that catches it."""
    allowance = _allowance.get()
    if allowance is None:
        return
    prompt = estimate_prompt_tokens(messages)
    bound = (
        max_output_tokens
        if is_real_int(max_output_tokens) and max_output_tokens > 0
        else allowance.default_output_tokens
    )
    remaining = allowance.snapshot_remaining()
    if prompt + bound > remaining:
        raise TokenBudgetExceeded(
            f"the next call could cost about {prompt + bound} tokens (prompt about {prompt}, answer up to {bound}) "
            f"and the run has {max(remaining, 0)} left"
        )


def spend(tokens: int | None) -> None:
    """Take what a call that was sent used off the allowance. Does nothing outside a ``token_allowance`` block."""
    allowance = _allowance.get()
    if allowance is not None and is_real_int(tokens) and tokens > 0:
        allowance.consume(tokens)


def tokens_used(result: Any) -> int:
    """The total tokens a completion reports, or 0 when it reports none (a stream, a provider that omits usage, a test fake)."""
    usage = getattr(result, "usage", None)
    total = getattr(usage, "total_tokens", None)
    return total if is_real_int(total) else 0
