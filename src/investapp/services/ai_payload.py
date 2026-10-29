"""Builds the dicts that go into cloud prompts.

Profile data is fail-closed: only the fields in _PROFILE_FIELDS are exposed, so a field added to
UserProfile later (an e-mail address, an amount) stays out of prompts until someone adds it here.
Weights are percentages only; amounts and quantities never leave this module.
"""
import json
from typing import Any

from investapp.models import (
    AllocationBreakdown,
    FundamentalsSnapshot,
    PortfolioSummary,
    UserProfile,
)

_PROFILE_FIELDS = {
    "risk_tolerance", "investment_horizon", "objectives", "trading_style", "preferred_regions",
    "preferred_sectors", "excluded_sectors", "preferred_assets", "dividend_preference",
    "esg_preference", "base_currency", "suitability_profile",
}
# Dropped so an unchanged filing gives an identical prompt (cache key) and internal flags stay local.
_SNAPSHOT_EXCLUDED = {"fetched_at", "content_hash", "data_gaps"}


def profile_view(profile: UserProfile) -> dict:
    return profile.model_dump(mode="json", include=_PROFILE_FIELDS)


def snapshot_view(snapshot: FundamentalsSnapshot) -> dict:
    return snapshot.model_dump(mode="json", exclude=_SNAPSHOT_EXCLUDED)


def _pcts(totals: dict[str, float]) -> dict[str, float]:
    whole = sum(totals.values())
    if whole <= 0:
        return {}
    return {k: round(v / whole * 100, 1) for k, v in totals.items()}


def weights_view(summary: PortfolioSummary, allocation: AllocationBreakdown) -> dict:
    """Percent weights by asset, currency, region, sector and asset type.

    Holdings without an FX rate (summary.unconverted_symbols) or a price have no comparable value
    and are left out, matching how the totals are computed.
    """
    skipped = set(summary.unconverted_symbols)
    by_asset: dict[str, float] = {}
    by_currency: dict[str, float] = {}
    for h in summary.holdings:
        if h.symbol in skipped or not h.current_value:
            continue
        by_asset[h.symbol] = by_asset.get(h.symbol, 0.0) + h.current_value
        # price_currency is the holding's own currency (minor units already normalised).
        cur = (h.price_currency or summary.base_currency).upper()
        by_currency[cur] = by_currency.get(cur, 0.0) + h.current_value

    def labels(buckets) -> dict[str, float]:
        return {b.label: round(b.allocation_pct, 1) for b in buckets}

    return {
        "by_asset": _pcts(by_asset),
        "by_currency": _pcts(by_currency),
        "by_region": labels(allocation.by_region),
        "by_sector": labels(allocation.by_sector),
        "by_asset_type": labels(allocation.by_asset_type),
    }


def render(view: Any) -> str:
    """Deterministic JSON, so the text can double as a cache key."""
    return json.dumps(view, sort_keys=True, separators=(",", ":"))
