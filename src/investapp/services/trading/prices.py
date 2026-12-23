"""Prices for the checkpoint: fetched by the app itself, uncached, with the time of the last trade."""

import threading
import time
from datetime import UTC, date, datetime, timedelta

from investapp.config import get_settings
from investapp.services import share_splits
from investapp.services.fx import FxService, normalize_currency
from investapp.services.portfolio import _normalize_money
from investapp.services.providers import YahooQuoteProvider
from investapp.services.trading.checkpoint import Price
from investapp.services.trading.payouts import Payout
from investapp.services.true_returns import Closes
from investapp.services.true_returns import _fetch as _fetch_closes
from investapp.storage import AppRepository

_CLOSE_WINDOW = timedelta(days=10)
_PAYOUT_CACHE_S = 3 * 3600
_HISTORY = timedelta(days=400)
_payouts: dict[str, tuple[float, str, list[Payout]]] = {}  # symbol -> (good until, since, found)
_payouts_lock = threading.Lock()
_splits_checked: dict[str, date] = {}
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

    def payouts(self, symbol: str, since: str, force: bool = False) -> list[Payout]:
        """Dividends and splits since that day, oldest first; empty when Yahoo gave no answer."""
        if get_settings().market_provider == "demo":
            return []
        with _payouts_lock:
            until, start, found = _payouts.get(symbol, (0.0, "", []))
        if not force and time.monotonic() < until and start <= since:
            return found
        raw = YahooQuoteProvider().fetch_payouts(symbol, since)
        if raw is None:
            return []
        out = [Payout(symbol, "split", at, day, ratio) for at, day, ratio in raw["splits"]]
        for at, day, amount in raw["dividends"]:
            for later, _, ratio in raw["splits"]:
                amount *= ratio if later > at else 1  # per share as it was on that day
            money, currency = _normalize_money(amount, raw["currency"])
            out.append(Payout(symbol, "dividend", at, day, money, normalize_currency(currency) or ""))
        out.sort(key=lambda p: p.at)
        with _payouts_lock:
            _payouts[symbol] = (time.monotonic() + _PAYOUT_CACHE_S, since, out)
        return out

    def closes(self, symbol: str, since: date) -> Closes:
        """Daily closes with dividends reinvested, in major units. Works for exchange rates too."""
        if get_settings().market_provider == "demo":
            return Closes([], [])
        return _fetch_closes(symbol, since)

    def stored_closes(self, symbol: str, since: date) -> Closes:
        """The same from the app's own record, without dividends."""
        rows = [r for r in self._repo.get_price_history(symbol, since.isoformat(), datetime.now(UTC).date().isoformat())
                if r.price]
        money = [_normalize_money(r.price, r.price_currency) for r in rows]
        return Closes([date.fromisoformat(r.recorded_at[:10]) for r in rows], [m[0] for m in money],
                      normalize_currency(money[-1][1]) if money else None)

    def fill_history(self, symbols: set[str]) -> None:
        """Store a year of daily closes for assets that have none, and once a day replace those from
        before a share split: the odd-price check and the AI's review compare with them."""
        if get_settings().market_provider == "demo":
            return
        today = datetime.now(UTC).date()
        for symbol in sorted(symbols):
            rows = self._repo.get_price_history(symbol, (today - _HISTORY).isoformat(),
                                                (today - timedelta(days=1)).isoformat())
            if rows and rows[0].recorded_at[:10] <= (today - timedelta(days=360)).isoformat() \
                    and rows[-1].recorded_at[:10] >= (today - timedelta(days=5)).isoformat():
                continue
            self._repo.bulk_save_price_snapshots([
                r for r in YahooQuoteProvider().fetch_historical_prices(
                    symbol, (today - _HISTORY).isoformat(), today.isoformat())
                if r["recorded_at"] < today.isoformat()])
        for symbol in sorted(s for s in symbols if _splits_checked.get(s) != today):
            share_splits.fix_prices(self._repo, symbol)
            _splits_checked[symbol] = today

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
