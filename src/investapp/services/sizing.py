"""Deterministic "how much" (spec §13; plan Task 6 as amended by B2/B3/B8/B11/B17).

The AI never outputs amounts: it supplies a rating, this module turns it into money.

The portfolio is P = H + D: holdings value H (base currency) plus the money to deploy D (lump sum
+ monthly budget). A purchase converts cash into the asset, so P does not change (controller
ruling, replacing B3's H + a). For a capped tag t with current exposure e_t and the asset's
look-through share s_t > 0:

    e_t + a·s_t ≤ cap_t·P   ⇔   a ≤ (cap_t·P − e_t) / s_t

The position cap is the same with s = 1 and cap = target weight: a ≤ target_w·P − current_value.
The smallest bound wins, clamped to [0, D] and rounded down to a whole unit, so a suggestion
never pushes a cap over. Exposure removed by a clamp is not moved to other assets.
"""
from __future__ import annotations

import math
from collections import defaultdict

from investapp.models import (
    AllocationBreakdown,
    AssetCandidate,
    BlendedView,
    FundProfile,
    PortfolioSummary,
    SizingSuggestion,
    UserProfile,
)
from investapp.services.caps import (
    IGNORED_REGION_TAGS,
    IGNORED_SECTOR_TAGS,
    asset_cap_key,
    tag_cap,
)
from investapp.services.portfolio import _MINOR_UNIT_CURRENCIES

RISK_FACTOR = {"conservative": 0.6, "balanced": 0.8, "growth": 0.9, "aggressive": 1.0}
_RATING_WEIGHT = {"Buy": 1.0, "Overweight": 0.6}
_TRIM_FRACTION = {"Underweight": 0.5, "Sell": 1.0}
MISSING_DATA_NOTE = "missing price or exchange rate"

# Yahoo topHoldings sector keys → catalog sector tags, so ETF look-through and stock tags add up
# in the same buckets.
_YAHOO_SECTORS = {
    "realestate": "real-estate",
    "consumer_cyclical": "consumer",
    "consumer_defensive": "consumer",
    "basic_materials": "materials",
    "communication_services": "communication",
    "financial_services": "financials",
}


def _even_split(tags: list[str]) -> dict[str, float]:
    tags = [t.strip().lower() for t in tags if t and t.strip()] or ["unknown"]
    return {t: 1.0 / len(tags) for t in tags}  # as in allocation: 1/n per tag (dupes collapse)


def _sector_shares(symbol: str, sectors: list[str], funds: dict[str, FundProfile]) -> dict[str, float]:
    """Look-through sector shares: the fund's own sector weights when known, else catalog tags."""
    fund = funds.get(symbol.upper())
    weights = {k: v for k, v in (fund.sector_weights if fund else {}).items() if v and v > 0}
    total = sum(weights.values())
    if total <= 0:
        return _even_split(sectors)
    shares: dict[str, float] = defaultdict(float)
    for name, value in weights.items():
        key = name.strip().lower()
        # Normalised to sum 1: a fund's cash sleeve then counts as invested, the cautious side.
        shares[_YAHOO_SECTORS.get(key, key)] += value / total
    return dict(shares)


def _room(cap: float, total: float, exposure: float, share: float) -> float:
    return (cap * total - exposure) / share if share > 0 else math.inf


def suggest(
    view: BlendedView,
    asset: AssetCandidate,
    portfolio: PortfolioSummary,
    allocation: AllocationBreakdown,
    profile: UserProfile,
    caps: dict[str, float],
    *,
    fund_profiles: dict[str, FundProfile] | None = None,
) -> SizingSuggestion:
    """`fund_profiles` (symbol upper → FundProfile from fundamentals snapshots) refines ETF sector
    exposure for the asset and every held fund; without it, catalog tags split evenly."""
    funds = {k.upper(): v for k, v in (fund_profiles or {}).items()}
    base = portfolio.base_currency
    notes: list[str] = []
    cur = asset.price_currency
    cur = _MINOR_UNIT_CURRENCIES.get(cur, cur) if cur else None
    if cur and cur.upper() != base.upper():
        notes.append(f"currency risk: {cur.upper()}")

    def result(action, amount=None, weight=None, limiting=None, note=None):
        return SizingSuggestion(
            symbol=asset.symbol, action=action, amount=amount, currency=base,
            resulting_weight_pct=None if weight is None else round(weight * 100, 2),
            horizon_days=view.horizon_days, limiting_cap=limiting,
            notes=notes + ([note] if note else []),
        )

    if view.rating is None:
        return result("none", note="no rating")

    # Any unpriced or unconverted value makes every weight wrong: no suggestion beats a wrong one.
    symbol = asset.symbol.upper()
    unconverted = {s.upper() for s in portfolio.unconverted_symbols + allocation.unconverted_symbols}
    held = [h for h in portfolio.holdings if h.symbol.upper() == symbol]
    if (
        unconverted
        or any(h.current_price is None or h.current_value is None for h in portfolio.holdings)
        or (not held and asset.latest_price is None)
    ):
        return result("none", note=MISSING_DATA_NOTE)

    held_value = sum(h.current_value for h in held)
    deployable = profile.lump_sum_amount + profile.monthly_budget
    # Buying or trimming only moves money between cash and the asset, so the total stays put.
    total = sum(h.current_value for h in portfolio.holdings) + deployable

    def weight_after(delta: float) -> float | None:
        return (held_value + delta) / total if total > 0 else None

    if view.rating == "Hold":
        return result("hold", weight=weight_after(0.0))

    if view.rating in _TRIM_FRACTION:
        if held_value <= 0:
            return result("none", note="not held: nothing to trim")
        amount = round(held_value * _TRIM_FRACTION[view.rating], 2)
        return result("trim", amount=amount, weight=weight_after(-amount) or 0.0)

    if deployable <= 0:
        return result("hold", weight=weight_after(0.0), note="no lump sum or monthly budget to deploy")

    bounds: list[tuple[float, str]] = []
    position_key = asset_cap_key(asset)
    if position_key is not None:  # None: broad ETF / money market, no position cap
        risk = RISK_FACTOR[profile.risk_tolerance.value]
        target_w = caps[position_key] * _RATING_WEIGHT[view.rating] * risk
        bounds.append((_room(target_w, total, held_value, 1.0), position_key))

    sector_exposure: dict[str, float] = defaultdict(float)
    region_exposure: dict[str, float] = defaultdict(float)
    for h in portfolio.holdings:
        for tag, share in _sector_shares(h.symbol, h.sectors, funds).items():
            sector_exposure[tag] += h.current_value * share
        for tag, share in _even_split(h.regions).items():
            region_exposure[tag] += h.current_value * share

    for tag, share in _sector_shares(asset.symbol, asset.sectors, funds).items():
        if tag not in IGNORED_SECTOR_TAGS:
            cap, name = tag_cap(caps, "sector", tag)
            bounds.append((_room(cap, total, sector_exposure[tag], share), name))
    for tag, share in _even_split(asset.regions).items():
        if tag not in IGNORED_REGION_TAGS:
            cap, name = tag_cap(caps, "region", tag)
            bounds.append((_room(cap, total, region_exposure[tag], share), name))

    # On a tie the first bound wins, so the position cap is named before sector/region.
    room, limiting = min(bounds, key=lambda b: b[0], default=(math.inf, None))
    if room >= deployable:
        room, limiting = deployable, None
    amount = float(math.floor(max(room, 0.0)))
    if amount <= 0:
        reason = f"no room under the {limiting} cap" if limiting else "less than one unit to deploy"
        return result("hold", weight=weight_after(0.0), limiting=limiting, note=reason)
    if limiting is None:
        notes.append("limited by the money to deploy")
    else:
        notes.append(f"limited by the {limiting} cap")
    return result("buy", amount=amount, weight=weight_after(amount), limiting=limiting)
