"""Router/tool-selection correctness.

A plain equality check, not an LLM judge: for the small, well-defined tool
set in graphs/tools.py (calculator, date, lookup, or the literal "none" when
no tool fits), whether the right one was chosen is unambiguous given a
labeled question — it doesn't need an LLM rubric's subjective judgment.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ClassificationScore:
    """Whether a router's tool selection matched the expected one."""

    correct: bool
    selected_tool: str
    expected_tool: str
    explanation: str


def classification_accuracy(selected_tool: str, expected_tool: str) -> ClassificationScore:
    """Compare a router's actual tool choice (AgentState["selected_tool"]) to
    the expected one for a labeled question."""
    correct = selected_tool == expected_tool
    explanation = (
        f"selected {selected_tool!r} as expected"
        if correct
        else f"selected {selected_tool!r}, expected {expected_tool!r}"
    )
    return ClassificationScore(
        correct=correct,
        selected_tool=selected_tool,
        expected_tool=expected_tool,
        explanation=explanation,
    )
