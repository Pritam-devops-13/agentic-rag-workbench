"""Risk-based approval for human-in-the-loop workflows.

Classify a proposed action so ``hitl_agent.py`` can auto-approve low-risk
actions while still pausing at ``interrupt()`` for anything riskier.

Deterministic, pattern-based — same posture as src/ai_engineer_lab/evaluation/guardrails.py: a cheap,
explainable, zero-latency first-pass signal, not a guarantee. A determined
attacker or unusual phrasing can evade a fixed pattern list; treat this as a
practical default, not airtight risk modeling.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

RiskLevel = Literal["low", "medium", "high"]
ApprovalMode = Literal["risk", "always", "never"]
ToolEffect = Literal["local", "external"]

# Checked first — any match here means "high", regardless of medium-risk matches.
HIGH_RISK_PATTERNS: dict[str, list[str]] = {
    "destructive": [r"\bdelete\b", r"\bdrop\b", r"\bwipe\b", r"\btruncate\b", r"\bpermanently\b"],
    "financial": [r"\bpay\b", r"\btransfer\b", r"\brefund\b", r"\bcharge\b", r"\bwire\b"],
    "external_communication": [r"\bsend\b.*\b(email|message|sms|response)\b", r"\bpublish\b", r"\bpost\b"],
    "production_systems": [r"\bproduction\b", r"\bprod\b", r"\bdatabase\b", r"\bdeploy\b"],
}

# Checked only if nothing high-risk matched.
MEDIUM_RISK_PATTERNS: dict[str, list[str]] = {
    "data_modification": [r"\bupdate\b", r"\bedit\b", r"\bmodify\b", r"\bchange\b"],
}

# Risk levels that never require a human — everything else still calls interrupt().
AUTO_APPROVE_LEVELS: frozenset[RiskLevel] = frozenset({"low"})


@dataclass(frozen=True)
class RiskAssessment:
    level: RiskLevel
    categories: list[str]
    matched_patterns: list[str]
    explanation: str


_COMPILED_HIGH_RISK: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    category: [(pattern, re.compile(pattern)) for pattern in patterns]
    for category, patterns in HIGH_RISK_PATTERNS.items()
}
_COMPILED_MEDIUM_RISK: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    category: [(pattern, re.compile(pattern)) for pattern in patterns]
    for category, patterns in MEDIUM_RISK_PATTERNS.items()
}


def _match(
    action: str, pattern_groups: dict[str, list[tuple[str, re.Pattern[str]]]]
) -> tuple[list[str], list[str]]:
    lowered = action.lower()
    categories: list[str] = []
    matched: list[str] = []
    for category, patterns in pattern_groups.items():
        for raw, compiled in patterns:
            if compiled.search(lowered):
                categories.append(category)
                matched.append(raw)
                break
    return categories, matched


def assess_risk(action: str) -> RiskAssessment:
    """Classify one proposed action as low/medium/high risk.

    High-risk patterns are checked first and win outright — an action that
    matches both a high- and a medium-risk pattern is high risk, not medium.
    """
    categories, matched = _match(action, _COMPILED_HIGH_RISK)
    if matched:
        return RiskAssessment(
            level="high",
            categories=categories,
            matched_patterns=matched,
            explanation=f"matched {len(matched)} high-risk pattern(s) in categories: {', '.join(categories)}",
        )

    categories, matched = _match(action, _COMPILED_MEDIUM_RISK)
    if matched:
        return RiskAssessment(
            level="medium",
            categories=categories,
            matched_patterns=matched,
            explanation=f"matched {len(matched)} medium-risk pattern(s) in categories: {', '.join(categories)}",
        )

    return RiskAssessment(level="low", categories=[], matched_patterns=[], explanation="no risk patterns matched")


def requires_approval(risk: RiskAssessment) -> bool:
    """True when the assessed risk level requires explicit human approval."""
    return risk.level not in AUTO_APPROVE_LEVELS


def assess_tool_risk(
    tool_name: str,
    tool_input: str,
    *,
    effect: ToolEffect = "local",
    approval_mode: ApprovalMode = "risk",
) -> RiskAssessment:
    """Classify a tool invocation for HITL approval, factoring in tool effect and agent policy.

    ``approval_mode`` semantics:
    - ``"never"``: skip human approval checks for this agent.
    - ``"always"``: pause before every tool call (at least medium risk).
    - ``"risk"`` (default): pause on external tools and medium/high-risk patterns.
    """
    if approval_mode == "never":
        return RiskAssessment(
            level="low",
            categories=[],
            matched_patterns=[],
            explanation="approval disabled by agent policy",
        )

    base = assess_risk(f"{tool_name} {tool_input}".strip())
    categories = list(base.categories)
    matched = list(base.matched_patterns)
    level: RiskLevel = base.level
    reasons: list[str] = []

    if base.level != "low":
        reasons.append(base.explanation)
    if effect == "external":
        categories.append("external_tool")
        matched.append(tool_name)
        if level == "low":
            level = "medium"
        reasons.append(f"external tool '{tool_name}' sends data outside this server or incurs external cost")
    if approval_mode == "always" and level == "low":
        categories.append("agent_policy")
        matched.append(approval_mode)
        level = "medium"
        reasons.append("agent policy requires human approval before tool execution")

    if not reasons:
        return base
    return RiskAssessment(
        level=level,
        categories=categories,
        matched_patterns=matched,
        explanation="; ".join(reasons),
    )
