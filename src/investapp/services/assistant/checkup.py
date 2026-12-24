"""The check-up: gaps, contradictions and limits in what is recorded. Rules only, no AI, stored prices.

Titles name assets but hold no amounts and no percentages: they are also what is sent by email or
Telegram and what the AI may read. Details stay in the app."""
from collections.abc import Iterable
from datetime import date

from pydantic import BaseModel

from investapp.catalog import load_catalog
from investapp.models import EnrichedHolding, InvestmentHorizon, RiskTolerance
from investapp.services import bonds, caps, exclusions, share_splits
from investapp.services.app_settings import AppSettingsService
from investapp.services.portfolio import PortfolioService
from investapp.services.profile import ProfileService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

_RISKS = list(RiskTolerance)  # from careful to bold


class Finding(BaseModel):
    key: str  # stable, so that the weekly message can tell what is new
    title: str
    detail: str
    send: str | None = None  # a request that fixes it as it is
    fill: str | None = None  # the start of one, to complete in the box
    page: str | None = None
    tab: str | None = None  # of the Portfolio page
    action: str = ""


def _names(symbols: Iterable[str]) -> str:
    symbols = list(symbols)
    return ", ".join(symbols[:4]) + (f" and {len(symbols) - 4} more" if len(symbols) > 4 else "")


def _are(symbols: list[str], one: str, many: str) -> str:
    return one if len(symbols) == 1 else many


def check(repo: AppRepository) -> list[Finding]:
    stored = repo.get_profile()
    if stored is None:
        return [Finding(key="no-profile", title="Your profile is not set up",
                        detail="Suggestions and the ranking need it. It takes about two minutes.",
                        send="set up my profile", action="Set it up")]
    holdings = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo).holdings
    return [*_splits(repo), *_records(holdings), *_limits(repo, holdings), *_profile(stored[0], holdings, repo)]


def _splits(repo: AppRepository) -> list[Finding]:
    symbols = [p.symbol for p in share_splits.pending(repo)]
    return [Finding(
        key=f"split:{','.join(sorted(symbols))}", title=f"{_names(symbols)} had a share split",
        detail="Compare the number of shares with your broker's, so that the value here is right.",
        page="portfolio", tab="holdings", action="Check the shares")] if symbols else []


def _records(holdings: list[EnrichedHolding]) -> list[Finding]:
    out = []
    for kind, missing, word, why in (
        ("price", [h.symbol for h in holdings if h.entry_price is None], "price",
         "Without it the return can't be worked out."),
        ("date", [h.symbol for h in holdings if not h.purchase_date], "date",
         "It is needed for the exchange rate you bought at and for tax records."),
    ):
        if missing:
            out.append(Finding(
                key=f"no-{kind}:{','.join(sorted(missing))}",
                title=f"The purchase {kind} is missing for {_names(missing)}", detail=why,
                fill=f"correct the {word} of {missing[0]} to ", action=f"Add it for {missing[0]}"))
    typed = [h for h in holdings if h.in_percent]
    today = date.today()
    ended = [h.symbol for h in typed if (due := bonds.maturity(h.symbol)) and due < today]
    if ended:
        out.append(Finding(
            key=f"matured:{','.join(sorted(ended))}", title=f"{_names(ended)} {_are(ended, 'has', 'have')} matured",
            detail="Record the repayment as a sale, at 100% unless your broker shows another price.",
            page="portfolio", action="Open the portfolio"))
    for kind, some, title, why in (
        ("bond-price", [h.symbol for h in typed if h.current_price is None], "still needs a price",
         "No free source has bond prices, so you type the one your broker shows. Until then the purchase price counts."),
        ("old-price", [h.symbol for h in typed if h.price_is_old], "has an old price",
         f"It was typed more than {bonds.OLD_AFTER_DAYS} days ago. Copy today's from your broker."),
    ):
        some = [s for s in some if s not in ended]
        if some:
            out.append(Finding(key=f"{kind}:{','.join(sorted(some))}", title=f"{_names(some)} {title}", detail=why,
                               page="portfolio", tab="holdings", action="Type the price"))
    unpriced = [h.symbol for h in holdings if h.current_price is None and not h.in_percent]
    if unpriced:
        out.append(Finding(
            key=f"no-quote:{','.join(sorted(unpriced))}",
            title=f"There is no market price for {_names(unpriced)}",
            detail=f"{_are(unpriced, 'It is', 'They are')} left out of your totals. Check the ticker.", page="portfolio",
            action="Open the portfolio"))
    isins = {a.symbol: a.isin for a in load_catalog() if a.isin}
    same: dict[str, list[str]] = {}
    for h in holdings:
        if h.symbol in isins:
            same.setdefault(isins[h.symbol], []).append(h.symbol)
    for isin, symbols in same.items():
        if len(symbols) > 1:
            out.append(Finding(
                key=f"twice:{isin}", title=f"{' and '.join(symbols)} are the same product",
                detail="They are two listings of one fund or share. If you own it once, remove one.",
                fill=f"remove {symbols[1]}", action=f"Remove {symbols[1]}"))
    return out


def _limits(repo: AppRepository, holdings: list[EnrichedHolding]) -> list[Finding]:
    limits = caps.current_caps(repo, AppSettingsService(repo))
    total = sum(h.current_value or 0 for h in holdings)
    if len(holdings) < 2 or total <= 0:
        return []  # with one holding everything is over a limit, which says nothing
    known = {a.symbol: a for a in load_catalog()}
    out = []
    for h in holdings:
        asset = known.get(h.symbol)
        key = caps.asset_cap_key(asset) if asset else None
        share = (h.current_value or 0) / total
        if key and share > limits[key] + 0.001:
            out.append(Finding(
                key=f"over:{h.symbol}", title=f"{h.symbol} is above your limit for one position",
                detail=f"It is {share * 100:.1f}% of your holdings; your limit is {limits[key] * 100:g}%.",
                page="portfolio", tab="limits", action="See your limits"))
    parts = PortfolioService().get_allocation_breakdown(DEFAULT_PROFILE_ID, repo)
    for dimension, buckets in (("sector", parts.by_sector), ("region", parts.by_region)):
        for b in buckets:
            tag = b.label.strip().lower()
            if tag in caps.ignored_tags(dimension):
                continue
            limit = caps.tag_cap(limits, dimension, tag)[0]
            if b.allocation_pct / 100 > limit + 0.001:
                label = b.label.replace("-", " ")
                out.append(Finding(
                    key=f"over:{dimension}:{tag}", title=f"{label[:1].upper()}{label[1:]} is above your limit for one {dimension}",
                    detail=f"It is {b.allocation_pct:.1f}% of your holdings; your limit is {limit * 100:g}%.",
                    page="portfolio", tab="limits", action="See your limits"))
    return out


def _profile(profile, holdings: list[EnrichedHolding], repo: AppRepository) -> list[Finding]:
    out = []
    fits = ProfileService().summarize_fit(profile).suitability_assessment.recommended_risk_tolerance
    if _RISKS.index(profile.risk_tolerance) > _RISKS.index(fits):
        out.append(Finding(
            key=f"risk:{profile.risk_tolerance.value}:{fits.value}", title="Your risk level is higher than your answers suggest",
            detail=f"You chose {profile.risk_tolerance.value}. Your savings, experience and horizon point to {fits.value}.",
            send=f"set my risk to {fits.value}", action=f"Change to {fits.value}"))
    elif profile.investment_horizon == InvestmentHorizon.short and profile.risk_tolerance in _RISKS[2:]:
        out.append(Finding(
            key="short-and-bold", title="A short horizon and a high risk level don't fit together",
            detail="A fall in the market may not recover before you need the money.",
            send="less risk", action="Lower the risk"))
    held = [h.symbol for h in holdings if exclusions.matches(profile, h, main_only=True)]
    if held:
        out.append(Finding(
            key=f"excluded:{','.join(sorted(held))}", title=f"You own {_names(held)}, which you wanted to leave out",
            detail="Either the profile or the holding is out of date.", page="profile", action="Open your profile"))
    unknown = exclusions.unknown(profile)
    if unknown:
        out.append(Finding(
            key=f"unknown-exclusion:{','.join(sorted(unknown))}",
            title="Part of what you want to leave out can't be checked",
            detail=f"No data in InvestApp says which companies have to do with {', '.join(unknown)}, so nothing "
                   "is left out for it.", page="profile", action="Open your profile"))
    if profile.monthly_budget > 0 and not repo.list_reminders():
        out.append(Finding(
            key="no-reminder", title="You plan to invest every month but have no reminder for it",
            detail="I can write to you on the 1st of each month.",
            send="remind me every month to invest", action="Remind me"))
    return out
