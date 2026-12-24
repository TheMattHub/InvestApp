import logging
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache

from investapp.catalog import by_symbol, load_catalog
from investapp.models import (
    AllocationBreakdown,
    AllocationBucket,
    AssetCandidate,
    AssetPriceSnapshot,
    EnrichedHolding,
    PortfolioAllocationContext,
    PortfolioSummary,
    PortfolioValueHistory,
    PortfolioValuePoint,
    RiskTolerance,
)
from investapp.services import bonds
from investapp.services.fx import FxService, cooling_down, normalize_currency
from investapp.services.fx import normalize_money as _normalize_money
from investapp.services.providers import is_bad_close
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

# Entry rates fetched per backfill run; each is one Yahoo chart call.
_ENTRY_FX_BATCH = 50


@lru_cache(maxsize=1)
def _catalog_index() -> dict[str, AssetCandidate]:
    """Catalog asset_id → AssetCandidate, lazy-built from the full catalog."""
    return {a.asset_id: a for a in load_catalog()}


@lru_cache(maxsize=1)
def _catalog_by_symbol() -> dict[str, AssetCandidate]:
    """Catalog symbol (uppercase) → AssetCandidate, lazy-built from the full catalog."""
    return by_symbol(load_catalog())


def _catalog_asset(asset_id: str, symbol: str) -> AssetCandidate | None:
    return _catalog_index().get(asset_id) or _catalog_by_symbol().get(symbol.upper())


def asset_for_holding(h: EnrichedHolding) -> AssetCandidate:
    """The holding as an asset: catalog facts under the symbol it is held by, else its own."""
    known = None if h.is_external else _catalog_asset(h.asset_id, h.symbol)
    if known:
        return known.model_copy(update={"symbol": h.symbol})
    return AssetCandidate(
        asset_id=h.asset_id, symbol=h.symbol, name=h.name, asset_type=h.asset_type,
        regions=h.regions, sectors=h.sectors, themes=h.themes, notes="",
        risk_level=h.risk_level or RiskTolerance.balanced)


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _base_currency(profile_id: str, repo: AppRepository) -> str:
    """The profile's base currency; EUR when no profile is saved."""
    saved = repo.get_profile(profile_id)
    return (normalize_currency(saved[0].base_currency) if saved else None) or "EUR"


def _typed_price(repo: AppRepository, symbol: str) -> dict[str, object]:
    stored = repo.get_latest_price_snapshot(symbol)
    day = stored.recorded_at[:10] if stored else None
    return {"price_day": day, "price_is_old": bonds.is_old(day)}


def _fx_pair(currency: str, base: str) -> str:
    return f"{currency}{base}=X"


def _entry_day(raw: str | None) -> date | None:
    """The day whose closing rate is a purchase's entry rate.

    The purchase date when set; otherwise the day it was added (today for a new holding, the
    best known date for an old one). Future dates are clamped to today; unreadable -> None.
    """
    try:
        day = date.fromisoformat((raw or "")[:10])
    except ValueError:
        return None
    return min(day, datetime.now(UTC).date())


@dataclass
class _Converted:
    """A holding priced in its own currency, with value/cost in the base currency.

    rate is the price-currency -> base multiplier; None means the holding has no FX rate
    and is excluded from totals.
    """

    holding: EnrichedHolding
    price: float | None
    value: float | None
    cost: float | None
    rate: float | None


class PortfolioService:
    def __init__(
        self,
        fx_service_factory: Callable[[AppRepository], FxService] | None = None,
    ) -> None:
        self._fx_factory = fx_service_factory or FxService

    def get_enriched_holdings(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> list[EnrichedHolding]:
        entries = repo.get_watchlist(profile_id)
        metadata_map = repo.get_all_holding_metadata(profile_id)

        enriched: list[EnrichedHolding] = []
        for entry in entries:
            meta = metadata_map.get(entry.entry_id)
            if meta is None:
                continue  # skip watchlist entries with no holdings metadata (quantity)

            # Resolve allocation tags: catalog takes priority over manually stored metadata.
            catalog_asset = _catalog_asset(entry.asset_id, entry.symbol)
            if catalog_asset and not meta.is_external:
                asset_type = catalog_asset.asset_type
                regions = catalog_asset.regions
                sectors = catalog_asset.sectors
                themes = catalog_asset.themes
                risk_level = catalog_asset.risk_level.value
            else:
                asset_type = meta.asset_type
                regions = meta.regions
                sectors = meta.sectors
                themes = meta.themes
                risk_level = ""

            entry_price, price_currency = _normalize_money(entry.entry_price, entry.price_currency)
            enriched.append(
                EnrichedHolding(
                    entry_id=entry.entry_id,
                    profile_id=entry.profile_id,
                    symbol=entry.symbol,
                    asset_id=entry.asset_id,
                    name=entry.name,
                    entry_price=entry_price,
                    price_currency=price_currency,
                    notes=entry.notes,
                    added_at=entry.added_at,
                    quantity=meta.quantity,
                    purchase_date=meta.purchase_date,
                    is_external=meta.is_external,
                    entry_fx_rate=meta.entry_fx_rate,
                    entry_fx_date=meta.entry_fx_date,
                    entry_fx_pair=meta.entry_fx_pair,
                    asset_type=asset_type,
                    regions=regions,
                    sectors=sectors,
                    themes=themes,
                    risk_level=risk_level,
                    in_percent=bonds.in_percent(entry.symbol, asset_type or "other"),
                )
            )
        return enriched

    @staticmethod
    def _price_and_currencies(
        h: EnrichedHolding, repo: AppRepository, base: str
    ) -> tuple[float | None, str, str]:
        """(latest price, value currency, cost currency), minor units already in major units."""
        snapshot = repo.get_latest_price_snapshot(h.symbol)
        price, snap_cur = (
            _normalize_money(snapshot.price, snapshot.price_currency) if snapshot else (None, None)
        )
        snap_cur = normalize_currency(snap_cur)
        # Manual/external entries often have no currency: assume the snapshot's, else base.
        cost_cur = normalize_currency(h.price_currency) or snap_cur or base
        value_cur = snap_cur or cost_cur
        return price, value_cur, cost_cur

    def _convert_holdings(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> tuple[str, list[_Converted], list[str]]:
        """Price every holding and convert it into the profile's base currency.

        Returns (base_currency, converted holdings, symbols excluded for lack of an FX rate).
        Value uses today's rate; cost uses the stored purchase-date rate, so P&L includes the
        currency gain or loss. A holding with no valid entry rate yet falls back to today's
        rate and is flagged cost_at_today_fx. Amounts in different currencies are never
        summed, so a holding without any usable rate is excluded instead.
        """
        base = _base_currency(profile_id, repo)
        items: list[tuple[EnrichedHolding, float | None, str, str]] = []
        currencies: set[str] = set()
        for h in self.get_enriched_holdings(profile_id, repo):
            price, value_cur, cost_cur = self._price_and_currencies(h, repo, base)
            currencies.update({cost_cur, value_cur})
            items.append((h, price, value_cur, cost_cur))

        rates = self._fx_factory(repo).rates_to(base, currencies)
        converted: list[_Converted] = []
        unconverted: list[str] = []
        for h, price, value_cur, cost_cur in items:
            value_rate = rates.get(value_cur)
            has_cost = bool(h.entry_price)
            at_today_fx = False
            if cost_cur == base:
                cost_rate: float | None = 1.0
            elif h.entry_fx_rate and h.entry_fx_pair == _fx_pair(cost_cur, base):
                cost_rate = h.entry_fx_rate
            else:
                # No stored rate, or it was taken for another currency or base.
                cost_rate = rates.get(cost_cur)
                at_today_fx = has_cost
            if value_rate is None or (has_cost and cost_rate is None):
                unconverted.append(h.symbol)
                converted.append(_Converted(h, price, None, None, None))
                continue
            cost = h.entry_price * h.quantity * cost_rate if has_cost else None
            value = price * h.quantity * value_rate if price is not None else None
            holding = h.model_copy(update={"cost_at_today_fx": True}) if at_today_fx else h
            converted.append(_Converted(holding, price, value, cost, value_rate))
        return base, converted, unconverted

    def fill_entry_fx_rates(
        self,
        profile_id: str,
        repo: AppRepository,
        *,
        entry_ids: set[int] | None = None,
        limit: int = _ENTRY_FX_BATCH,
    ) -> int:
        """Store the purchase-date rate of every buy that lacks a valid one; returns how many
        holdings were updated. A holding's own rate is the cost-weighted average of its buys.

        Holdings in the base currency or without an entry price need none. A holding with no
        rate for its date is skipped; a fetch failure (the FX cooldown is then on) stops the
        batch, and the next run retries.
        """
        from investapp.services.transactions import TransactionService  # it builds on this module

        trades = TransactionService()
        base = _base_currency(profile_id, repo)
        fx = self._fx_factory(repo)
        filled = 0
        for h in self.get_enriched_holdings(profile_id, repo):
            if filled >= limit:
                break
            if (entry_ids is not None and h.entry_id not in entry_ids) or not h.entry_price:
                continue
            _, _, cost_cur = self._price_and_currencies(h, repo, base)
            pair = _fx_pair(cost_cur, base)
            if cost_cur == base or (h.entry_fx_rate and h.entry_fx_pair == pair):
                continue
            buys = trades.buys_without_rate(profile_id, h.symbol, pair)
            found: dict[int, tuple[float, str]] = {}
            for tx_id, bought in buys or [(0, h.purchase_date)]:
                day = _entry_day(bought or h.added_at)
                rate = fx.rate_on(cost_cur, base, day) if day else None
                if rate is not None:
                    found[tx_id] = (rate, day.isoformat())
                elif cooling_down():
                    break
            if buys and found:
                trades.save_rates(profile_id, h.symbol, found, pair)
            elif found:  # a holding with no recorded trades
                repo.set_entry_fx(h.entry_id, *found[0], pair)
            filled += bool(found)
            if cooling_down():
                break
        return filled

    def get_portfolio_summary(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> PortfolioSummary:
        base, converted, unconverted = self._convert_holdings(profile_id, repo)
        generated_at = _utc_now()

        total_cost_basis = 0.0
        total_current_value = 0.0
        price_data_coverage = 0

        enriched_with_prices: list[EnrichedHolding] = []
        for c in converted:
            current_value, cost_basis = c.value, c.cost
            unrealized_pnl = (
                current_value - cost_basis
                if current_value is not None and cost_basis is not None
                else None
            )
            unrealized_pnl_pct = (
                (unrealized_pnl / cost_basis * 100)
                if unrealized_pnl is not None and cost_basis and cost_basis > 0
                else None
            )

            if c.price is not None:
                price_data_coverage += 1
            if cost_basis is not None:
                total_cost_basis += cost_basis
            if current_value is not None:
                total_current_value += current_value
            else:
                # Fall back to cost basis so totals remain consistent.
                total_current_value += cost_basis or 0.0

            enriched_with_prices.append(
                c.holding.model_copy(
                    update=dict(
                        current_price=c.price,
                        current_value=current_value,
                        cost_basis=cost_basis,
                        unrealized_pnl=unrealized_pnl,
                        unrealized_pnl_pct=unrealized_pnl_pct,
                        fx_rate=c.rate,
                        **(_typed_price(repo, c.holding.symbol) if c.holding.in_percent else {}),
                    )
                )
            )

        total_unrealized_pnl = total_current_value - total_cost_basis
        total_unrealized_pnl_pct = (
            total_unrealized_pnl / total_cost_basis * 100
            if total_cost_basis > 0
            else 0.0
        )

        at_today_fx = [h.symbol for h in enriched_with_prices if h.cost_at_today_fx]
        return PortfolioSummary(
            profile_id=profile_id,
            generated_at=generated_at,
            holdings_count=len(converted),
            holdings_with_quantity=len(converted),
            total_cost_basis=round(total_cost_basis, 2),
            total_current_value=round(total_current_value, 2),
            total_unrealized_pnl=round(total_unrealized_pnl, 2),
            total_unrealized_pnl_pct=round(total_unrealized_pnl_pct, 2),
            holdings=enriched_with_prices,
            price_data_coverage=price_data_coverage,
            base_currency=base,
            unconverted_symbols=unconverted,
            cost_at_today_fx_count=len(at_today_fx),
            cost_at_today_fx_symbols=at_today_fx,
        )

    def get_value_history(
        self,
        profile_id: str,
        repo: AppRepository,
        load_daily: Callable[[str], list[AssetPriceSnapshot]],
    ) -> PortfolioValueHistory:
        """What today's holdings were worth on each past day, at today's exchange rates.

        This follows the prices of what is held now; it does not replay past purchases and sales.
        Days start where every included holding has a price. A holding without price history, or
        whose history is much shorter than the others', is left out and listed.
        """
        base, converted, _ = self._convert_holdings(profile_id, repo)
        held = [c for c in converted if c.rate is not None]
        with ThreadPoolExecutor(max_workers=4) as pool:
            histories = list(pool.map(lambda c: load_daily(c.holding.symbol), held))

        series: list[tuple[_Converted, dict[str, float]]] = []
        missing = [c.holding.symbol for c in converted if c.rate is None]
        for c, history in zip(held, histories, strict=True):
            closes = {h.recorded_at[:10]: _normalize_money(h.price, h.price_currency)[0]
                      for h in history if h.price is not None}
            days = sorted(closes)
            for before, day, after in zip(days, days[1:], days[2:]):
                if before in closes and is_bad_close([closes[before], closes[day]], closes[after]):
                    del closes[day]  # the close before it is carried forward
            if len(closes) < 2:
                missing.append(c.holding.symbol)
            else:
                series.append((c, closes))
        if series:
            earliest = min(date.fromisoformat(min(closes)) for _, closes in series)
            latest = date.fromisoformat(max(max(closes) for _, closes in series))
            # A newly listed asset must not cut everyone else's history down to a few days.
            limit = (earliest + (latest - earliest) / 2).isoformat()
            short = [c.holding.symbol for c, closes in series if min(closes) > limit]
            missing += short
            series = [(c, closes) for c, closes in series if min(closes) <= limit]

        points: list[PortfolioValuePoint] = []
        start = max((min(closes) for _, closes in series), default="")
        last: dict[int, float] = {}
        for day in sorted({d for _, closes in series for d in closes}):
            total = 0.0
            for c, closes in series:
                price = closes.get(day, last.get(c.holding.entry_id))
                if price is not None:
                    last[c.holding.entry_id] = price
                    total += price * c.holding.quantity * c.rate
            if day >= start:
                points.append(PortfolioValuePoint(date=day, value=round(total, 2)))
        return PortfolioValueHistory(base_currency=base, points=points, missing_symbols=missing)

    def get_allocation_breakdown(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> AllocationBreakdown:
        base, converted, unconverted = self._convert_holdings(profile_id, repo)
        generated_at = _utc_now()

        # Value each converted holding (fall back to cost basis); excluded ones are skipped.
        holding_values: list[tuple[EnrichedHolding, float, float]] = []
        for c in converted:
            if c.rate is None:
                continue
            value = c.value if c.value is not None else (c.cost or 0.0)
            holding_values.append((c.holding, value, c.cost or 0.0))

        total_mv = sum(v for _, v, _ in holding_values)

        def _buckets(dimension_getter) -> list[AllocationBucket]:
            # sum value for each label (even split for multi-tag assets)
            bucket_value: dict[str, float] = defaultdict(float)
            bucket_cost: dict[str, float] = defaultdict(float)
            bucket_count: dict[str, int] = defaultdict(int)

            for h, value, full_cost in holding_values:
                tags = dimension_getter(h)
                if not tags:
                    tags = ["Unknown"]
                weight = 1.0 / len(tags)
                cost = full_cost / len(tags)
                for tag in tags:
                    bucket_value[tag] += value * weight
                    bucket_cost[tag] += cost
                    bucket_count[tag] += 1

            result: list[AllocationBucket] = []
            for label, mv in sorted(bucket_value.items(), key=lambda x: -x[1]):
                pct = (mv / total_mv * 100) if total_mv > 0 else 0.0
                result.append(
                    AllocationBucket(
                        label=label,
                        allocation_pct=round(pct, 1),
                        market_value=round(mv, 2),
                        cost_basis=round(bucket_cost[label], 2),
                        holdings_count=bucket_count[label],
                    )
                )
            return result

        return AllocationBreakdown(
            profile_id=profile_id,
            generated_at=generated_at,
            total_market_value=round(total_mv, 2),
            by_asset_type=_buckets(lambda h: [h.asset_type] if h.asset_type else ["Unknown"]),
            by_region=_buckets(lambda h: h.regions),
            by_sector=_buckets(lambda h: h.sectors),
            by_theme=_buckets(lambda h: h.themes),
            by_risk_level=_buckets(lambda h: [h.risk_level] if h.risk_level else ["Unknown"]),
            base_currency=base,
            unconverted_symbols=unconverted,
        )

    def build_allocation_context(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> PortfolioAllocationContext:
        breakdown = self.get_allocation_breakdown(profile_id, repo)

        def _weights(buckets: list[AllocationBucket]) -> dict[str, float]:
            return {b.label: b.allocation_pct for b in buckets}

        return PortfolioAllocationContext(
            total_value=breakdown.total_market_value,
            region_weights=_weights(breakdown.by_region),
            sector_weights=_weights(breakdown.by_sector),
            asset_type_weights=_weights(breakdown.by_asset_type),
            theme_weights=_weights(breakdown.by_theme),
        )


def record_entry_fx(repo: AppRepository, entry_id: int, profile_id: str = DEFAULT_PROFILE_ID) -> None:
    """Called after a holding is saved. Never raises: a save must not fail because FX is
    unavailable; the holding then shows cost at today's rate until the backfill fills it."""
    try:
        PortfolioService().fill_entry_fx_rates(profile_id, repo, entry_ids={entry_id}, limit=1)
    except Exception:
        logger.warning("Entry FX rate for holding %s not stored; backfill will retry",
                       entry_id, exc_info=True)


def backfill_entry_fx(profile_id: str = DEFAULT_PROFILE_ID) -> int:
    """Scheduler job: fill missing entry rates for existing holdings, one batch per run."""
    try:
        return PortfolioService().fill_entry_fx_rates(profile_id, AppRepository())
    except Exception:
        logger.warning("Entry FX backfill failed", exc_info=True)
        return 0
