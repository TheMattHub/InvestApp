"""Portfolio caps (spec §13): balanced defaults, user-only outer bounds, and the cap log.

Caps are fractions of the portfolio. The effective value of a key is the newest applied/approved
row in `cap_changes`, else BALANCED, always clamped to [0.5 × BALANCED, outer bound]. The outer
bound wins when the user sets it below that floor: the AI must never cross it.
"""
from __future__ import annotations

import logging
import math

from pydantic import BaseModel

from investapp.models import AssetCandidate
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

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


# --- Proposals and decisions (Phase B Task 10) --------------------------------------------------
# Rows in cap_changes are append-only: a decision never edits the pending row, it inserts an
# approved/rejected/superseded row that points back at it (ref_change_id). A pending row is "open"
# until some row references it (storage.open_pending_cap_changes).

class CapProposal(BaseModel):
    cap_key: str
    value: float
    reason: str


class CapDecisionError(ValueError):
    """The change cannot be decided (already decided, superseded, or no longer safe to approve)."""


def _row(repo: AppRepository, change_id: int) -> dict:
    for row in repo.list_cap_changes():
        if row["change_id"] == change_id:
            return row
    raise LookupError(f"cap change {change_id} not found")


def apply_proposals(
    repo: AppRepository, settings: AppSettingsService, proposals: list[CapProposal], source: str,
) -> list[dict]:
    """Tightening applies now, loosening pends for approval; each proposal is judged on its own.

    Unknown keys, non-finite values and no-ops are skipped. A proposal that inserts a row first
    supersedes the key's open pending row, so at most one pending row exists per key.
    Returns every row inserted (applied, pending, superseded).
    """
    outer = outer_bounds(settings)
    inserted: list[dict] = []
    for p in proposals:
        if p.cap_key not in CAP_KEYS or not math.isfinite(p.value):
            logger.info("cap proposal skipped: %s=%r", p.cap_key, p.value)
            continue
        current = current_caps(repo, settings)[p.cap_key]
        # Floor 0.5 × BALANCED; the outer bound wins when it is lower (clamp_cap order).
        value = clamp_cap(p.cap_key, p.value, outer)
        if math.isclose(value, current, abs_tol=1e-9):
            continue
        open_row = repo.open_pending_cap_changes().get(p.cap_key)
        if open_row:
            sid = repo.insert_cap_change(
                p.cap_key, open_row["old_value"], open_row["new_value"], "superseded", source,
                f"superseded by a newer proposal (change {open_row['change_id']})",
                ref_change_id=open_row["change_id"],
            )
            inserted.append(_row(repo, sid))
        status = "applied" if value < current else "pending"
        cid = repo.insert_cap_change(p.cap_key, current, value, status, source, p.reason)
        inserted.append(_row(repo, cid))
    return inserted


def decide(
    repo: AppRepository, change_id: int, approve: bool, settings: AppSettingsService | None = None,
) -> dict:
    """User decision on an open pending row. Raises LookupError (unknown id) or CapDecisionError."""
    settings = settings or AppSettingsService(repo)
    row = _row(repo, change_id)
    key = row["cap_key"]
    open_row = repo.open_pending_cap_changes().get(key)
    if row["status"] != "pending" or not open_row or open_row["change_id"] != change_id:
        raise CapDecisionError(f"cap change {change_id} is not an open pending proposal")
    if not approve:
        cid = repo.insert_cap_change(key, row["old_value"], row["new_value"], "rejected", "user",
                                     f"rejected change {change_id}", ref_change_id=change_id)
        return _row(repo, cid)
    # B8: a tightening applied after this proposal expresses a newer intent; approving the older
    # loosening would silently undo it.
    for later in repo.list_cap_changes(key):
        if (later["change_id"] > change_id and later["status"] in ("applied", "approved")
                and later["new_value"] < row["new_value"]):
            raise CapDecisionError(
                f"cannot approve change {change_id}: change {later['change_id']} later tightened "
                f"{key} to {later['new_value']:.2f}, below the proposed {row['new_value']:.2f}")
    current = current_caps(repo, settings)[key]
    value = clamp_cap(key, row["new_value"], outer_bounds(settings))  # outer bound may have moved
    cid = repo.insert_cap_change(key, current, value, "approved", "user",
                                 f"approved change {change_id}", ref_change_id=change_id)
    return _row(repo, cid)
