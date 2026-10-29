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
from typing import Protocol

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


class HistoryProvider(Protocol):
    def fetch_historical_prices(
        self, symbol: str, start_date: str, end_date: str, *, exchange_dates: bool = False
    ) -> list[dict]: ...


def _cooling_down() -> bool:
    with _state_lock:
        return _last_failed_at is not None and time.monotonic() - _last_failed_at < _FAILURE_COOLDOWN_S


def _mark_failed() -> None:
    global _last_failed_at
    with _state_lock:
        _last_failed_at = time.monotonic()


def normalize_currency(code: str | None) -> str | None:
    """Uppercase an ISO code; empty/None -> None. Minor units (GBp, GBX, ZAc, ILA) are handled
    earlier by portfolio._normalize_money."""
    code = (code or "").strip().upper()
    return code or None


class FxService:
    def __init__(
        self,
        repo: AppRepository,
        provider: QuoteProvider | None = None,
        max_age_hours: int = 24,
        history_provider: HistoryProvider | None = None,
    ) -> None:
        self._repo = repo
        self._provider = provider
        self._history_provider = history_provider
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
            logger.warning("FX history fetch raised for %s", pair, exc_info=True)
            rows = []
        # Bars are labelled with their London date, so "on or before" never picks the next day.
        closes = sorted(
            (r["recorded_at"], r["price"])
            for r in rows
            if r.get("price") and r["price"] > 0 and r.get("recorded_at", "") <= day.isoformat()
        )
        if not closes:
            logger.warning("No FX close for %s on or before %s; retrying in %d min",
                           pair, day, _FAILURE_COOLDOWN_S // 60)
            _mark_failed()
            return None
        return float(closes[-1][1])

    def _fetch_history(self, pair: str, start: str, end: str) -> list[dict]:
        """Network call for historical closes (stubbed suite-wide in tests)."""
        provider = self._history_provider or YahooQuoteProvider()
        return provider.fetch_historical_prices(pair, start, end, exchange_dates=True)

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
