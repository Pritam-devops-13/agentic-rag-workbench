"""Where this month's spend will end, from what has been spent so far and how fast it is being spent now.

Month to date, plus the daily average of the last few *full* days times the days still to come, as a range: the average
plus and minus its day-to-day spread, so a quiet week and a spiky one are not shown with the same confidence. It is a
simple trend, not a forecast: a launch, a holiday or one runaway agent will move the real figure, and the range says so.

Rules, each pinned by a test:

* Days are UTC and the month is the UTC month, as in the usage ledger.
* **Today is counted as it stands and never extrapolated**: a half-finished day is not a rate. The days still to come are
  the ones after today.
* The rate comes from the full days before today, at most ``WINDOW_DAYS`` of them, and only from the first day this
  organization has any use: a new organization is not averaged with the zeros of days before it started. With no full day
  of history there is no rate, and the projection is just month to date, flagged by ``basis_days == 0``.
* The low end never goes below month to date, and never below zero per day.
"""

from __future__ import annotations

import calendar
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

WINDOW_DAYS = 7


@dataclass(frozen=True)
class Projection:
    month_to_date: float
    low: float
    expected: float
    high: float
    # The average per full day the projection is built on, and how many days that average covers (0: no history yet).
    daily_rate: float
    basis_days: int
    # The days after today that are still to come this month.
    remaining_days: int


def month_start(today: date) -> date:
    return today.replace(day=1)


def history_start(today: date) -> date:
    """The earliest day a projection needs: the first of the month, or the start of the rate window if that is earlier."""
    return min(month_start(today), today - timedelta(days=WINDOW_DAYS))


def project_month(
    by_day: Mapping[date, float], today: date, *, window: int = WINDOW_DAYS
) -> Projection:
    """Project the month ending on the last day of ``today``'s month. ``by_day`` holds the figure for each day with use
    (a day missing is zero); days after ``today`` are ignored."""
    in_month = sum(
        value
        for day, value in by_day.items()
        if (day.year, day.month) == (today.year, today.month) and day <= today
    )
    remaining = calendar.monthrange(today.year, today.month)[1] - today.day

    used = [day for day, value in by_day.items() if day < today and value > 0]
    first_use = min(used) if used else None
    start = max(first_use, today - timedelta(days=window)) if first_use else today
    days = [
        start + timedelta(days=n) for n in range((today - start).days)
    ]  # full days before today
    values = [float(by_day.get(day, 0.0)) for day in days]

    if not values:
        return Projection(in_month, in_month, in_month, in_month, 0.0, 0, remaining)

    mean = sum(values) / len(values)
    spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    return Projection(
        month_to_date=in_month,
        low=in_month + remaining * max(0.0, mean - spread),
        expected=in_month + remaining * mean,
        high=in_month + remaining * (mean + spread),
        daily_rate=mean,
        basis_days=len(values),
        remaining_days=remaining,
    )
