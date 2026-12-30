"""Circuit breakers for agent loops, failing tools, and runaway token use.

LangGraph already has ONE built-in circuit breaker: recursion_limit (passed as
config={"recursion_limit": N} to invoke()/stream()), which raises
langgraph.errors.GraphRecursionError once a run crosses N supersteps. Verified
empirically before writing this: a graph that loops forever, capped at
recursion_limit=5, raised exactly that error at step 5 — nothing to build
there, just use it.

That built-in is generic, though — it doesn't say WHICH node or counter
tripped it, doesn't distinguish "legitimately long-running graph" from "stuck
in a bug", and covers nothing about token spend or a misbehaving tool. This
module adds three narrower, clearer guards any node can call:

    guard_step_count()    — a node-local step counter with a descriptive
                             exception, instead of relying solely on the
                             generic GraphRecursionError
    guard_token_budget()  — halts a run before it blows through a token
                             ceiling, rather than only noticing after the
                             fact in an MLflow metric. It looks back (the run
                             has ALREADY spent its budget); the check that
                             looks forward, at the next call, is
                             core/token_allowance.py. Both raise the same
                             TokenBudgetExceeded.
    safe_run_tool()       — catches ANY exception from a tool call (not just
                             the ones tools.py's own functions already handle
                             internally) and enforces a timeout, so one bad
                             tool can't take down the whole graph

The canonical agent's bounded retry counters are the same idea as
``guard_step_count``; this module exposes reusable guards for other workflows.
"""
from __future__ import annotations

import concurrent.futures
import contextvars
from collections.abc import Callable, Mapping
from typing import Any

from ai_engineer_lab.core import cancellation, deadline
from ai_engineer_lab.core.token_allowance import TokenBudgetExceeded

__all__ = [
    "StepLimitExceeded",
    "TokenBudgetExceeded",
    "guard_step_count",
    "guard_token_budget",
    "safe_run_tool",
]


class StepLimitExceeded(Exception):
    """A node-local step counter crossed its configured ceiling."""


def guard_step_count(state: dict, max_steps: int, counter_key: str = "step_count") -> dict:
    """Call at the top of a node that might loop back to itself or a sibling.

    Returns a state update incrementing the counter — merge it into whatever
    else the node returns. Raises StepLimitExceeded past max_steps, naming
    the exact counter and its value, unlike the generic GraphRecursionError
    LangGraph raises from its own recursion_limit.
    """
    steps = state.get(counter_key, 0) + 1
    if steps > max_steps:
        raise StepLimitExceeded(
            f"'{counter_key}' reached {steps}, exceeding max_steps={max_steps}. "
            "This node has looped more times than the configured budget allows."
        )
    return {counter_key: steps}


def guard_token_budget(state: Mapping[str, Any], max_tokens: int, tokens_key: str = "total_tokens") -> None:
    """Call before a node's LLM call. Raises TokenBudgetExceeded if the run
    has ALREADY spent too much — meant to stop the NEXT call, since the one
    that crossed the line already spent its tokens either way.
    """
    spent = state.get(tokens_key, 0)
    if spent >= max_tokens:
        raise TokenBudgetExceeded(
            f"'{tokens_key}' is already {spent}, at or over max_tokens={max_tokens}. "
            "Refusing to make another LLM call in this run."
        )


def safe_run_tool(tool_fn: Callable[[str], str], tool_input: str, timeout_s: float = 5.0) -> str:
    """Run a tool function with a timeout and exception isolation.

    Returns the tool's normal string result on success. On ANY exception or a
    timeout, returns a descriptive error string instead of propagating — one
    misbehaving tool should degrade the answer, not crash the whole graph.

    The caller gets its answer when the timeout fires, not when the tool finishes. A timeout is not a cancellation, though: a
    Python thread cannot be stopped, so a tool that has timed out keeps running in the background until it ends by itself (a
    tool that calls out should carry a timeout of its own, as the web search does) and its late result is dropped. When the run
    has a deadline (core/deadline.py) the tool is given no more than the time left, and is not started when there is none.
    A run its person has stopped raises ``RunCancelled`` instead of starting it.
    """
    cancellation.checkpoint("tool")  # a run its person has stopped starts no tool (core/cancellation.py)
    try:
        timeout_s = deadline.clamp(timeout_s, what="tool")
    except deadline.DeadlineExceeded:
        return "tool error: not run, the time allowed for this run is used up"
    # The tool runs on a thread of its own, but as part of this run: it is given a copy of the run's context, so the models the
    # organization may use, the model the agent is on and what the run collects (a web search's sources) are the same inside it.
    context = contextvars.copy_context()
    # Not ``with ThreadPoolExecutor(...)``: leaving that block waits for the thread, which turns the timeout into "wait for the
    # tool to finish, then say it timed out".
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(context.run, tool_fn, tool_input)
        try:
            return future.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            return f"tool error: timed out after {timeout_s}s"
        except Exception as exc:
            return f"tool error: {type(exc).__name__}: {exc}"
    finally:
        pool.shutdown(wait=False)
