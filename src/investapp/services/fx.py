"""FX rates into the profile's base currency, cached in SQLite.

Rates come from Yahoo pair symbols (``USDEUR=X`` = EUR per 1 USD). A failed
fetch never blocks callers: the last stored rate of any age is used, and a
currency with no rate at all is omitted so the caller can list it as
unconverted instead of mixing currencies.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta

from investapp.services.providers import (
    QuoteProvider,
    YahooBatchedQuoteProvider,
    YahooQuoteProvider,
)
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

# Rates are fetched inside request handlers. After a failed fetch we stop retrying for a while
# (each retry costs cookie + crumb + quote calls with long timeouts) and serve stored rates.
_FAILURE_COOLDOWN_S = 15 * 60
_state_lock = threading.Lock()
_last_failed_at: float | None = None
# Shared so Yahoo cookie/crumb auth is not redone on every request.
_shared_provider: QuoteProvider | None = None
# Days of history fetched before a purchase date: covers weekends and holiday runs.
_HISTORY_WINDOW_DAYS = 10


def _cooling_down() -> bool:
    with _state_lock:
        return _last_failed_at is not None and time.monotonic() - _last_failed_at < _FAILURE_COOLDOWN_S


def cooling_down() -> bool:
    """True while fetches are paused after a network failure."""
    return _cooling_down()


def _mark_failed() -> None:
    global _last_failed_at
    with _state_lock:
        _last_failed_at = time.monotonic()


# Yahoo quotes some exchanges in a minor unit (LSE pence "GBp"/"GBX", JSE cents "ZAc", TASE
# agorot "ILA"). Portfolio math sums prices across holdings as if they were all in the same
# major unit, so a minor-unit price left unconverted inflates cost basis / value / P&L for that
# holding by 100x. Keys are case-sensitive on purpose: "ZAc" is cents, "ZAC" is not a currency.
MINOR_UNIT_CURRENCIES = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


def normalize_money(price: float | None, currency: str | None) -> tuple[float | None, str | None]:
    if price is not None and currency in MINOR_UNIT_CURRENCIES:
        return price / 100, MINOR_UNIT_CURRENCIES[currency]
    return price, currency


def normalize_currency(code: str | None) -> str | None:
    """Uppercase an ISO code; empty/None -> None. Minor units (GBp, GBX, ZAc, ILA) are handled
    earlier by normalize_money."""
    code = (code or "").strip().upper()
    return code or None


class FxService:
    def __init__(
        self,
        repo: AppRepository,
        provider: QuoteProvider | None = None,
        max_age_hours: int = 24,
    ) -> None:
        self._repo = repo
        self._provider = provider
        self._max_age = timedelta(hours=max_age_hours)

    def rates_to(self, base: str, currencies: set[str]) -> dict[str, float]:
        """Return {currency: multiplier into base}; base -> 1.0; no rate -> omitted."""
        result = {c: 1.0 for c in currencies if c == base}
        pair_of = {f"{c}{base}=X": c for c in currencies if c != base}
        if not pair_of:
            return result

        stored = self._repo.get_fx_rates(list(pair_of))
        cutoff = datetime.now(UTC) - self._max_age
        refresh = [
            pair for pair in pair_of
            if pair not in stored or datetime.fromisoformat(stored[pair][1]) < cutoff
        ]
        if refresh:
            fetched = self._fetch_rates(refresh)
            if fetched:
                self._repo.upsert_fx_rates(fetched)
                stored = self._repo.get_fx_rates(list(pair_of))

        for pair, currency in pair_of.items():
            if pair in stored:
                result[currency] = stored[pair][0]
        return result

    def rate_on(self, currency: str, base: str, day: date) -> float | None:
        """Close of the <currency><base>=X pair on ``day`` or the nearest earlier trading day.

        Same convention as rates_to (base per 1 unit of currency); base -> 1.0. None when the
        rate is unavailable or the FX cooldown is active, so callers store nothing and retry.
        Only a raised fetch starts the cooldown: no bar for one pair/date says nothing about the
        network, and pausing on it would also stall live rates for everyone.
        """
        if currency == base:
            return 1.0
        if _cooling_down():
            return None
        pair = f"{currency}{base}=X"
        start = (day - timedelta(days=_HISTORY_WINDOW_DAYS)).isoformat()
        try:
            rows = self._fetch_history(pair, start, day.isoformat())
        except Exception:
            logger.warning("FX history fetch raised for %s; retrying in %d min",
                           pair, _FAILURE_COOLDOWN_S // 60, exc_info=True)
            _mark_failed()
            return None
        # Bars are labelled with their London date, so "on or before" never picks the next day.
        closes = sorted(
            (r["recorded_at"], r["price"])
            for r in rows
            if r.get("price") and r["price"] > 0 and r.get("recorded_at", "") <= day.isoformat()
        )
        if not closes:
            logger.warning("No FX close for %s on or before %s", pair, day)
            return None
        return float(closes[-1][1])

    def _fetch_history(self, pair: str, start: str, end: str) -> list[dict]:
        """Network call for historical closes (stubbed suite-wide in tests)."""
        return YahooQuoteProvider().fetch_historical_prices(pair, start, end, raise_errors=True)

    def _fetch_rates(self, pairs: list[str]) -> dict[str, float]:
        """The only network call. Returns {} on failure so callers fall back to stale rates."""
        global _shared_provider
        if _cooling_down():
            return {}
        with _state_lock:
            provider = self._provider
            if provider is None:
                if _shared_provider is None:
                    _shared_provider = YahooBatchedQuoteProvider()
                provider = _shared_provider
        try:
            quotes = provider.fetch_quotes(pairs)
        except Exception:
            logger.warning("FX fetch raised for %s", pairs, exc_info=True)
            quotes = {}
        rates = {
            pair: q.latest_price
            for pair, q in quotes.items()
            if q.latest_price and q.latest_price > 0
        }
        if not rates:
            logger.warning("FX fetch returned no usable rates for %s; retrying in %d min",
                           pairs, _FAILURE_COOLDOWN_S // 60)
            _mark_failed()
        return rates
