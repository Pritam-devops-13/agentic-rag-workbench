"""Tools the canonical agent can call: calculator, date, lookup, web search.

Each tool is a plain ``str -> str`` function so it stays trivially testable and
free of any LLM/framework dependency. The ``TOOLS`` registry is what the graph
uses to (a) build the router prompt and (b) dispatch the chosen tool.
"""
from __future__ import annotations

import ast
import operator
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ai_engineer_lab.core._types import is_real_number

# ── calculator ──────────────────────────────────────────────────────────────

_MAX_AST_DEPTH = 32
_MAX_POW_EXPONENT = 1000
_MAX_POW_BASE = 1_000_000

# Whitelisted operators — anything outside this map is rejected, so we never
# fall back to Python's ``eval`` and its arbitrary-code-execution risk.
_BIN_OPS: dict[type, Callable] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type, Callable] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_node(node: ast.AST, *, _depth: int = 0) -> float:
    """Recursively evaluate a parsed arithmetic expression, safely."""
    if _depth > _MAX_AST_DEPTH:
        raise ValueError("Expression is too deeply nested")
    if isinstance(node, ast.Constant):  # numbers (never booleans)
        if is_real_number(node.value):
            return node.value
        raise ValueError(f"Unsupported constant: {node.value!r}")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_node(node.left, _depth=_depth + 1)
        right = _eval_node(node.right, _depth=_depth + 1)
        if isinstance(node.op, ast.Pow) and (
            abs(right) > _MAX_POW_EXPONENT or (abs(right) > 1 and abs(left) > _MAX_POW_BASE)
        ):
            raise ValueError("Exponentiation exceeds safe bounds")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand, _depth=_depth + 1))
    raise ValueError(f"Unsupported expression element: {ast.dump(node)}")


def calculator(expression: str) -> str:
    """Evaluate a basic arithmetic expression.

    Supports + - * / // % ** and parentheses. Rejects anything else.
    Example input: "365 / 7"  ->  "52.142857142857146"
    """
    try:
        tree = ast.parse(expression, mode="eval")
        result = _eval_node(tree.body)
        return str(result)
    except (ValueError, SyntaxError, ZeroDivisionError, TypeError, OverflowError, RecursionError) as exc:
        return f"calculator error: {exc}"


# ── date ────────────────────────────────────────────────────────────────────

def current_date(_: str = "") -> str:
    """Return today's date as YYYY-MM-DD. Ignores its argument."""
    return date.today().isoformat()


# ── lookup ──────────────────────────────────────────────────────────────────

# A tiny static knowledge base. In a real agent this would be a DB or API call;
# here it demonstrates a tool that answers from fixed reference data.
_KNOWLEDGE_BASE: dict[str, str] = {
    "mlflow": "MLflow is an open-source platform for managing the ML lifecycle: tracking, models, and registry.",
    "langgraph": "LangGraph is a library for building stateful, multi-step agents as graphs of nodes and edges.",
    "python": "Python is a high-level, dynamically typed programming language created by Guido van Rossum.",
    "ollama": "Ollama runs open-weight LLMs locally and exposes an OpenAI-compatible API.",
}


def lookup(key: str) -> str:
    """Look up a term in the static knowledge base (case-insensitive)."""
    normalized = key.strip().lower()
    if normalized in _KNOWLEDGE_BASE:
        return _KNOWLEDGE_BASE[normalized]
    # partial match — lets "what is mlflow" style inputs still resolve
    for term, definition in _KNOWLEDGE_BASE.items():
        if term in normalized:
            return definition
    known = ", ".join(sorted(_KNOWLEDGE_BASE))
    return f"lookup miss: '{key}' not found. Known terms: {known}"


# ── registry ─────────────────────────────────────────────────────────────────

# How long a tool may run before the agent goes on without it (graphs/guards.py: safe_run_tool).
DEFAULT_TOOL_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class Tool:
    name: str
    func: Callable[[str], str]
    description: str
    example_input: str
    timeout_s: float = DEFAULT_TOOL_TIMEOUT_S
    # None: always offered. A function: offered only while it says so (a tool that needs something set up).
    available: Callable[[], bool] | None = None
    # What the tool does beyond computing an answer. "local": a pure function, nothing leaves the server and nothing is
    # billed. "external": it sends text to a third party or spends money. A tool with an external effect must name the
    # permission a caller needs to use it (``requires``, the value of an ``authz.Action``); the run policy checks it
    # every time the tool is offered and again when it is called (agents/policy.py). A local tool needs none.
    effect: Literal["local", "external"] = "local"
    requires: str | None = None

    def is_available(self) -> bool:
        return self.available is None or self.available()


# ── web_search ───────────────────────────────────────────────────────────────

def web_search(query: str) -> str:
    """Search the web through a model that may (``"web_search": true`` on its endpoint): its answer, then its sources.

    Imported here, not at the top: the search code needs the gateway client, and the other tools need nothing."""
    from ai_engineer_lab.clients.web_search import agent_search

    return agent_search(query)


def _web_search_set_up() -> bool:
    from ai_engineer_lab.clients.web_search import search_is_set_up

    return search_is_set_up()


TOOLS: dict[str, Tool] = {
    "calculator": Tool(
        name="calculator",
        func=calculator,
        description="Evaluate an arithmetic expression. Use for any math.",
        example_input="365 / 7",
    ),
    "date": Tool(
        name="date",
        func=current_date,
        description="Get today's date. Use when the question is about the current date.",
        example_input="",
    ),
    "lookup": Tool(
        name="lookup",
        func=lookup,
        description="Define or explain a known term (mlflow, langgraph, python, ollama).",
        example_input="mlflow",
    ),
    "web_search": Tool(
        name="web_search",
        func=web_search,
        description=(
            "Search the web. Use for anything recent or changing (news, prices, versions, who holds a role now) or "
            "that is not in your knowledge. The input is a complete question; the result is an answer and its sources."
        ),
        example_input="What is the latest stable version of Python?",
        # A search takes seconds, not the fraction of a second the other tools take.
        timeout_s=60.0,
        available=_web_search_set_up,
        # The question leaves for the model provider (after PII redaction) and every search is billed on top of the tokens.
        effect="external",
        requires="tool:web_search",
    ),
}


def run_tool(name: str, tool_input: str) -> str:
    """Dispatch to a registered tool by name."""
    if name not in TOOLS:
        return f"unknown tool: {name}"
    return TOOLS[name].func(tool_input)


def tool_timeout(name: str) -> float:
    """How long the named tool may run (the default for a name that is not registered)."""
    tool = TOOLS.get(name)
    return tool.timeout_s if tool else DEFAULT_TOOL_TIMEOUT_S


def tool_catalog(names: Collection[str] | None = None) -> str:
    """Render the tool list for injection into a prompt; only ``names`` when given (an agent's own tools).

    A tool that needs something set up (web search) is left out while it is not, so an agent is never offered what it cannot use."""
    lines = []
    for tool in TOOLS.values():
        if names is not None and tool.name not in names:
            continue
        if not tool.is_available():
            continue
        example = tool.example_input or "(no input)"
        lines.append(f'- {tool.name}: {tool.description} (example input: "{example}")')
    return "\n".join(lines)
