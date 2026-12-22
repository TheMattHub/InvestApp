"""Prices for the checkpoint: fetched by the app itself, uncached, with the time of the last trade."""

from datetime import UTC, date, datetime, timedelta

from investapp.config import get_settings
from investapp.services.fx import FxService, normalize_currency
from investapp.services.portfolio import _normalize_money
from investapp.services.providers import YahooQuoteProvider
from investapp.services.trading.checkpoint import Price
from investapp.storage import AppRepository

_CLOSE_WINDOW = timedelta(days=10)
_MAX_RATE_AGE = timedelta(days=4)  # FxService falls back to old rates; over a weekend that is fine


class Market:
    def __init__(self, repo: AppRepository) -> None:
        self._repo = repo

    def quotes(self, symbols: set[str]) -> dict[str, Price]:
        """Live prices in major units (pounds, not pence). A symbol without a dated price is left out.
        Each is also stored, so that the pages can value what was just bought."""
        if not symbols or get_settings().market_provider == "demo":
            return {}
        out: dict[str, Price] = {}
        for symbol, quote in YahooQuoteProvider().fetch_quotes(sorted(symbols)).items():
            price, currency = _normalize_money(quote.latest_price, quote.price_currency)
            if price and quote.quoted_at:
                out[symbol] = Price(price, normalize_currency(currency) or "",
                                    datetime.fromtimestamp(quote.quoted_at, UTC))
                self._repo.save_price_snapshot(
                    symbol, quote.latest_price, quote.price_currency, quote.price_change_percent, quote.source)
        return out

    def last_close(self, symbol: str, today: date) -> float | None:
        """The newest stored price from before today: today's could come from the same bad quote."""
        rows = self._repo.get_price_history(
            symbol, (today - _CLOSE_WINDOW).isoformat(), (today - timedelta(days=1)).isoformat()
        )
        prices = [r for r in rows if r.price]
        return _normalize_money(prices[-1].price, prices[-1].price_currency)[0] if prices else None

    def stored(self, symbols: set[str]) -> dict[str, tuple[float, str]]:
        """Last known prices for display. Never used for a decision."""
        out = {}
        for symbol in symbols:
            snapshot = self._repo.get_latest_price_snapshot(symbol)
            if snapshot:
                price, currency = _normalize_money(snapshot.price, snapshot.price_currency)
                if price and currency:
                    out[symbol] = (price, normalize_currency(currency) or "")
        return out

    def rates(self, to: str, currencies: set[str]) -> dict[str, float]:
        rates = FxService(self._repo).rates_to(to, currencies)
        stored = self._repo.get_fx_rates([f"{c}{to}=X" for c in currencies if c != to])
        cutoff = datetime.now(UTC) - _MAX_RATE_AGE
        fresh = {pair for pair, (_, at) in stored.items() if datetime.fromisoformat(at) >= cutoff}
        return {c: r for c, r in rates.items() if c == to or f"{c}{to}=X" in fresh}
