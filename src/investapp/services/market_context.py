"""Market context for the portfolio assessment: public data only, no network of its own.

Macro comes from an injectable MacroService (its own 1h cache does any fetching);
regional returns come from stored benchmark price history; regional valuations are
the median trailing P/E of catalog stocks tagged with the region, from stored
fundamentals.
"""
from datetime import date, timedelta
from statistics import median

from investapp.catalog import load_catalog
from investapp.services.analysis.base import _BENCHMARKS, DEFAULT_BENCHMARK
from investapp.storage import AppRepository

_GLOBAL = "Global"  # DEFAULT_BENCHMARK covers everything not tagged with a mapped region
_REGIONS: list[tuple[str, str]] = [*_BENCHMARKS, (_GLOBAL, DEFAULT_BENCHMARK)]
_HISTORY_DAYS = 400
# A base price further than this before the target date means history is too thin.
_BASE_TOLERANCE_DAYS = 10


def _return_pct(history: list, today: date, days: int) -> float | None:
    """Percent return from the last snapshot on/before today-days to the latest one."""
    if not history:
        return None
    target = today - timedelta(days=days)
    base = None
    for snap in history:  # ascending by date
        if date.fromisoformat(snap.recorded_at[:10]) <= target:
            base = snap
    if base is None or base.price <= 0:
        return None
    if (target - date.fromisoformat(base.recorded_at[:10])).days > _BASE_TOLERANCE_DAYS:
        return None
    return round((history[-1].price / base.price - 1) * 100, 2)


def _macro_items(macro) -> list[dict]:
    try:
        if macro is None:
            from investapp.services.macro import MacroService
            macro = MacroService()
        return [
            {"name": p.name, "value": p.value, "unit": p.unit, "as_of": p.date}
            for p in macro.get_context()
        ]
    except Exception:
        return []  # macro is optional context; never block an assessment on it


def build(repo: AppRepository, macro=None) -> dict:
    today = date.today()
    benchmarks = sorted({sym for _, sym in _REGIONS})
    history = repo.get_price_history_bulk(
        benchmarks, (today - timedelta(days=_HISTORY_DAYS)).isoformat(), today.isoformat())
    regions = {
        region: {
            "benchmark": sym,
            "return_3m": _return_pct(history.get(sym, []), today, 91),
            "return_12m": _return_pct(history.get(sym, []), today, 365),
        }
        for region, sym in _REGIONS
    }

    stocks = [a for a in load_catalog() if a.asset_type == "stock"]
    fundamentals = repo.get_fundamentals([a.symbol for a in stocks])
    valuations: dict[str, dict] = {}
    for region, _ in _REGIONS:
        pes = []
        for a in stocks:
            if region in a.regions and a.symbol in fundamentals:
                pe = fundamentals[a.symbol].metrics.get("pe_trailing")
                if pe is not None and pe > 0:
                    pes.append(pe)
        # No sample count: a bare number (e.g. 412) could equal a holding amount and trip the
        # privacy backstop, blocking the assessment.
        valuations[region] = {"median_pe": round(median(pes), 2) if pes else None}

    return {"macro": _macro_items(macro), "regions": regions, "valuations": valuations}
