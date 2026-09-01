from collections import defaultdict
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


# Yahoo quotes LSE-listed securities in pence (currency "GBp"/"GBX"), not pounds. Portfolio
# math sums prices across holdings as if they were all in the same major unit, so a pence
# price left unconverted inflates cost basis / value / P&L for that holding by 100x.
_PENCE_CURRENCIES = {"GBp", "GBX"}


def _normalize_money(price: float | None, currency: str | None) -> tuple[float | None, str | None]:
    if price is not None and currency in _PENCE_CURRENCIES:
        return price / 100, "GBP"
    return price, currency


class PortfolioService:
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

    def get_portfolio_summary(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> PortfolioSummary:
        holdings = self.get_enriched_holdings(profile_id, repo)
        generated_at = _utc_now()

        total_cost_basis = 0.0
        total_current_value = 0.0
        price_data_coverage = 0

        enriched_with_prices: list[EnrichedHolding] = []
        for h in holdings:
            snapshot = repo.get_latest_price_snapshot(h.symbol)
            current_price, _ = (
                _normalize_money(snapshot.price, snapshot.price_currency) if snapshot else (None, None)
            )
            cost_basis = (h.entry_price or 0.0) * h.quantity if h.entry_price else None
            current_value = current_price * h.quantity if current_price is not None else None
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

            if current_price is not None:
                price_data_coverage += 1
            if cost_basis is not None:
                total_cost_basis += cost_basis
            if current_value is not None:
                total_current_value += current_value
            else:
                # Fall back to cost basis so totals remain consistent.
                total_current_value += cost_basis or 0.0

            enriched_with_prices.append(
                h.model_copy(
                    update=dict(
                        current_price=current_price,
                        current_value=current_value,
                        cost_basis=cost_basis,
                        unrealized_pnl=unrealized_pnl,
                        unrealized_pnl_pct=unrealized_pnl_pct,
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
            holdings_count=len(holdings),
            holdings_with_quantity=len(holdings),
            total_cost_basis=round(total_cost_basis, 2),
            total_current_value=round(total_current_value, 2),
            total_unrealized_pnl=round(total_unrealized_pnl, 2),
            total_unrealized_pnl_pct=round(total_unrealized_pnl_pct, 2),
            holdings=enriched_with_prices,
            price_data_coverage=price_data_coverage,
        )

    def get_allocation_breakdown(
        self,
        profile_id: str,
        repo: AppRepository,
    ) -> AllocationBreakdown:
        holdings = self.get_enriched_holdings(profile_id, repo)
        generated_at = _utc_now()

        # Compute current_value for each holding (fall back to cost basis).
        holding_values: list[tuple[EnrichedHolding, float]] = []
        for h in holdings:
            snapshot = repo.get_latest_price_snapshot(h.symbol)
            price = (
                _normalize_money(snapshot.price, snapshot.price_currency)[0]
                if snapshot
                else h.entry_price
            )
            value = (price or 0.0) * h.quantity
            holding_values.append((h, value))

        total_mv = sum(v for _, v in holding_values)

        def _buckets(dimension_getter) -> list[AllocationBucket]:
            # sum value for each label (even split for multi-tag assets)
            bucket_value: dict[str, float] = defaultdict(float)
            bucket_cost: dict[str, float] = defaultdict(float)
            bucket_count: dict[str, int] = defaultdict(int)

            for h, value in holding_values:
                tags = dimension_getter(h)
                if not tags:
                    tags = ["Unknown"]
                weight = 1.0 / len(tags)
                cost = ((h.entry_price or 0.0) * h.quantity) / len(tags)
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
