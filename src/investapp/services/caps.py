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


# Per-label overrides (D3): "region:<label>" / "sector:<label>" refine the generic region / sector
# cap for one tag. They share the generic key's outer bound and floor, and the same cap_changes log.
LABEL_DIMENSIONS: tuple[str, ...] = ("region", "sector")
_IGNORED_BY_DIMENSION = {"region": IGNORED_REGION_TAGS, "sector": IGNORED_SECTOR_TAGS}


# new_value of the `user` row that removes a label override. A sentinel, not the generic value at
# removal time: otherwise a later change of the generic cap would resurrect the override.
REMOVED_OVERRIDE = 0.0


def split_label_key(key: str) -> tuple[str, str] | None:
    """("region", "Europe") for "region:Europe"; None for a generic or malformed key."""
    dimension, sep, label = key.partition(":")
    label = label.strip()
    return (dimension, label) if sep and dimension in LABEL_DIMENSIONS and label else None


def _generic_key(key: str) -> str:
    parts = split_label_key(key)
    return parts[0] if parts else key


def clamp_cap(key: str, value: float, outer: dict[str, float]) -> float:
    """Clamp to [0.5 × BALANCED, outer bound]; a label key uses its dimension's numbers."""
    base = _generic_key(key)
    return min(max(value, 0.5 * BALANCED[base]), outer[base])


def current_caps(repo: AppRepository, settings: AppSettingsService) -> dict[str, float]:
    """Generic caps plus active label overrides. A label key whose latest value is the removal
    sentinel (0, written by remove_override) has no override; the check runs before clamping,
    which would lift 0 to the floor."""
    outer = outer_bounds(settings)
    stored = repo.latest_effective_caps()
    caps = {key: clamp_cap(key, stored.get(key, BALANCED[key]), outer) for key in CAP_KEYS}
    for key, value in stored.items():
        if split_label_key(key) and math.isfinite(value) and value != REMOVED_OVERRIDE:
            caps[key] = clamp_cap(key, value, outer)
    return caps


def effective_cap(caps: dict[str, float], key: str) -> float:
    """The cap for a generic or label key: the override when present, else the dimension's cap."""
    return caps[key] if key in caps else caps[_generic_key(key)]


def tag_cap(caps: dict[str, float], dimension: str, tag: str) -> tuple[float, str]:
    """(cap, name) for one sector/region tag: its label override when present, else the generic cap.
    The tag is lower-cased by the callers; override keys keep the catalog's spelling."""
    prefix = f"{dimension}:"
    for key, value in caps.items():
        if key.startswith(prefix) and key[len(prefix):].strip().lower() == tag:
            return value, key
    return caps[dimension], dimension


def ignored_tags(dimension: str) -> frozenset[str]:
    """Tags no limit applies to (diversified, Global, ...), in lower case."""
    return frozenset(_IGNORED_BY_DIMENSION[dimension])


def canonical_label_key(repo: AppRepository, key: str) -> str | None:
    """The key spelled as the catalog spells the label, or None when it is not a valid override.

    Valid = region:/sector: prefix, not an ignored tag (diversified, Global, ...), and the label is
    in the `regions` / `sectors` list of some catalog row. The match is case-insensitive (an AI
    reply may differ in case); the stored key uses the catalog's spelling.
    """
    parts = split_label_key(key)
    if parts is None:
        return None
    dimension, label = parts
    if label.lower() in _IGNORED_BY_DIMENSION[dimension]:
        return None
    tag = repo.catalog_tag_spelling(dimension, label)
    return f"{dimension}:{tag}" if tag else None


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
        key = canonical_label_key(repo, p.cap_key) if split_label_key(p.cap_key) else p.cap_key
        if key not in CAP_KEYS and not (key and split_label_key(key)) or not math.isfinite(p.value):
            logger.info("cap proposal skipped: %s=%r", p.cap_key, p.value)
            continue
        current = effective_cap(current_caps(repo, settings), key)
        # Floor 0.5 × BALANCED; the outer bound wins when it is lower (clamp_cap order).
        value = clamp_cap(key, p.value, outer)
        if math.isclose(value, current, abs_tol=1e-9):
            continue
        inserted.extend(_supersede_open(repo, key, source))
        status = "applied" if value < current else "pending"
        cid = repo.insert_cap_change(key, current, value, status, source, p.reason)
        inserted.append(_row(repo, cid))
    return inserted


def _supersede_open(repo: AppRepository, key: str, source: str) -> list[dict]:
    open_row = repo.open_pending_cap_changes().get(key)
    if not open_row:
        return []
    sid = repo.insert_cap_change(
        key, open_row["old_value"], open_row["new_value"], "superseded", source,
        f"superseded by a newer proposal (change {open_row['change_id']})",
        ref_change_id=open_row["change_id"],
    )
    return [_row(repo, sid)]


def remove_override(repo: AppRepository, settings: AppSettingsService, key: str) -> dict:
    """User removes a label override: a `user` row with the REMOVED_OVERRIDE sentinel (current_caps
    then drops the key). An open pending change for the key is superseded. LookupError if none."""
    caps = current_caps(repo, settings)
    match = next((k for k in caps if k not in CAP_KEYS and k.lower() == key.lower()), None)
    if match is None:
        raise LookupError(f"no override for {key}")
    _supersede_open(repo, match, "user")
    cid = repo.insert_cap_change(match, caps[match], REMOVED_OVERRIDE, "applied", "user",
                                 "override removed")
    return _row(repo, cid)


def set_by_user(
    repo: AppRepository, settings: AppSettingsService, key: str, value: float, reason: str,
) -> None:
    """The user sets a generic cap, up or down, within the outer bound. An open AI proposal for
    the key is superseded: it was made against the old value."""
    if key not in CAP_KEYS:
        raise LookupError(f"unknown cap {key}")
    current = current_caps(repo, settings)[key]
    _supersede_open(repo, key, "user")
    repo.insert_cap_change(key, current, clamp_cap(key, value, outer_bounds(settings)),
                           "applied", "user", reason)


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
    # B8 (a later tightening must not be undone by approving an older loosening) needs no check
    # here: apply_proposals supersedes the open pending row before inserting any row for the key,
    # so a pending row with a later applied change is never open.
    current = effective_cap(current_caps(repo, settings), key)
    value = clamp_cap(key, row["new_value"], outer_bounds(settings))  # outer bound may have moved
    cid = repo.insert_cap_change(key, current, value, "approved", "user",
                                 f"approved change {change_id}", ref_change_id=change_id)
    return _row(repo, cid)
