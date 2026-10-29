from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache

from investapp.catalog import load_catalog
from investapp.models import (
    AllocationBreakdown,
    AllocationBucket,
    AssetCandidate,
    EnrichedHolding,
    PortfolioAllocationContext,
    PortfolioSummary,
)
from investapp.services.fx import FxService, normalize_currency
from investapp.storage import AppRepository


@lru_cache(maxsize=1)
def _catalog_index() -> dict[str, AssetCandidate]:
    """Catalog asset_id → AssetCandidate, lazy-built from the full catalog."""
    return {a.asset_id: a for a in load_catalog()}


@lru_cache(maxsize=1)
def _catalog_by_symbol() -> dict[str, AssetCandidate]:
    """Catalog symbol (uppercase) → AssetCandidate, lazy-built from the full catalog."""
    return {a.symbol.upper(): a for a in load_catalog()}


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


# Yahoo quotes some exchanges in a minor unit (LSE pence "GBp"/"GBX", JSE cents "ZAc", TASE
# agorot "ILA"). Portfolio math sums prices across holdings as if they were all in the same
# major unit, so a minor-unit price left unconverted inflates cost basis / value / P&L for that
# holding by 100x. Keys are case-sensitive on purpose: "ZAc" is cents, "ZAC" is not a currency.
_MINOR_UNIT_CURRENCIES = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


def _normalize_money(price: float | None, currency: str | None) -> tuple[float | None, str | None]:
    if price is not None and currency in _MINOR_UNIT_CURRENCIES:
        return price / 100, _MINOR_UNIT_CURRENCIES[currency]
    return price, currency


def _base_currency(profile_id: str, repo: AppRepository) -> str:
    """The profile's base currency; EUR when no profile is saved."""
    saved = repo.get_profile(profile_id)
    return (normalize_currency(saved[0].base_currency) if saved else None) or "EUR"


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
            catalog_asset = _catalog_index().get(entry.asset_id) or _catalog_by_symbol().get(
                entry.symbol.upper()
            )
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
                    asset_type=asset_type,
                    regions=regions,
                    sectors=sectors,
                    themes=themes,
                    risk_level=risk_level,
                )
            )
        return enriched

    def _convert_holdings(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> tuple[str, list[_Converted], list[str]]:
        """Price every holding and convert it into the profile's base currency.

        Returns (base_currency, converted holdings, symbols excluded for lack of an FX rate).
        Rates are fetched once for all currencies present; amounts in different currencies are
        never summed, so a holding without a rate is excluded instead.
        """
        base = _base_currency(profile_id, repo)
        items: list[tuple[EnrichedHolding, float | None, str, str]] = []
        currencies: set[str] = set()
        for h in self.get_enriched_holdings(profile_id, repo):
            snapshot = repo.get_latest_price_snapshot(h.symbol)
            price, snap_cur = (
                _normalize_money(snapshot.price, snapshot.price_currency) if snapshot else (None, None)
            )
            snap_cur = normalize_currency(snap_cur)
            # Manual/external entries often have no currency: assume the snapshot's, else base.
            cost_cur = normalize_currency(h.price_currency) or snap_cur or base
            value_cur = snap_cur or cost_cur
            currencies.update({cost_cur, value_cur})
            items.append((h, price, value_cur, cost_cur))

        rates = self._fx_factory(repo).rates_to(base, currencies)
        converted: list[_Converted] = []
        unconverted: list[str] = []
        for h, price, value_cur, cost_cur in items:
            value_rate, cost_rate = rates.get(value_cur), rates.get(cost_cur)
            has_cost = bool(h.entry_price)
            if value_rate is None or (has_cost and cost_rate is None):
                unconverted.append(h.symbol)
                converted.append(_Converted(h, price, None, None, None))
                continue
            cost = h.entry_price * h.quantity * cost_rate if has_cost else None
            value = price * h.quantity * value_rate if price is not None else None
            converted.append(_Converted(h, price, value, cost, value_rate))
        return base, converted, unconverted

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
                    )
                )
            )

        total_unrealized_pnl = total_current_value - total_cost_basis
        total_unrealized_pnl_pct = (
            total_unrealized_pnl / total_cost_basis * 100
            if total_cost_basis > 0
            else 0.0
        )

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
        )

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
