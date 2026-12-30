"""The month-end projection: month to date, plus the recent daily rate over the days still to come."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from ai_engineer_lab.core.projection import WINDOW_DAYS, history_start, project_month

pytestmark = pytest.mark.unit

TODAY = date(2026, 11, 10)  # November has 30 days: 20 still to come


def days(start: date, values: list[float]) -> dict[date, float]:
    return {start + timedelta(days=n): v for n, v in enumerate(values)}


def test_a_steady_rate_projects_a_narrow_range_around_month_to_date_plus_rate_times_remaining_days() -> (
    None
):
    history = days(date(2026, 11, 1), [100.0] * 9)  # nine full days, then today so far
    history[TODAY] = 40.0

    p = project_month(history, TODAY)

    assert p.month_to_date == 940.0  # today counts as it stands
    assert (p.daily_rate, p.basis_days, p.remaining_days) == (100.0, WINDOW_DAYS, 20)
    assert p.expected == 940.0 + 20 * 100.0
    assert p.low == p.expected == p.high  # no spread: all days equal


def test_a_spiky_rate_gives_a_range_not_a_point() -> None:
    history = days(TODAY - timedelta(days=7), [0, 0, 300, 0, 0, 0, 100])

    p = project_month(history, TODAY)

    assert p.low < p.expected < p.high
    assert p.low >= p.month_to_date  # never below what is already spent


def test_today_is_never_extrapolated() -> None:
    quiet = days(TODAY - timedelta(days=7), [100.0] * 7)
    busy_today = {**quiet, TODAY: 10_000.0}

    # a huge half-finished day moves month to date, not the rate
    assert (
        project_month(busy_today, TODAY).daily_rate
        == project_month(quiet, TODAY).daily_rate
        == 100.0
    )


def test_a_new_organization_is_not_averaged_with_the_days_before_it_started() -> None:
    history = {
        TODAY - timedelta(days=2): 200.0,
        TODAY - timedelta(days=1): 200.0,
    }  # first used two days ago

    p = project_month(history, TODAY)

    assert (p.basis_days, p.daily_rate) == (2, 200.0)  # not (200 + 200 + 5 zeros) / 7


def test_no_full_day_of_history_projects_month_to_date_and_says_so() -> None:
    p = project_month({TODAY: 55.0}, TODAY)

    assert (p.basis_days, p.daily_rate) == (0, 0.0)
    assert p.month_to_date == p.low == p.expected == p.high == 55.0


def test_nothing_at_all_is_zero() -> None:
    p = project_month({}, TODAY)

    assert (p.month_to_date, p.expected, p.basis_days) == (0.0, 0.0, 0)


def test_only_the_window_counts_for_the_rate_not_the_whole_month() -> None:
    old = days(date(2026, 11, 1), [1000.0] * 2)  # a burst early in the month
    recent = days(TODAY - timedelta(days=7), [10.0] * 7)

    p = project_month({**old, **recent}, TODAY)

    assert p.daily_rate == 10.0
    assert p.month_to_date == 2000.0 + 70.0  # but the burst is in what is already spent


def test_days_of_other_months_and_the_future_are_not_in_month_to_date() -> None:
    history = {
        date(2026, 10, 31): 500.0,  # last month: in the rate window, not in month to date
        TODAY - timedelta(days=1): 100.0,
        TODAY + timedelta(days=1): 9999.0,  # a clock that is ahead of ours
    }

    p = project_month(history, TODAY)

    assert p.month_to_date == 100.0


def test_the_last_day_of_the_month_has_nothing_still_to_come() -> None:
    last = date(2026, 11, 30)
    history = days(last - timedelta(days=7), [100.0] * 7)
    history[last] = 50.0

    p = project_month(history, last)

    assert p.remaining_days == 0
    assert p.low == p.expected == p.high == p.month_to_date


def test_history_start_is_the_first_of_the_month_or_the_window_start_whichever_is_earlier() -> None:
    assert history_start(date(2026, 11, 10)) == date(2026, 11, 1)
    assert history_start(date(2026, 11, 3)) == date(
        2026, 10, 27
    )  # early in the month the window reaches back
