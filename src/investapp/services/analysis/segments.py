"""Segment shortlists: which symbols a pinned market segment sends to the analysts."""
import json

from investapp import catalog
from investapp.models import AssetCandidate, Segment
from investapp.services.ai_privacy import held_symbols
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

_INDEX_LIMIT = 10_000  # larger than any index in the catalog


def pinned_segments(repo: AppRepository) -> list[Segment]:
    """Segments from the `ai_pinned_segments` setting. Invalid JSON gives []; an invalid or
    empty entry is skipped (an empty segment would silently mean "the whole market")."""
    raw = AppSettingsService(repo).get("ai_pinned_segments")
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    out: list[Segment] = []
    for item in items:
        try:
            seg = Segment.model_validate(item)
        except ValueError:
            continue
        if any(seg.model_dump().values()):
            out.append(seg)
    return out


def _matches(c: AssetCandidate, seg: Segment, index_symbols: set[str] | None) -> bool:
    if seg.asset_type and seg.asset_type not in {c.asset_type, *c.asset_categories}:
        return False
    if seg.sector and seg.sector not in c.sectors:
        return False
    if seg.region and seg.region not in c.regions:
        return False
    if index_symbols is not None and c.symbol.upper() not in index_symbols:
        return False
    return True


def shortlist(repo: AppRepository, segment: Segment, n: int) -> list[str]:
    """Top-`n` matching symbols of the latest recommendation snapshot, plus every held symbol
    in the segment (even outside the top n), de-duplicated, in rank order (held symbols that
    the snapshot does not rank come last)."""
    index_symbols: set[str] | None = None
    if segment.index:
        rows = repo.search_catalog("", index_code=segment.index, limit=_INDEX_LIMIT,
                                   verified_only=False)
        index_symbols = {r["symbol"].upper() for r in rows}
    held = held_symbols(repo)
    snapshot = repo.get_latest_snapshot()
    out: list[str] = []
    seen: set[str] = set()
    taken = 0
    for rec in snapshot.recommendations if snapshot else []:
        c = rec.candidate
        key = c.symbol.upper()
        if key in seen or not _matches(c, segment, index_symbols):
            continue
        if taken < n:
            taken += 1
        elif key not in held:
            continue
        out.append(c.symbol)
        seen.add(key)
    # Held symbols the snapshot does not rank: match them through the catalog tags.
    for c in catalog.load_catalog():
        key = c.symbol.upper()
        if key in held and key not in seen and _matches(c, segment, index_symbols):
            out.append(c.symbol)
            seen.add(key)
    return out
