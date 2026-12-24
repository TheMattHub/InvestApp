"""Price-history endpoint backing the in-app trend chart modal.

Returns daily-close points for a symbol over a chosen horizon.
Supported keys: 1g (1 day/week view), 5g (5 days), 1m, 3m, 6m, 1a, 3a, 5a, ytd, max.
Also accepts legacy aliases: 1y (= 1a), 5y (= 5a).

For the 'max' horizon, Yahoo is asked for all available history going back to
2000-01-01; Yahoo returns whatever it actually has (typically 10-25 years
depending on the asset).

Reads from the local `asset_price_snapshots` table first; when the oldest stored
point does not reach the start of the requested range, lazily backfills via Yahoo's
chart API and re-queries. Cooldown is per symbol+horizon to allow independent
backfills across different time ranges."""
from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Query

from investapp.models import AssetPriceSnapshot, TypedPrice
from investapp.services import bonds, listings
from investapp.services.providers import YahooQuoteProvider
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/prices", tags=["prices"])

# Module-level dependencies — overridable in tests via monkeypatch.
_repository = AppRepository()
_yahoo = YahooQuoteProvider()

# Cooldown keyed by "symbol:horizon_key" — each horizon is evaluated independently.
# Reset on process restart; no persistence needed.
_BACKFILL_COOLDOWN: dict[str, datetime] = {}
_COOLDOWN_SECONDS = 3600

# Intraday horizons — served from Yahoo live (hourly bars), not stored in DB.
_INTRADAY_HORIZONS = {"1d", "5d"}

# Fixed-length horizons (calendar days). ytd and max are computed dynamically.
_HORIZON_DAYS: dict[str, int] = {
    "1m":  30,
    "3m":  90,
    "6m":  180,
    "1a":  365,
    "1y":  365,    # legacy alias
    "3a":  1095,
    "5a":  1825,
    "5y":  1825,   # legacy alias
}

_DYNAMIC_HORIZONS = {"ytd", "max"}
_ALL_VALID_HORIZONS = _INTRADAY_HORIZONS | set(_HORIZON_DAYS) | _DYNAMIC_HORIZONS

def _today() -> date:
    return datetime.now(UTC).date()


def _resolve_horizon(horizon_key: str, today: date) -> tuple[str, str]:
    """Return (start_date ISO, fetch_start_date ISO).

    Both values are identical for all horizons. For 'max', Yahoo is asked
    to go back to 2000-01-01 and will return whatever history it actually has.
    """
    if horizon_key in _HORIZON_DAYS:
        start = (today - timedelta(days=_HORIZON_DAYS[horizon_key])).isoformat()
        return start, start
    if horizon_key == "ytd":
        start = date(today.year, 1, 1).isoformat()
        return start, start
    if horizon_key == "max":
        start = "2000-01-01"
        return start, start
    raise ValueError(f"Unknown horizon: {horizon_key}")


def _should_backfill(
    *,
    stored: list,
    start_date: str,
    now: datetime,
    symbol: str,
    horizon_key: str,
) -> bool:
    """Return True if Yahoo should be queried to extend stored history.

    Decision: does the oldest stored point reach back to the requested start_date?
    If not, we're missing history at the front of the range and need a backfill.
    Cooldown is per symbol+horizon so each horizon is independently eligible.
    """
    cooldown_key = f"{symbol}:{horizon_key}"
    last_attempt = _BACKFILL_COOLDOWN.get(cooldown_key)
    if last_attempt and (now - last_attempt).total_seconds() < _COOLDOWN_SECONDS:
        return False

    if not stored:
        return True

    # Allow 10 calendar days of wiggle room for weekends/holidays at the range boundary.
    oldest = stored[0].recorded_at[:10]
    try:
        coverage_threshold = (date.fromisoformat(start_date) + timedelta(days=10)).isoformat()
    except ValueError:
        return False
    return oldest > coverage_threshold


def daily_history(symbol: str, horizon_key: str) -> list[AssetPriceSnapshot]:
    """Stored daily closes for a horizon, first asking Yahoo for the missing front of the range."""
    today = _today()
    start_date, fetch_start = _resolve_horizon(horizon_key, today)
    end_date = today.isoformat()

    stored = _repository.get_price_history(symbol, start_date, end_date)
    now = datetime.now(UTC)

    if _should_backfill(
        stored=stored,
        start_date=start_date,
        now=now,
        symbol=symbol,
        horizon_key=horizon_key,
    ):
        cooldown_key = f"{symbol}:{horizon_key}"
        _BACKFILL_COOLDOWN[cooldown_key] = now
        try:
            fetched = _yahoo.fetch_historical_prices(symbol, fetch_start, end_date)
        except Exception:
            fetched = []
        if fetched:
            _repository.bulk_save_price_snapshots(fetched)
            stored = _repository.get_price_history(symbol, start_date, end_date)
    return stored


def ensure_price(symbol: str) -> None:
    """Called when a holding is saved: fetch its recent closes if no price is stored, so its value
    is right at once instead of standing at cost until the next refresh. Never raises."""
    try:
        if _repository.get_latest_price_snapshot(symbol) is None:
            daily_history(symbol, "1m")
    except Exception:
        logger.warning("No first price for %s; the next refresh will retry", symbol, exc_info=True)


@router.put("/{symbol}", status_code=204)
def type_price(symbol: str, typed: TypedPrice) -> None:
    """Store the price of a single bond as the person read it, in percent."""
    symbol = symbol.upper()
    held = next((e for e in _repository.get_watchlist() if e.symbol.upper() == symbol), None)
    meta = _repository.get_holding_metadata(held.entry_id) if held else None
    if not bonds.in_percent(symbol, meta.asset_type if meta else ""):
        raise HTTPException(status_code=422, detail="Only the price of a single bond is typed in by hand.")
    day = typed.day or _today()
    if day > _today() + timedelta(days=1):  # the person's evening can be tomorrow in UTC terms
        raise HTTPException(status_code=422, detail="The date is in the future.")
    known = listings.get(symbol) or {}
    bonds.save_price(_repository, symbol, typed.price, day,
                     (held.price_currency if held else None) or known.get("currency") or "EUR")


@router.get("/{symbol}")
def get_prices(
    symbol: str,
    horizon: str = Query("6m", description="Time horizon: 1g, 5g, 1m, 3m, 6m, 1a, 3a, 5a, ytd, max"),
) -> dict:
    """Return daily-close price history for a symbol over the requested horizon.

    Synchronous `def` route — Starlette runs it on the threadpool so the
    blocking httpx call inside `fetch_historical_prices` does not stall the
    event loop.
    """
    horizon_key = horizon.lower()
    if horizon_key not in _ALL_VALID_HORIZONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid horizon '{horizon}'. Must be one of: {', '.join(sorted(_ALL_VALID_HORIZONS))}",
        )

    # Intraday horizons (1d, 5d) — hourly bars fetched live from Yahoo, not stored.
    percent = bonds.in_percent(symbol)
    if percent and horizon_key in _INTRADAY_HORIZONS:
        raise HTTPException(status_code=404, detail="A bond has only the prices you type in.")
    if horizon_key in _INTRADAY_HORIZONS:
        try:
            intraday = _yahoo.fetch_intraday_prices(symbol, horizon_key)
        except Exception as exc:
            logger.error("intraday fetch failed for %s [%s]: %s", symbol, horizon_key, exc)
            intraday = []
        if not intraday:
            raise HTTPException(status_code=404, detail=f"No intraday data for symbol '{symbol}'")
        first_price = intraday[0]["price"]
        last_price = intraday[-1]["price"]
        change_percent = ((last_price - first_price) / first_price * 100) if first_price else 0.0
        return {
            "symbol": symbol,
            "currency": intraday[-1].get("currency", "USD"),
            "horizon": horizon_key,
            "points": [{"date": p["date"], "price": p["price"]} for p in intraday],
            "first_price": first_price,
            "last_price": last_price,
            "change_percent": change_percent,
        }

    stored = daily_history(symbol, horizon_key)

    if not stored:
        raise HTTPException(status_code=404, detail=f"No price history for symbol '{symbol}'")

    points = [
        {"date": snap.recorded_at[:10], "price": round(float(snap.price) * 100, 6) if percent else float(snap.price)}
        for snap in stored
        if snap.price is not None
    ]
    if not points:
        raise HTTPException(status_code=404, detail=f"No usable price points for symbol '{symbol}'")

    first_price = points[0]["price"]
    last_price = points[-1]["price"]
    change_percent = ((last_price - first_price) / first_price * 100) if first_price else 0.0
    currency = "%" if percent else stored[-1].price_currency or "USD"

    return {
        "symbol": symbol,
        "currency": currency,
        "horizon": horizon_key,
        "points": points,
        "first_price": first_price,
        "last_price": last_price,
        "change_percent": change_percent,
    }
