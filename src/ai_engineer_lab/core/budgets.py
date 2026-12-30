"""Where an organization (or workspace) stands against a monthly budget. Pure, so every screen says the same thing."""

from __future__ import annotations

WARNING_AT = 0.8

NONE = "none"  # no budget is set
OK = "ok"
WARNING = "warning"  # 80% or more used
OVER = "over"  # 100% or more used


def budget_state(used: float, budget: float | None) -> str:
    """``none`` without a budget, else ok / warning (from 80%) / over (from 100%). A budget of zero is over at once."""
    if budget is None:
        return NONE
    if used >= budget:
        return OVER
    return WARNING if used >= budget * WARNING_AT else OK


def budget_percent(used: float, budget: float | None) -> float | None:
    """The share of the budget used, as a percent (not capped, so 130 means 30% over); None without a usable budget."""
    if budget is None or budget <= 0:
        return None
    return round(used / budget * 100, 1)
