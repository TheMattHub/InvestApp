"""Where this month's money goes so the portfolio moves towards the plan, without selling.

Each part of the plan (shares, bonds, cash) gets money in proportion to how far it is below its
target. No AI: the plan comes from the profile, the ideas from what is held and the last ranking.
"""
from __future__ import annotations

import re

from investapp.catalog import load_universe
from investapp.models import AssetCandidate, MoneySplit, SplitIdea, SplitPart, UserProfile
from investapp.services.caps import asset_cap_key
from investapp.services.fx import FxService, normalize_currency, normalize_money
from investapp.services.platforms import candidate_not_sold
from investapp.services.portfolio import PortfolioService, asset_for_holding
from investapp.services.profile import ProfileService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

SHARES, BONDS, CASH = "global_equities", "bonds", "cash_or_short_duration"
_CASH_TAGS = {"money-market", "money market", "money_market", "cash", "cash-equivalent"}
_CASH_NAME = re.compile(r"money market|ultra-?short|overnight", re.I)
# Bullion and crypto funds are tagged "diversified" in the lists; miners carry a real sector.
_NOT_IN_PLAN = re.compile(r"\b(gold|silver|platinum|palladium|bitcoin|ethereum|crypto\w*|commodit\w+)\b", re.I)


def part_of_plan(asset: AssetCandidate) -> str | None:
    """Which part of the plan an asset belongs to; None for gold, crypto and the like."""
    tags = {t.strip().lower() for group in (
        [asset.asset_type], asset.asset_categories, asset.sectors, asset.themes) for t in group}
    if tags & _CASH_TAGS or _CASH_NAME.search(asset.name):
        return CASH
    if "bond" in tags:
        return BONDS
    if "stock" not in tags and asset_cap_key(asset) is None and _NOT_IN_PLAN.search(asset.name):
        return None
    return SHARES if tags & {"stock", "etf", "fund", "index"} else None


def split_amount(amount: float, values: dict[str, float], targets: dict[str, float]) -> dict[str, float]:
    """Divide ``amount`` by each part's distance below target; targets add up to 1."""
    total = sum(values[k] for k in targets) + amount
    short = {k: max(share * total - values[k], 0.0) for k, share in targets.items()}
    needed = sum(short.values())
    return {k: amount * s / needed if needed else 0.0 for k, s in short.items()}


def _spread_widely(asset: AssetCandidate) -> bool:
    return asset_cap_key(asset) is None or part_of_plan(asset) != SHARES


def _best(part: str, held: list[AssetCandidate], ranked: list[AssetCandidate],
          profile: UserProfile, base: str) -> tuple[AssetCandidate, bool] | None:
    """(asset, is it held): more of the largest broad fund held, else a broad fund to look at.
    World funds first for shares; for bonds and cash the user's own currency, where exchange rates
    would outweigh the interest. Then the ranking decides, then the cost."""
    def fits(asset: AssetCandidate) -> bool:
        return (part_of_plan(asset) == part and _spread_widely(asset)
                and not candidate_not_sold(profile, asset))

    for asset in held:
        if fits(asset):
            return asset, True

    # The ranking often holds shares only, so the active list fills the gaps.
    rank = {a.symbol: i for i, a in enumerate(ranked)}
    options = {a.symbol: a for a in [*load_universe(), *ranked] if fits(a) and (
        a.symbol in rank or not profile.max_ter_pct or (a.ter_pct or 0) <= profile.max_ter_pct)}

    def order(a: AssetCandidate):
        suited = ("global" in {r.lower() for r in a.regions} if part == SHARES
                  else normalize_currency(a.price_currency) == base)
        # "core" keeps small-company and factor funds from standing for the whole market.
        return (not suited, "core" not in a.themes, "diversification" not in a.themes, rank.get(a.symbol, len(rank)),
                a.ter_pct if a.ter_pct is not None else 9.0, a.symbol)

    return (min(options.values(), key=order), False) if options else None


def split_money(
    repo: AppRepository, profile: UserProfile, amount: float | None = None,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> MoneySplit:
    amount = profile.monthly_budget if amount is None else amount
    summary = PortfolioService().get_portfolio_summary(profile_id, repo)
    base = summary.base_currency
    result = MoneySplit(base_currency=base, amount=amount)

    holdings = sorted(summary.holdings, key=lambda h: -(h.current_value or 0.0))
    values = {SHARES: 0.0, BONDS: 0.0, CASH: 0.0}
    held: list[AssetCandidate] = []
    for h in holdings:
        asset = asset_for_holding(h)
        part = part_of_plan(asset)
        if h.current_value is None:
            result.left_out[h.symbol] = "no_value"
        elif part is None:
            result.left_out[h.symbol] = "not_in_plan"
        else:
            values[part] += h.current_value
            held.append(asset)

    targets = {s.sleeve: s.target_weight / 100
               for s in ProfileService().summarize_fit(profile).core_allocations}
    shares: dict[str, float] = {}
    counted = targets
    if not values[CASH]:
        # Bank balances are not in the app, so "no cash" is unknown rather than zero. Cash then
        # takes its plain share, instead of swallowing every month's money.
        shares[CASH] = amount * targets[CASH]
        rest = 1 - targets[CASH]
        counted = {k: v / rest for k, v in targets.items() if k != CASH}
        result.cash_unknown = True
    shares |= split_amount(amount - sum(shares.values()), values, counted)

    snapshot = repo.get_latest_snapshot(profile_id)
    ranked = [r.candidate for r in snapshot.recommendations] if snapshot else []
    ideas = {part: _best(part, held, ranked, profile, base)
             for part in targets if shares[part] >= 0.01}
    prices = {}
    for best in filter(None, ideas.values()):
        stored = repo.get_latest_price_snapshot(best[0].symbol)
        if stored:
            price, currency = normalize_money(stored.price, stored.price_currency)
            prices[best[0].symbol] = (price, normalize_currency(currency) or base)
    rates = FxService(repo).rates_to(base, {c for _, c in prices.values()})

    total = sum(values.values())
    for part, target in targets.items():
        idea = None
        if ideas.get(part):
            asset, owned = ideas[part]
            price, currency = prices.get(
                asset.symbol, normalize_money(None, asset.price_currency))
            rate = rates.get(currency)
            idea = SplitIdea(
                symbol=asset.symbol, name=asset.name, asset_id=asset.asset_id,
                asset_type=asset.asset_type, owned=owned, currency=currency,
                units=round(shares[part] / (price * rate), 4) if price and rate else None)
        result.parts.append(SplitPart(
            part=part, target_pct=round(target * 100, 1), amount=round(shares[part], 2),
            current_pct=round(100 * values[part] / total, 1)
            if total and not (part == CASH and result.cash_unknown) else None,
            idea=idea))
    return result
