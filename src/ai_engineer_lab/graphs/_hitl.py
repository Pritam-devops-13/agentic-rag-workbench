"""Shared human-in-the-loop tool-approval payload, assessment, and response helpers."""

from __future__ import annotations

from typing import Any

from ai_engineer_lab.graphs.hitl_agent import ApprovalDecision, validate_decision
from ai_engineer_lab.graphs.risk import (
    ApprovalMode,
    RiskAssessment,
    assess_tool_risk,
    requires_approval,
)
from ai_engineer_lab.graphs.tools import TOOLS


def build_tool_approval_payload(
    *,
    workflow_kind: str,
    agent_name: str,
    tool_name: str,
    tool_input: str,
    question: str,
    proposed_action: str | None,
    risk_level: str,
    risk_explanation: str,
) -> tuple[dict[str, Any], bool]:
    """Return ``(interrupt_payload, allow_empty_edit)`` for a tool approval pause."""
    tool_meta = TOOLS.get(tool_name)
    allow_empty_edit = tool_meta is not None and tool_meta.example_input == ""
    resolved_action = proposed_action or (f"{tool_name}: {tool_input}" if tool_input else tool_name)
    payload: dict[str, Any] = {
        "kind": "tool_approval",
        "workflow_kind": workflow_kind,
        "agent": agent_name,
        "tool": tool_name,
        "tool_input": tool_input,
        "question": question,
        "proposed_action": resolved_action,
        "risk_level": risk_level,
        "risk_explanation": risk_explanation,
        "allowed_decisions": ["approve", "reject", "edit"],
        "allow_empty_edit": allow_empty_edit,
    }
    return payload, allow_empty_edit


def assess_tool_for_approval(
    tool_name: str,
    tool_input: str,
    *,
    approval_mode: ApprovalMode = "risk",
) -> tuple[RiskAssessment, bool, dict[str, Any]]:
    """Assess risk for ``tool_name`` and return ``(risk, needs_approval, base_state_update)``."""
    tool_meta = TOOLS.get(tool_name)
    risk = assess_tool_risk(
        tool_name,
        tool_input,
        effect=tool_meta.effect if tool_meta else "local",
        approval_mode=approval_mode,
    )
    proposed_action = f"{tool_name}: {tool_input}" if tool_input else tool_name
    needs_approval = requires_approval(risk)
    update: dict[str, Any] = {
        "proposed_action": proposed_action,
        "risk_level": risk.level,
        "risk_explanation": risk.explanation,
        "status": "awaiting_approval" if needs_approval else "approved",
    }
    if not needs_approval:
        update["approval"] = {"decision": "auto_approved", "reason": risk.explanation}
    return risk, needs_approval, update


def apply_tool_approval_response(
    response: Any,
    *,
    tool_name: str,
    allow_empty_edit: bool,
    approval_mode: ApprovalMode = "risk",
) -> tuple[ApprovalDecision, dict[str, Any], str | None]:
    """Validate a human resume payload and return ``(decision, state_update, edited_input)``."""
    approval = validate_decision(response, allow_empty_edit=allow_empty_edit)
    if approval["decision"] == "reject":
        return approval, {"approval": dict(approval), "status": "rejected"}, None
    if approval["decision"] == "edit":
        edited_input = str(approval.get("edited_action", "")).strip()
        tool_meta = TOOLS.get(tool_name)
        edited_risk = assess_tool_risk(
            tool_name,
            edited_input,
            effect=tool_meta.effect if tool_meta else "local",
            approval_mode=approval_mode,
        )
        update: dict[str, Any] = {
            "approval": {**dict(approval), "edited_action": edited_input},
            "proposed_action": f"{tool_name}: {edited_input}" if edited_input else tool_name,
            "risk_level": edited_risk.level,
            "risk_explanation": edited_risk.explanation,
            "status": "approved",
        }
        return approval, update, edited_input
    return approval, {"approval": dict(approval), "status": "approved"}, None
