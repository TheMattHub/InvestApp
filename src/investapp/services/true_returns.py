"""What the recorded trades really earned, and what a world index would have earned instead.

The return is money-weighted: the yearly rate that turns every buy, sale, dividend and fee, on
its own day, into today's value. The comparison puts the same money into a world ETF on the same
days and takes the same sales and dividends out of it, so timing cannot flatter either side.
"""
from __future__ import annotations

import threading
import time
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from investapp.models import DividendYear, Transaction, TrueReturns
from investapp.services import share_splits
from investapp.services.analysis.base import DEFAULT_BENCHMARK
from investapp.services.fx import normalize_currency, normalize_money
from investapp.services.portfolio import PortfolioService
from investapp.services.providers import YahooQuoteProvider
from investapp.services.transactions import TransactionService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

_YEAR = 365.0
_MAX_GAP = timedelta(days=10)  # weekends and holiday runs
_CACHE_S, _RETRY_S = 6 * 3600, 15 * 60
_cache: dict[tuple[str, str, str], tuple[float, Closes]] = {}
_cache_lock = threading.Lock()


@dataclass(frozen=True)
class Closes:
    """Daily closes of one symbol, oldest first."""

    days: list[date]
    prices: list[float]
    currency: str | None = None

    def on(self, day: date) -> float | None:
        """The close on that day, or on the last trading day shortly before it."""
        i = bisect_right(self.days, day) - 1
        return self.prices[i] if i >= 0 and day - self.days[i] <= _MAX_GAP else None


def _fetch(symbol: str, start: date) -> Closes:
    """Dividend-adjusted closes since ``start``, kept in memory; empty when Yahoo has none."""
    today = datetime.now(UTC).date()
    key = (symbol, start.isoformat(), today.isoformat())
    with _cache_lock:
        cached = _cache.get(key)
    if cached and time.monotonic() < cached[0]:
        return cached[1]
    rows = [r for r in YahooQuoteProvider().fetch_historical_prices(
        symbol, (start - _MAX_GAP).isoformat(), today.isoformat(), adjusted=True)
        if (r.get("price") or 0) > 0]
    rows.sort(key=lambda r: r["recorded_at"])
    money = [normalize_money(r["price"], r.get("price_currency")) for r in rows]
    closes = Closes([date.fromisoformat(r["recorded_at"][:10]) for r in rows],
                    [m[0] for m in money], money[0][1] if money else None)
    with _cache_lock:
        for old in [k for k in _cache if k[2] != key[2]]:
            del _cache[old]
        _cache[key] = (time.monotonic() + (_CACHE_S if rows else _RETRY_S), closes)
    return closes


def yearly_rate(flows: list[tuple[date, float]]) -> float | None:
    """The rate at which dated amounts cancel out (paid in is negative, received is positive).
    None when there is no such rate, for example when everything happened on one day."""
    if not flows:
        return None
    start = min(day for day, _ in flows)

    def left_over(rate: float) -> float:
        return sum(a * (1 + rate) ** (-(day - start).days / _YEAR) for day, a in flows)

    low, high = -0.9999, 1.0
    while left_over(high) > 0 and high < 1e6:
        high *= 4
    if not left_over(low) > 0 > left_over(high):
        return None
    for _ in range(200):
        middle = (low + high) / 2
        low, high = (middle, high) if left_over(middle) > 0 else (low, middle)
    return (low + high) / 2


def _flow(t: Transaction) -> float | None:
    """What the entry paid out (+) or cost (-) in its own currency; None when a price is missing."""
    if t.kind == "dividend":
        return t.amount - t.fee
    if t.kind == "fee":
        return -t.amount
    if t.kind == "split":
        return 0.0
    if t.price is None:
        return None
    return t.price * t.quantity * (1 if t.kind == "sell" else -1) - t.fee


def true_returns(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> TrueReturns:
    summary = PortfolioService().get_portfolio_summary(profile_id, repo)
    base = summary.base_currency
    held = {h.symbol: h for h in summary.holdings}
    by_symbol: dict[str, list[Transaction]] = defaultdict(list)
    for t in TransactionService().list(profile_id):
        by_symbol[t.symbol].append(t)
    result = TrueReturns(base_currency=base, benchmark_symbol=DEFAULT_BENCHMARK)

    unsettled = {p.symbol for p in share_splits.pending(repo, profile_id)}
    # An asset with a gap in its record would distort the result, so it is left out whole.
    counted: dict[str, list[Transaction]] = {}
    for symbol, entries in sorted(by_symbol.items()):
        if any(t.traded_at is None for t in entries):
            result.left_out[symbol] = "no_date"
        elif any(_flow(t) is None for t in entries):
            result.left_out[symbol] = "no_price"
        elif symbol in unsettled:
            result.left_out[symbol] = "split"
        elif symbol in held and held[symbol].current_value is None:
            result.left_out[symbol] = "no_value"
        else:
            counted[symbol] = entries
    if not counted:
        return result

    first = min(date.fromisoformat(t.traded_at[:10]) for ts in counted.values() for t in ts)
    today = datetime.now(UTC).date()

    def rate(currency: str | None, day: date) -> float | None:
        if currency in (None, base):
            return 1.0
        return _fetch(f"{currency}{base}=X", first).on(day)

    flows: list[tuple[date, float]] = []
    value = 0.0
    dividends: dict[int, float] = defaultdict(float)
    for symbol, entries in counted.items():
        default = next((t.currency for t in entries if t.currency), None)
        converted = []
        for t in entries:
            day = min(date.fromisoformat(t.traded_at[:10]), today)
            amount, currency = normalize_money(_flow(t), t.currency or default)
            fx = rate(normalize_currency(currency), day)
            if fx is None:
                break
            converted.append((t, day, amount * fx))
        if len(converted) < len(entries):
            result.left_out[symbol] = "no_rate"
            continue
        flows += [(day, amount) for _, day, amount in converted]
        value += held[symbol].current_value if symbol in held else 0.0
        for t, day, amount in converted:
            if t.kind == "dividend":
                dividends[day.year] += amount
                if day > today - timedelta(days=365):
                    result.dividends_12m += amount
    result.dividends = [DividendYear(year=y, amount=round(a, 2)) for y, a in sorted(dividends.items())]
    result.dividends_12m = round(result.dividends_12m, 2)
    if not flows:
        return result

    start = min(day for day, _ in flows)
    result.since, result.value = start.isoformat(), round(value, 2)
    result.gain = round(value + sum(a for _, a in flows), 2)
    # A yearly rate from a few weeks is noise: under a year, show the growth so far.
    years = (today - start).days / _YEAR
    result.per_year = years >= 1

    def percent(end_value: float) -> float | None:
        r = yearly_rate([*flows, (today, end_value)])
        if r is None:
            return None
        return round(100 * (r if result.per_year else (1 + r) ** years - 1), 2)

    result.return_pct = percent(value)
    index = _fetch(DEFAULT_BENCHMARK, first)
    units = 0.0
    for day, amount in [*flows, (today, 0.0)]:
        close, fx = index.on(day), rate(index.currency, day)
        if close is None or fx is None:
            return result
        units -= amount / (close * fx)
    if units >= 0:  # below zero, more was taken out than the index would have grown to
        result.benchmark_value = round(units * close * fx, 2)
        result.benchmark_pct = percent(units * close * fx)
    return result
