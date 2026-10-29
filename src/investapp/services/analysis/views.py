"""AI views on recommendation cards, attached at read time from the decision log.

Nothing here calls the AI or writes anything: ranking stays cheap and snapshots stay free of
AI output (a stored view would go stale and could outlive its 30-day window).
"""
import logging
from datetime import datetime, timedelta, timezone

from investapp.models import AnalystView, BlendedView, Recommendation
from investapp.services.analysis.lookthrough import LookThroughAnalyst
from investapp.services.analysis.personas import DEEP_VALUE, GARP, QUALITY
from investapp.services.analysis.segment_report import SizingContext, with_stored_prices
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)
MAX_AGE = timedelta(days=30)
_ANALYST_SOURCES = (QUALITY.name, DEEP_VALUE.name, GARP.name, LookThroughAnalyst.name)


def _fresh(created_at: str, now: datetime) -> bool:
    try:
        when = datetime.fromisoformat(created_at)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return now - when <= MAX_AGE


def attach_ai_views(repo: AppRepository, recommendations: list[Recommendation]) -> None:
    """Set `ai_view` (and `ai_sizing`) in place on cards with a blend younger than 30 days."""
    symbols = list(dict.fromkeys(r.candidate.symbol for r in recommendations))
    if not symbols:
        return
    now = datetime.now(timezone.utc)
    blends = {k.upper(): d for k, d in repo.latest_decisions(symbols, source="blend").items()
              if d["rating"] and _fresh(d["created_at"], now)}
    if not blends:
        return
    # The blend row keeps only a joined thesis, so the per-analyst views come from their own
    # rows (the newest per analyst; a cache hit can make one older than the blend).
    per_source = {s: {k.upper(): d for k, d in repo.latest_decisions(symbols, source=s).items()}
                  for s in _ANALYST_SOURCES}

    views: dict[str, BlendedView] = {}
    for sym, row in blends.items():
        analysts = []
        for source in _ANALYST_SOURCES:
            d = per_source[source].get(sym)
            if d is None:
                continue
            analysts.append(AnalystView(
                analyst=source, symbol=sym, as_of=d["created_at"][:10], conviction=d["conviction"],
                abstained=d["conviction"] is None, thesis=d["thesis"],
                horizon_days=d["horizon_days"] or row["horizon_days"] or 0,
                data_gaps=d["data_gaps"], model=d["model"], cost_usd=d["cost_usd"] or 0.0,
                cache_key=d["cache_key"]))
        views[sym] = BlendedView(
            symbol=sym, as_of=row["created_at"][:10], rating=row["rating"],
            conviction=row["conviction"], horizon_days=row["horizon_days"],
            views=analysts, data_gaps=row["data_gaps"])

    try:
        ctx: SizingContext | None = SizingContext(repo, list(views))
    except Exception:  # optional extra: never break the card list over a portfolio/FX failure
        logger.exception("sizing context failed; cards have no ai_sizing")
        ctx = None
    # Sizing needs a price for unheld assets; a snapshot card may not carry one. The priced copy
    # is used for sizing only, so the card's own candidate is left as stored.
    assets = with_stored_prices(repo, {r.candidate.symbol.upper(): r.candidate
                                       for r in recommendations
                                       if r.candidate.symbol.upper() in views})
    for rec in recommendations:
        view = views.get(rec.candidate.symbol.upper())
        if view is None:
            continue
        rec.ai_view = view
        asset = assets.get(rec.candidate.symbol.upper(), rec.candidate)
        rec.ai_sizing = ctx.suggest(view, asset) if ctx else None
