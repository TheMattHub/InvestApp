"""Conviction blend: combine analyst views into one rating and log it.

`price_info` (used by `record_blend`) is a plain dict:
    {"price": float | None, "currency": str | None,
     "benchmark": str, "benchmark_price": float | None}
`benchmark` is required. `price_info_for` builds it from stored price snapshots.
"""
import hashlib
import statistics
from datetime import datetime, timedelta, timezone

from investapp.models import AnalystView, BlendedView
from investapp.services.analysis.base import benchmark_for
from investapp.storage import AppRepository

# An unchanged view is logged again once its latest row is this old, so it stays inside the
# 30-day window that cards show (views.MAX_AGE) and can be settled against a newer price.
REINSERT_AFTER = timedelta(days=7)


def rating_for(c: float) -> str:
    """Global Constraints thresholds: lower edges are inclusive for Buy/Overweight and
    exclusive for Hold/Underweight (c = -0.15 is Underweight, c = -0.5 is Sell)."""
    if c >= 0.5:
        return "Buy"
    if c >= 0.15:
        return "Overweight"
    if c > -0.15:
        return "Hold"
    if c > -0.5:
        return "Underweight"
    return "Sell"


def blend(symbol: str, views: list[AnalystView], as_of: str) -> BlendedView:
    active = [v for v in views if not v.abstained and v.conviction is not None]
    gaps = sorted({g for v in views for g in v.data_gaps})
    if not active:
        return BlendedView(symbol=symbol, as_of=as_of, views=views, data_gaps=gaps)
    conviction = sum(v.conviction for v in active) / len(active)
    return BlendedView(
        symbol=symbol, as_of=as_of, rating=rating_for(conviction), conviction=conviction,
        horizon_days=int(statistics.median(v.horizon_days for v in active)),
        views=views, data_gaps=gaps,
    )


def price_info_for(repo: AppRepository, symbol: str, regions: list[str]) -> dict:
    """Latest stored price of the asset and of its regional benchmark (None when unknown)."""
    benchmark = benchmark_for(regions)
    own = repo.get_latest_price_snapshot(symbol)
    bench = repo.get_latest_price_snapshot(benchmark)
    return {
        "price": own.price if own else None,
        "currency": own.price_currency if own else None,
        "benchmark": benchmark,
        "benchmark_price": bench.price if bench else None,
    }


def blend_cache_key(blended: BlendedView) -> str:
    """Identifies the blend by its inputs, so an unchanged re-run is recognisable."""
    parts = sorted(
        f"{v.analyst}|{v.cache_key or ''}|{'abstain' if v.abstained else round(v.conviction or 0, 4)}"
        for v in blended.views
    )
    return hashlib.sha256("\n".join([blended.symbol, *parts]).encode()).hexdigest()


def should_record(repo: AppRepository, symbol: str, source: str, cache_key: str) -> bool:
    """Whether a decision with `cache_key` is worth a new row. Only the symbol's latest row for
    `source` counts: an older identical row must not hide a change back (A -> B -> A)."""
    latest = repo.latest_decisions([symbol], source=source).get(symbol)
    if latest is None or latest["cache_key"] != cache_key:
        return True
    try:
        when = datetime.fromisoformat(latest["created_at"])
    except (TypeError, ValueError):
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when > REINSERT_AFTER


def record_blend(repo: AppRepository, blended: BlendedView, price_info: dict) -> int | None:
    """Append a source="blend" decision. Returns its id, or None when nothing was written:
    every analyst abstained (nothing to settle later) or the latest blend is identical and
    recent (see `should_record`). Cost is 0: the analyst rows already carry the spend."""
    if blended.rating is None:
        return None
    key = blend_cache_key(blended)
    if not should_record(repo, blended.symbol, "blend", key):
        return None
    return repo.insert_ai_decision({
        "symbol": blended.symbol, "source": "blend", "rating": blended.rating,
        "conviction": blended.conviction, "horizon_days": blended.horizon_days,
        "thesis": " | ".join(f"{v.analyst}: {v.thesis}" for v in blended.views if not v.abstained),
        "price_at_decision": price_info.get("price"),
        "price_currency": price_info.get("currency"),
        "benchmark": price_info["benchmark"],
        "benchmark_price": price_info.get("benchmark_price"),
        "cache_key": key, "data_gaps": blended.data_gaps, "cost_usd": 0.0,
    })
