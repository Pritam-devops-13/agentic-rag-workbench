"""Deterministic evaluation of agent tool-call correctness and retry hygiene.

Checks three practical properties without calling a live LLM:
1. **Tool selection:** expected tools were invoked and no forbidden tools were called.
2. **Argument validity:** required argument keys/values match and types conform to the schema
   (rejecting Python's ``bool``-as-``int`` trap).
3. **No redundant retries:** identical consecutive tool calls do not loop past ``max_retries_per_tool``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ai_engineer_lab.core._types import is_real_int, is_real_number

_TYPE_CHECKERS = {
    "str": lambda v: isinstance(v, str),
    "int": is_real_int,
    "float": is_real_number,
    "bool": lambda v: isinstance(v, bool),
    "list": lambda v: isinstance(v, list),
    "dict": lambda v: isinstance(v, dict),
}


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"


@dataclass(frozen=True)
class ToolExpectation:
    expected_tools: tuple[str, ...] = ()
    forbidden_tools: tuple[str, ...] = ()
    required_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    arg_schemas: dict[str, dict[str, str]] = field(default_factory=dict)
    max_retries_per_tool: int = 1
    require_order: bool = False


@dataclass(frozen=True)
class ToolCorrectnessResult:
    tool_selection_match: bool
    arg_validity_rate: float
    order_match: bool
    redundant_retry_count: int
    no_redundant_retries: bool
    score: float
    issues: tuple[str, ...]


def _canonical_call(call: ToolCall) -> str:
    try:
        args_key = json.dumps(call.args, sort_keys=True, ensure_ascii=False, default=str)
    except TypeError:
        args_key = repr(call.args)
    return f"{call.name}:{args_key}"


def _is_subsequence(expected: Sequence[str], actual: Sequence[str]) -> bool:
    it = iter(actual)
    return all(item in it for item in expected)


def _check_tool_selection(
    actual_names: list[str], expectation: ToolExpectation, issues: list[str]
) -> tuple[bool, bool, bool]:
    expected_set = set(expectation.expected_tools)
    forbidden_set = set(expectation.forbidden_tools)
    actual_set = set(actual_names)

    missing = sorted(expected_set - actual_set)
    forbidden_used = sorted(forbidden_set & actual_set)
    if missing:
        issues.append(f"Missing expected tool(s): {', '.join(missing)}")
    if forbidden_used:
        issues.append(f"Called forbidden tool(s): {', '.join(forbidden_used)}")
    # If no tools are expected, calling unexpected tools is also a selection mismatch.
    unexpected_when_none = bool(actual_names) and not expected_set
    if unexpected_when_none:
        issues.append(f"Expected no tool calls, but called: {', '.join(actual_names)}")
    tool_selection_match = not missing and not forbidden_used and not unexpected_when_none

    order_match = True
    if expectation.require_order and expectation.expected_tools:
        order_match = _is_subsequence(expectation.expected_tools, actual_names)
        if not order_match:
            issues.append(
                f"Tools called out of expected order: expected subsequence {list(expectation.expected_tools)}, got {actual_names}"
            )
    return tool_selection_match, order_match, bool(forbidden_used)


def _check_required_args(call: ToolCall, req: dict[str, Any], issues: list[str]) -> bool:
    ok = True
    for key, expected_val in req.items():
        if key not in call.args:
            ok = False
            issues.append(f"Tool '{call.name}' missing required argument '{key}'")
        elif expected_val is not None and call.args[key] != expected_val:
            ok = False
            issues.append(
                f"Tool '{call.name}' argument '{key}' mismatch: expected {expected_val!r}, got {call.args[key]!r}"
            )
    return ok


def _check_arg_schema(call: ToolCall, schema: dict[str, str], issues: list[str]) -> bool:
    ok = True
    for key, type_name in schema.items():
        if key not in call.args:
            continue
        checker = _TYPE_CHECKERS.get(type_name)
        if checker is None or not checker(call.args[key]):
            ok = False
            issues.append(
                f"Tool '{call.name}' argument '{key}' expected type {type_name}, got {type(call.args[key]).__name__}"
            )
    return ok


def _evaluate_arg_validity(
    calls: Sequence[ToolCall], expectation: ToolExpectation, issues: list[str]
) -> float:
    checked = 0
    valid = 0
    for call in calls:
        req = expectation.required_args.get(call.name)
        schema = expectation.arg_schemas.get(call.name)
        if req is None and schema is None:
            continue
        checked += 1
        req_ok = _check_required_args(call, req, issues) if req is not None else True
        schema_ok = _check_arg_schema(call, schema, issues) if schema is not None else True
        if req_ok and schema_ok:
            valid += 1
    return 1.0 if checked == 0 else round(valid / checked, 4)


def _count_redundant_retries(
    calls: Sequence[ToolCall], max_retries_per_tool: int, issues: list[str]
) -> int:
    allowed_repeats = max(0, max_retries_per_tool)
    redundant_retry_count = 0
    prev_sig: str | None = None
    streak = 0
    for call in calls:
        sig = _canonical_call(call)
        if sig == prev_sig:
            streak += 1
            if streak > allowed_repeats:
                redundant_retry_count += 1
        else:
            prev_sig = sig
            streak = 0
    if redundant_retry_count:
        issues.append(f"Detected {redundant_retry_count} redundant identical tool retry call(s)")
    return redundant_retry_count


def evaluate_tool_calls(
    calls: Sequence[ToolCall],
    expectation: ToolExpectation,
) -> ToolCorrectnessResult:
    """Evaluate an agent's tool-call trace against ``expectation``."""
    issues: list[str] = []
    actual_names = [call.name for call in calls]
    tool_selection_match, order_match, has_forbidden = _check_tool_selection(
        actual_names, expectation, issues
    )
    arg_validity_rate = _evaluate_arg_validity(calls, expectation, issues)
    redundant_retry_count = _count_redundant_retries(
        calls, expectation.max_retries_per_tool, issues
    )
    no_redundant_retries = redundant_retry_count == 0
    score = (
        0.0
        if has_forbidden
        else round(
            0.4 * float(tool_selection_match)
            + 0.3 * arg_validity_rate
            + 0.2 * float(no_redundant_retries)
            + 0.1 * float(order_match),
            4,
        )
    )
    return ToolCorrectnessResult(
        tool_selection_match=tool_selection_match,
        arg_validity_rate=arg_validity_rate,
        order_match=order_match,
        redundant_retry_count=redundant_retry_count,
        no_redundant_retries=no_redundant_retries,
        score=score,
        issues=tuple(issues),
    )
