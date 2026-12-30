"""Counting the tokens a request spends, split into what was sent and what came back, and what each call cost.

The agents add up one total per model call. A caller that wants the split (to store it with the answer) opens
``measure()`` around the run; each model call reports its usage with ``record(response.usage, model=...)``. Outside a
``measure()`` block ``record`` does nothing, so the calls cost nothing for everyone else.

Each call is also kept, in order, with the stage that made it (the graph node's name, or ``model-routing`` for the
classifier), its model, its tokens and its cost: that is the per-node breakdown saved with an agent's answer. At most
``MAX_CALLS`` are kept; the totals still count every call.

The meter is one mutable object held in a context variable, so calls made on other threads of the same run (LangGraph
copies the context into them) add to the same totals.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ai_engineer_lab.clients._common import is_real_number

MAX_CALLS = 30
UNKNOWN_STAGE = "unknown"

CostFn = Callable[[str | None, int, int], float | None]


def _default_cost(model: str | None, prompt_tokens: int, completion_tokens: int) -> float | None:
    from ai_engineer_lab.core.config import get_settings
    from ai_engineer_lab.core.pricing import cost_usd

    return cost_usd(get_settings(), model, prompt_tokens, completion_tokens)


@dataclass
class ModelUsage:
    """What one model spent inside a run: exact totals, however many calls the run made."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0  # the priced calls' cost
    unpriced_calls: int = 0


@dataclass
class UsageMeter:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0  # model calls that reported usage
    cost_usd: float = 0.0  # the priced calls' cost (ai_engineer_lab/core/pricing.py)
    unpriced_calls: int = (
        0  # reported usage, but the model has no price: the run's cost is then unknown
    )
    detail: list[dict[str, Any]] = field(
        default_factory=list
    )  # one entry per call, in order (bounded)
    # The same totals per model (never bounded, unlike ``detail``): what the usage ledger is written from.
    by_model: dict[str, ModelUsage] = field(default_factory=dict)
    cost_fn: CostFn | None = field(default=None, repr=False, compare=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def total_cost_usd(self) -> float | None:
        """The run's cost, or None when nothing was measured or any call's model has no price."""
        return round(self.cost_usd, 8) if self.calls and not self.unpriced_calls else None

    def add(
        self,
        usage: Any,
        model: str | None = None,
        stage: str | None = None,
        extra_cost_usd: float = 0.0,
    ) -> None:
        prompt = _count(getattr(usage, "prompt_tokens", None))
        completion = _count(getattr(usage, "completion_tokens", None))
        if prompt is None and completion is None:
            return  # the provider reported nothing (or only a total): do not invent a split
        pricer = self.cost_fn or _default_cost
        cost = pricer(model, prompt or 0, completion or 0)
        if cost is not None:
            cost += extra_cost_usd  # what the call cost besides its tokens (a web search): unknown stays unknown
        with self._lock:
            self.input_tokens += prompt or 0
            self.output_tokens += completion or 0
            self.calls += 1
            used = self.by_model.setdefault(model or "", ModelUsage())
            used.calls += 1
            used.input_tokens += prompt or 0
            used.output_tokens += completion or 0
            if cost is None:
                self.unpriced_calls += 1
                used.unpriced_calls += 1
            else:
                self.cost_usd += cost
                used.cost_usd += cost
            if len(self.detail) < MAX_CALLS:
                self.detail.append(
                    {
                        "stage": stage or _stage.get() or UNKNOWN_STAGE,
                        "model": model,
                        "input_tokens": prompt or 0,
                        "output_tokens": completion or 0,
                        # Left out when the model has no price: unknown is not zero.
                        **({"cost_usd": round(cost, 8)} if cost is not None else {}),
                    }
                )


_current: ContextVar[UsageMeter | None] = ContextVar("usage_meter", default=None)
_stage: ContextVar[str | None] = ContextVar("usage_stage", default=None)


def _count(value: Any) -> int | None:
    return int(value) if is_real_number(value) else None


@contextmanager
def measure(*, cost_fn: CostFn | None = None) -> Iterator[UsageMeter]:
    meter = UsageMeter(cost_fn=cost_fn)
    token = _current.set(meter)
    try:
        yield meter
    finally:
        _current.reset(token)


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Name the part of the run whose model calls are recorded inside this block (a graph node)."""
    token = _stage.set(name)
    try:
        yield
    finally:
        _stage.reset(token)


def record(
    usage: Any, model: str | None = None, stage: str | None = None, extra_cost_usd: float = 0.0
) -> None:
    """Report one model call's usage (its model, and the stage that made it) to the enclosing ``measure()``.

    ``extra_cost_usd`` is what the call cost besides its tokens, a web search's fee; it is added to a priced call's cost."""
    meter = _current.get()
    if meter is not None and usage is not None:
        meter.add(usage, model, stage, extra_cost_usd)
