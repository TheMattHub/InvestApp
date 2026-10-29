"""FX rates into the profile's base currency, cached in SQLite.

Rates come from Yahoo pair symbols (``USDEUR=X`` = EUR per 1 USD). A failed
fetch never blocks callers: the last stored rate of any age is used, and a
currency with no rate at all is omitted so the caller can list it as
unconverted instead of mixing currencies.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from investapp.services.providers import QuoteProvider, YahooBatchedQuoteProvider
from investapp.storage import AppRepository


def normalize_currency(code: str | None) -> str | None:
    """Uppercase an ISO code; empty/None -> None. Pence (GBp/GBX) is handled
    earlier by portfolio._normalize_money."""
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

    def _fetch_rates(self, pairs: list[str]) -> dict[str, float]:
        """The only network call. Returns {} on failure so callers fall back to stale rates."""
        if self._provider is None:
            self._provider = YahooBatchedQuoteProvider()
        try:
            quotes = self._provider.fetch_quotes(pairs)
        except Exception:
            return {}
        return {
            pair: q.latest_price
            for pair, q in quotes.items()
            if q.latest_price and q.latest_price > 0
        }
