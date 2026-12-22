"""Scorecard: settle AI views at their horizon and report each source's track record.

A view is due once its horizon has passed. Its excess return is the asset's total return,
converted into the benchmark's currency, minus the return of the regional benchmark stored with
the view. Both ends of both legs come from price series fetched at settlement, not from the
prices logged with the view: a logged price predates later splits and can be days older than the
logged benchmark price, and either would show up as a false gain or loss.

A row is closed exactly once. When it cannot be scored it is closed with a `settlement_note`
instead of an excess return, so gaps are counted rather than hidden.
"""
import logging
import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from investapp.services import fx
from investapp.services.analysis.blend import rating_for
from investapp.services.portfolio import _MINOR_UNIT_CURRENCIES
from investapp.services.providers import YahooQuoteProvider
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

# Horizons are declared in trading days (252 = one year, 126 = six months).
_TRADING_DAYS_PER_YEAR = 252
# How far before a target date its closing price may lie (weekends, holiday runs, suspensions).
_MAX_PRICE_AGE = timedelta(days=10)
# Missing data is retried nightly for this long past the horizon, then the view is closed.
_GRACE = timedelta(days=30)
_MAX_CONSECUTIVE_OUTAGES = 3
# Yahoo's answers for an unknown symbol or a period without bars. Any other error is an outage.
_NO_DATA_STATUS = {400, 404, 422}

_DIRECTIONS = {"Buy": 1, "Overweight": 1, "Hold": 0, "Underweight": -1, "Sell": -1}

# Two-sided 95% point of the normal distribution.
_Z95 = 1.96

Closes = dict[date, float]


def decision_day(created_at: str) -> date | None:
    try:
        when = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return None
    return (when if when.tzinfo is None else when.astimezone(UTC)).date()


def due_day(created_at: str, horizon_days: int | None) -> date | None:
    """Calendar day a view's horizon ends; None when the row has no usable date or horizon."""
    start = decision_day(created_at)
    if start is None or not horizon_days or horizon_days < 0:
        return None
    return start + timedelta(days=round(horizon_days * 365 / _TRADING_DAYS_PER_YEAR))


def direction(conviction: float | None, rating: str | None) -> int:
    """+1 expects the asset to beat its benchmark, -1 to lag it, 0 takes no side. Convictions use
    the blend's rating thresholds, so a faint lean counts as Hold for every source."""
    if conviction is not None:
        rating = rating_for(conviction)
    return _DIRECTIONS.get(rating or "", 0)


def _close_on(closes: Closes, day: date) -> float | None:
    """Close on `day` or the nearest earlier trading day within _MAX_PRICE_AGE."""
    days = [d for d in closes if day - _MAX_PRICE_AGE <= d <= day]
    return closes[max(days)] if days else None


def _growth(closes: Closes, start: date, end: date) -> float | None:
    first, last = _close_on(closes, start), _close_on(closes, end)
    return last / first if first and last else None


class SettlementService:
    def __init__(self, repo: AppRepository, provider: Any = None,
                 fx_service: fx.FxService | None = None) -> None:
        self._repo = repo
        self._provider = provider or YahooQuoteProvider()
        self._fx = fx_service or fx.FxService(repo)
        self._series: dict[str, tuple[Closes, str | None] | None] = {}
        self._fx_rates: dict[tuple[str, str, date], float | None] = {}
        self._outages = 0

    def due(self, today: date) -> list[dict[str, Any]]:
        """Unsettled views whose horizon day is over (its closing prices are final), plus rows
        that can never come due."""
        rows = []
        for row in self._repo.list_ai_decision_outcomes(unsettled_only=True):
            row["due"] = due_day(row["created_at"], row["horizon_days"])
            if row["due"] is None or row["due"] < today:
                rows.append(row)
        return rows

    def settle(self, rows: list[dict[str, Any]], today: date) -> dict[str, int]:
        counts = {"due": len(rows), "scored": 0, "unscored": 0, "waiting": 0}
        windows = self._windows(rows)
        for row in rows:
            outcome = self._outcome(row, windows)
            if outcome is None:
                counts["waiting"] += 1
                continue
            excess, note, final = outcome
            if not final and today <= row["due"] + _GRACE:
                counts["waiting"] += 1
            elif self._repo.settle_ai_decision(row["decision_id"], excess, note):
                counts["scored" if note is None else "unscored"] += 1
        return counts

    @staticmethod
    def _windows(rows: list[dict[str, Any]]) -> dict[str, tuple[date, date]]:
        """One date range per symbol covering all its due rows, so each is fetched once."""
        spans: dict[str, list[date]] = defaultdict(list)
        for row in rows:
            if row["due"] is not None:
                for symbol in (row["symbol"], row["benchmark"]):
                    spans[symbol] += [decision_day(row["created_at"]), row["due"]]
        return {s: (min(days) - _MAX_PRICE_AGE, max(days)) for s, days in spans.items()}

    def _outcome(self, row: dict[str, Any], windows: dict[str, tuple[date, date]]
                 ) -> tuple[float | None, str | None, bool] | None:
        """(excess_return, note, final), or None when a source is down and nothing was learnt.
        `final` is False for missing data that may still appear within the grace period."""
        if row["due"] is None:
            return None, "no_horizon", True
        symbol, benchmark = row["symbol"], row["benchmark"]
        if symbol.upper() == benchmark.upper():
            return None, "is_benchmark", True
        start, end = decision_day(row["created_at"]), row["due"]

        own = self._load(symbol, windows[symbol])
        if own is None:
            return None
        growth = _growth(own[0], start, end)
        if growth is None:
            return None, "no_price", False
        bench = self._load(benchmark, windows[benchmark])
        if bench is None:
            return None
        bench_growth = _growth(bench[0], start, end)
        if bench_growth is None:
            return None, "no_benchmark_price", False

        if own[1] != bench[1]:
            if not own[1] or not bench[1]:
                return None, "no_fx_rate", False
            rates = [self._rate(own[1], bench[1], day) for day in (start, end)]
            if not all(rates):
                return None if fx.cooling_down() else (None, "no_fx_rate", False)
            growth *= rates[1] / rates[0]
        return growth - bench_growth, None, True

    def _load(self, symbol: str, window: tuple[date, date]) -> tuple[Closes, str | None] | None:
        """Total-return closes by date and their currency; None during an outage."""
        if symbol in self._series:
            return self._series[symbol]
        if self._outages >= _MAX_CONSECUTIVE_OUTAGES:
            return None
        try:
            bars = self._provider.fetch_historical_prices(
                symbol, window[0].isoformat(), window[1].isoformat(),
                raise_errors=True, adjusted=True)
            self._outages = 0
        except httpx.HTTPError as exc:
            if (isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in _NO_DATA_STATUS):
                self._outages = 0
                bars = []
            else:
                self._outages += 1
                logger.warning("scorecard: price fetch failed for %s: %s", symbol, exc)
                self._series[symbol] = None
                return None
        closes = {date.fromisoformat(b["recorded_at"]): b["price"] for b in bars if b["price"] > 0}
        # Minor units (GBp) differ from the major one by a constant, which cancels in a return.
        currency = bars[-1]["price_currency"] if bars else None
        currency = fx.normalize_currency(_MINOR_UNIT_CURRENCIES.get(currency, currency))
        self._series[symbol] = (closes, currency)
        return self._series[symbol]

    def _rate(self, currency: str, base: str, day: date) -> float | None:
        key = (currency, base, day)
        if key not in self._fx_rates:
            self._fx_rates[key] = self._fx.rate_on(currency, base, day)
        return self._fx_rates[key]


def run_settlement_job(repo: AppRepository | None = None, service: SettlementService | None = None,
                       today: date | None = None) -> dict[str, int] | None:
    """Nightly entry point. Writes a job run only when a view is due; None when none is."""
    repo = repo or AppRepository()
    service = service or SettlementService(repo)
    today = today or datetime.now(UTC).date()
    rows = service.due(today)
    if not rows:
        return None
    job_run_id = repo.start_job_run("settle_ai_views")
    try:
        counts = service.settle(rows, today)
    except Exception as exc:
        logger.exception("settling AI views failed")
        repo.finish_job_run(job_run_id, "failed", error_message=str(exc))
        return None
    message = (f"{counts['scored']} AI views scored, {counts['unscored']} closed without a score, "
               f"{counts['waiting']} waiting for prices")
    repo.finish_job_run(job_run_id, "success", result={**counts, "message": message})
    return counts


def _separate_windows(windows: list[tuple[date, date]]) -> int:
    """The most windows that can be picked without any two overlapping."""
    count, busy_until = 0, date.min
    for start, end in sorted(windows, key=lambda w: w[1]):
        if start >= busy_until:
            count, busy_until = count + 1, end
    return count


def independent_views(windows: dict[str, list[tuple[date, date]]]) -> float:
    """How many independent views the given (start, end) windows per asset are worth.

    Views on one asset with overlapping windows largely share one outcome, so they are treated as
    one repeated view. An asset with many repeats also dominates the pooled hit rate, which lowers
    the count further (Kish's effective sample size). Views on different assets count as
    independent, which is generous when the assets move together.
    """
    windows = {asset: w for asset, w in windows.items() if w}
    if not windows:
        return 0.0
    total = sum(len(w) for w in windows.values())
    return total**2 / sum(len(w) ** 2 / _separate_windows(w) for w in windows.values())


def hit_rate_range(hit_rate: float, n: float) -> tuple[float, float]:
    """95% Wilson score interval for a hit rate over `n` independent views."""
    spread = _Z95**2 / n
    centre = (hit_rate + spread / 2) / (1 + spread)
    half = _Z95 / (1 + spread) * math.sqrt(hit_rate * (1 - hit_rate) / n + spread / (4 * n))
    return max(0.0, centre - half), min(1.0, centre + half)


def summary(repo: AppRepository) -> dict[str, Any]:
    """Track record per source, the blend first. Hit rate and average excess return cover settled
    views that took a side; the average is signed by that side, so a correct "will lag" call
    counts as a gain. `hit_rate_low`/`_high` is the 95% range over the independent views."""
    groups: dict[str, dict[str, Any]] = {}
    windows: dict[str, dict[str, list[tuple[date, date]]]] = defaultdict(lambda: defaultdict(list))
    gains: dict[str, list[float]] = defaultdict(list)
    next_due: date | None = None
    for row in repo.list_ai_decision_outcomes():
        source = row["source"]
        g = groups.setdefault(source, {"source": source, "pending": 0, "scored": 0, "hits": 0,
                                       "no_direction": 0, "unscored": 0})
        if row["settled_at"] is None:
            g["pending"] += 1
            due = due_day(row["created_at"], row["horizon_days"])
            if due is not None and (next_due is None or due < next_due):
                next_due = due
        elif row["excess_return"] is None:
            g["unscored"] += 1
        elif (side := direction(row["conviction"], row["rating"])) == 0:
            g["no_direction"] += 1
        else:
            gain = side * row["excess_return"]
            g["scored"] += 1
            g["hits"] += gain > 0
            gains[source].append(gain)
            windows[source][row["symbol"].upper()].append(
                (decision_day(row["created_at"]), due_day(row["created_at"], row["horizon_days"])))
    for source, g in groups.items():
        n = g["scored"]
        g["assets"] = len(windows[source])
        g["hit_rate"] = g["hits"] / n if n else None
        g["independent"] = independent_views(windows[source])
        g["hit_rate_low"], g["hit_rate_high"] = (
            hit_rate_range(g["hit_rate"], g["independent"]) if n else (None, None))
        g["avg_excess_return"] = sum(gains[source]) / n if n else None
    return {
        "sources": sorted(groups.values(), key=lambda g: (g["source"] != "blend", g["source"])),
        "next_due": next_due.isoformat() if next_due else None,
    }
