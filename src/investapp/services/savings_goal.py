"""One savings goal, and whether the current plan is likely to reach it.

Everything is in today's money: the goal, the yearly growth (after inflation) and the monthly
saving, which is assumed to rise with prices. No AI and no market forecast.
"""
from __future__ import annotations

import math
from datetime import UTC, date, datetime

from investapp.models import GoalProgress, SavingsGoal, UserProfile
from investapp.services.portfolio import PortfolioService
from investapp.services.profile import ProfileService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

# Yearly growth after inflation and its yearly swing, per part of the plan. Set below the long-run
# US record (6.6% shares, 1.6% bonds, 0.5% bills since 1900: UBS Investment Returns Yearbook 2026),
# because the US did better than most countries.
_GROWTH = {"global_equities": 0.045, "bonds": 0.01, "cash_or_short_duration": 0.0}
_SWING = {"global_equities": 0.17, "bonds": 0.07, "cash_or_short_duration": 0.01}
SHORT_YEARS = 5  # money needed sooner should not depend on shares


def months_until(target: date, today: date) -> int:
    return max((target.year - today.year) * 12 + target.month - today.month, 0)


def future_value(value: float, monthly: float, months: int, yearly: float) -> float:
    growth = (1 + yearly) ** (1 / 12)
    saved = months if abs(growth - 1) < 1e-12 else (growth**months - 1) / (growth - 1)
    return value * growth**months + monthly * saved


def monthly_needed(goal: float, value: float, months: int, yearly: float) -> float:
    gap = goal - future_value(value, 0.0, months, yearly)
    return max(gap / future_value(0.0, 1.0, months, yearly), 0.0) if months else max(gap, 0.0)


def progress(
    repo: AppRepository, goal: SavingsGoal, profile: UserProfile, profile_id: str = DEFAULT_PROFILE_ID
) -> GoalProgress:
    today = datetime.now(UTC).date()
    summary = PortfolioService().get_portfolio_summary(profile_id, repo)
    value, monthly = summary.total_current_value, profile.monthly_budget
    months = months_until(goal.target_date, today)
    plan = {s.sleeve: s.target_weight / 100
            for s in ProfileService().summarize_fit(profile).core_allocations}
    growth = sum(w * _GROWTH[k] for k, w in plan.items())
    # Parts are taken to fall together, the cautious side. Over the years good and bad ones offset
    # each other, so the swing of the yearly average shrinks with the square root of time.
    swing = sum(w * _SWING[k] for k, w in plan.items()) / math.sqrt(max(months / 12, 1.0))
    weak = growth - swing

    expected = future_value(value, monthly, months, growth)
    cautious = future_value(value, monthly, months, weak)
    if value >= goal.amount:
        status = "reached"
    elif not months:
        status = "missed"
    elif cautious >= goal.amount:
        status = "ahead"
    else:
        status = "on_track" if expected >= goal.amount else "behind"
    return GoalProgress(
        goal=goal, base_currency=summary.base_currency, value=round(value, 2), monthly=monthly,
        months=months, status=status, expected=round(expected, 2), cautious=round(cautious, 2),
        growth_pct=round(growth * 100, 1),
        monthly_needed=round(monthly_needed(goal.amount, value, months, growth), 2),
        soon=0 < months < SHORT_YEARS * 12,
        unpriced=len(summary.holdings) - summary.price_data_coverage,
        unconverted=summary.unconverted_symbols)
