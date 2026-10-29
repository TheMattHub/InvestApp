"""Portfolio caps (spec §13): balanced defaults, user-only outer bounds, and the cap log.

Caps are fractions of the portfolio. The effective value of a key is the newest applied/approved
row in `cap_changes`, else BALANCED, always clamped to [0.5 × BALANCED, outer bound]. The outer
bound wins when the user sets it below that floor: the AI must never cross it.
Proposing and deciding cap changes (apply_proposals/decide) is Phase B Task 10.
"""
from __future__ import annotations

from investapp.models import AssetCandidate
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

CAP_KEYS: tuple[str, ...] = ("single_stock", "sector_fund", "sector", "region")

BALANCED: dict[str, float] = {"single_stock": 0.05, "sector_fund": 0.15, "sector": 0.30, "region": 0.75}
OUTER_DEFAULT: dict[str, float] = {"single_stock": 0.10, "sector_fund": 0.25, "sector": 0.40, "region": 0.85}

# Tags that describe breadth, an asset class or a style, not an industry sector, so they carry no
# sector cap (B2 + controller ruling). Bond sub-classes (government, corporate, …) are asset-class
# tags too: otherwise a bond buyer would hit the 30% sector cap on "government".
IGNORED_SECTOR_TAGS = frozenset({
    "diversified", "broad", "unknown", "multi-sector",
    "fixed-income", "bonds", "government", "corporate", "municipal", "inflation-linked",
    "money-market", "dividend", "quality-factor", "value-factor", "momentum-factor",
    "min-volatility", "esg",
})
IGNORED_REGION_TAGS = frozenset({"global", "unknown"})
_MONEY_MARKET_TAGS = frozenset({"money-market", "money_market", "money market", "cash"})


def outer_bounds(settings: AppSettingsService) -> dict[str, float]:
    """User-set outer bounds, kept within (0, 1]; a non-positive value falls back to the default."""
    out: dict[str, float] = {}
    for key in CAP_KEYS:
        value = settings.get_float(f"cap_outer_{key}", OUTER_DEFAULT[key])
        out[key] = min(value, 1.0) if value > 0 else OUTER_DEFAULT[key]
    return out


def clamp_cap(key: str, value: float, outer: dict[str, float]) -> float:
    return min(max(value, 0.5 * BALANCED[key]), outer[key])


def current_caps(repo: AppRepository, settings: AppSettingsService) -> dict[str, float]:
    outer = outer_bounds(settings)
    stored = repo.latest_effective_caps()
    return {key: clamp_cap(key, stored.get(key, BALANCED[key]), outer) for key in CAP_KEYS}


def _tags(*groups: list[str]) -> set[str]:
    return {t.strip().lower() for group in groups for t in group if t and t.strip()}


def asset_cap_key(asset: AssetCandidate) -> str | None:
    """Which position cap applies: None means no position cap (broad ETF, money market)."""
    categories = _tags([asset.asset_type], asset.asset_categories)
    if _tags(asset.asset_categories, asset.sectors, asset.themes) & _MONEY_MARKET_TAGS \
            or "money market" in asset.name.lower():
        return None
    if "stock" in categories:
        return "single_stock"
    if "bond" in categories:
        return "sector_fund"
    if categories & {"etf", "fund"}:
        # Sector fund only with at least one real industry sector; otherwise it is broad.
        return "sector_fund" if _tags(asset.sectors) - IGNORED_SECTOR_TAGS else None
    # Unknown instrument type: treat it like a single stock, the tightest cap.
    return "single_stock"
