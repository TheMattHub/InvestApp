"""Segment analysis helpers: the up-front cost estimate, the report, and the sizing context.

The money to deploy is one pot. Each row is sized on its own by `sizing.suggest`, then
`allocate_deployable` hands the pot out in conviction order so the rows never add up to more
than there is.
"""
import logging
import math
from datetime import UTC, datetime

from investapp import catalog
from investapp.models import (
    AllocationBreakdown,
    AssetCandidate,
    BlendedView,
    PortfolioSummary,
    Segment,
    SegmentReport,
    SegmentRow,
    SizingSuggestion,
    UserProfile,
)
from investapp.services import sizing
from investapp.services.ai_client import AiClient
from investapp.services.ai_privacy import held_symbols
from investapp.services.analysis.personas import input_estimate
from investapp.services.analysis.runner import PERSONAS, is_stock
from investapp.services.app_settings import AppSettingsService
from investapp.services.caps import current_caps
from investapp.services.portfolio import PortfolioService
from investapp.services.profile import ProfileService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)
_SHARED_NOTE = "reduced: the money to deploy is shared with higher-conviction rows"


def estimate(repo: AppRepository, client: AiClient, symbols: list[str]) -> tuple[int, float]:
    """(uncached persona calls, their summed estimated cost). Makes no AI call."""
    snapshots = repo.get_fundamentals(symbols)
    candidates = {c.symbol.upper(): c for c in catalog.load_catalog()}
    calls, cost = 0, 0.0
    for symbol in dict.fromkeys(symbols):
        snapshot = snapshots.get(symbol)
        # No snapshot: the runner abstains without a call. Funds use the look-through (math only).
        if snapshot is None or not is_stock(symbol, snapshot, candidates):
            continue
        for persona in PERSONAS:
            req = persona.build_request(snapshot)
            key = persona.key_for(client, symbol, snapshot, req)
            if repo.latest_decision_by_cache_key(key) is None:
                calls += 1
                cost += client.estimate_cost(req, input_estimate(req))
    return calls, cost


class SizingContext:
    """Portfolio, profile and caps read once, so sizing many rows costs one portfolio build."""

    def __init__(self, repo: AppRepository, symbols: list[str]) -> None:
        service = PortfolioService()
        self.portfolio: PortfolioSummary = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
        self.allocation: AllocationBreakdown = service.get_allocation_breakdown(
            DEFAULT_PROFILE_ID, repo)
        stored = repo.get_profile()
        self.profile: UserProfile = stored[0] if stored else ProfileService().default_profile()
        self.caps = current_caps(repo, AppSettingsService(repo))
        wanted = {s.upper() for s in symbols} | {h.symbol.upper() for h in self.portfolio.holdings}
        self.funds = {
            sym.upper(): snap.fund
            for sym, snap in repo.get_fundamentals(sorted(wanted)).items() if snap.fund
        }
        self.deployable = self.profile.lump_sum_amount + self.profile.monthly_budget
        self.total = sum(h.current_value or 0.0 for h in self.portfolio.holdings) + self.deployable
        self.held_values: dict[str, float] = {}
        for h in self.portfolio.holdings:
            key = h.symbol.upper()
            self.held_values[key] = self.held_values.get(key, 0.0) + (h.current_value or 0.0)

    def suggest(self, view: BlendedView, asset: AssetCandidate) -> SizingSuggestion:
        return sizing.suggest(view, asset, self.portfolio, self.allocation, self.profile,
                              self.caps, fund_profiles=self.funds)


def allocate_deployable(
    rows: list[SegmentRow], deployable: float, total: float, held_values: dict[str, float]
) -> None:
    """Cap each buy suggestion by the money still left, in the order given (conviction, high
    first). Mutates `rows`; a row left with nothing becomes a hold."""
    left = max(deployable, 0.0)
    for row in rows:
        s = row.sizing
        if s is None or s.action != "buy" or not s.amount:
            continue
        amount = min(s.amount, float(math.floor(left)))
        if amount == s.amount:
            left -= amount
            continue
        held = held_values.get(row.symbol.upper(), 0.0)
        weight = None if total <= 0 else round((held + amount) / total * 100, 2)
        notes = [*s.notes, _SHARED_NOTE]
        if amount <= 0:
            row.sizing = s.model_copy(update={
                "action": "hold", "amount": None, "limiting_cap": None, "notes": notes,
                "resulting_weight_pct": None if total <= 0 else round(held / total * 100, 2)})
        else:
            row.sizing = s.model_copy(update={
                "amount": amount, "limiting_cap": None, "notes": notes,
                "resulting_weight_pct": weight})
            left -= amount


def with_stored_prices(
    repo: AppRepository, assets: dict[str, AssetCandidate]
) -> dict[str, AssetCandidate]:
    """Fill a missing `latest_price` from the newest stored price snapshot.

    The full catalog carries no prices, and `sizing.suggest` refuses an unheld asset without
    one. Assets that already have a price are kept as they are.
    """
    missing = [a.symbol for a in assets.values() if a.latest_price is None]
    stored = {k.upper(): v for k, v in repo.get_latest_price_snapshots_as_dicts(missing).items()}
    out = dict(assets)
    for key, asset in assets.items():
        snap = stored.get(asset.symbol.upper())
        if asset.latest_price is None and snap and snap.get("price") is not None:
            out[key] = asset.model_copy(update={
                "latest_price": snap["price"],
                "price_currency": snap.get("price_currency") or asset.price_currency})
    return out


def _first_sentence(text: str) -> str:
    text = text.strip()
    cut = text.find(". ")
    return text if cut < 0 else text[:cut + 1]


def _key_risk(blended: BlendedView) -> str:
    active = [v for v in blended.views if not v.abstained and v.conviction is not None]
    if not active:
        return ""
    return _first_sentence(min(active, key=lambda v: v.conviction).thesis)


def build_report(
    repo: AppRepository, segment: Segment, blends: dict[str, BlendedView], cost_usd: float
) -> SegmentReport:
    ordered = sorted(blends.values(),
                     key=lambda b: (b.conviction is None, -(b.conviction or 0.0)))
    wanted = {b.symbol.upper() for b in ordered}
    assets = with_stored_prices(
        repo, {c.symbol.upper(): c for c in catalog.load_catalog() if c.symbol.upper() in wanted})
    held = held_symbols(repo)
    try:
        ctx: SizingContext | None = SizingContext(repo, [b.symbol for b in ordered])
    except Exception:  # sizing is garnish: a portfolio/FX failure must not lose the analysis
        logger.exception("sizing context failed; report has no sizing")
        ctx = None

    rows: list[SegmentRow] = []
    for b in ordered:
        asset = assets.get(b.symbol.upper())
        rows.append(SegmentRow(
            symbol=b.symbol, name=asset.name if asset else "",
            asset_type=asset.asset_type if asset else "", rating=b.rating,
            conviction=b.conviction, views=b.views, horizon_days=b.horizon_days,
            sizing=ctx.suggest(b, asset) if ctx and asset else None,
            key_risk=_key_risk(b), data_gaps=b.data_gaps, held=b.symbol.upper() in held))
    if ctx:
        allocate_deployable(rows, ctx.deployable, ctx.total, ctx.held_values)

    buying = [r.symbol for r in rows if r.rating in ("Buy", "Overweight")
              and r.sizing is not None and (r.sizing.amount or 0) > 0]
    trimming = [r.symbol for r in rows if r.held and r.rating in ("Underweight", "Sell")]
    return SegmentReport(
        segment=segment, generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        rows=rows, consider_buying=buying, consider_trimming=trimming, cost_usd=cost_usd)
