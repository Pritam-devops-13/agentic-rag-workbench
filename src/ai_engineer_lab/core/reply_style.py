"""How a person asks the model to answer: a preset (Precise, Balanced, Creative) or settings of their own (Custom).

The screen says "Creativity" and "Length", never temperature or top p. The presets are fixed sets of parameters that live
here, on the server, so they can be tuned without touching a screen and so a client cannot invent one. Custom is bounded:
every value has a range, and the reply length is capped by ``CHAT_MAX_OUTPUT_TOKENS``.

Only plain chat uses this. A registry agent's sampling is part of the version that was tested and promoted, so a person
cannot override it (docs/chat_reply_style.md).

A request with no style sends no parameters at all, exactly as before (the provider's own defaults).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

PRESET_NAMES = ("precise", "balanced", "creative")


@dataclass(frozen=True)
class ReplyStyle:
    name: str
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    # Added in front of the conversation as a system message: what the preset asks for in words.
    instruction: str | None = None

    def kwargs(self) -> dict[str, Any]:
        """Keyword arguments for ``chat.completions.create``: only what is set."""
        values = {
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
        }
        return {key: value for key, value in values.items() if value is not None}

    def cache_key(self) -> str:
        """An answer cached under one style must never be handed to another."""
        return f"{self.name}:{self.temperature}:{self.top_p}:{self.max_tokens}:{self.instruction or ''}"

    @property
    def cacheable(self) -> bool:
        """A Creative or Custom answer is meant to vary, so the same question is not answered from the cache."""
        return self.name in ("precise", "balanced")


PRESETS: dict[str, ReplyStyle] = {
    "precise": ReplyStyle(
        "precise",
        temperature=0.3,
        max_tokens=1024,
        instruction="Answer concisely and precisely. Get to the point, with no filler.",
    ),
    "balanced": ReplyStyle("balanced", temperature=0.8, max_tokens=2048),
    "creative": ReplyStyle(
        "creative",
        temperature=1.4,
        max_tokens=2048,
        instruction="Be exploratory and expansive. Offer alternatives and examples where they help.",
    ),
}


class CustomStyle(BaseModel):
    """The person's own settings. A field left out is the provider's default. Temperature is on the gateway's 0 to 2 scale (it
    halves it for Anthropic, whose own scale is 0 to 1), so the whole slider means something on every provider."""

    model_config = ConfigDict(extra="forbid")

    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.05, le=1.0)
    max_tokens: int | None = Field(default=None, ge=16, le=32_768)


def resolve_style(
    name: str | None, custom: CustomStyle | None, *, max_output_tokens: int
) -> ReplyStyle | None:
    """The style to answer in: None (send nothing), a preset, or Custom with its length held to the cap."""
    if name is None:
        return None
    if name in PRESETS:
        return PRESETS[name]
    own = custom or CustomStyle()
    return ReplyStyle(
        "custom",
        temperature=own.temperature,
        top_p=own.top_p,
        max_tokens=min(own.max_tokens, max_output_tokens) if own.max_tokens else None,
    )


# ── agents ───────────────────────────────────────────────────────────────────
#
# An agent run makes several model calls, and every step answers in JSON that is validated and retried. A person's style
# therefore reaches only what is safe: the *wording* of the final answer (an instruction), and the temperature of the step that
# writes it, never of routing or tool steps. Length is asked for in words, not in tokens: a token cap would cut the JSON off
# and fail validation. Variety of wording (top p) is not applied to agents at all.

_current_style: ContextVar[ReplyStyle | None] = ContextVar("reply_style", default=None)


@contextmanager
def use_reply_style(style: ReplyStyle | None) -> Iterator[None]:
    """The style the agent run inside this block is asked to answer in (None: the agent's own, as always)."""
    token = _current_style.set(style)
    try:
        yield
    finally:
        _current_style.reset(token)


def current_reply_style() -> ReplyStyle | None:
    return _current_style.get()


def answer_instruction(style: ReplyStyle | None) -> str | None:
    """What to add to an agent's prompt about its final answer: the preset's wording, or for Custom the length in words."""
    if style is None:
        return None
    if style.name == "custom":
        if style.max_tokens is None:
            return None
        words = max(10, round(style.max_tokens * 0.75 / 10) * 10)
        return f"Keep the answer to about {words} words at most."
    return style.instruction


def answer_temperature(style: ReplyStyle | None) -> float | None:
    """The temperature for the step that writes the final answer: the person's, or None to leave the agent's own."""
    return None if style is None else style.temperature
