import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from threading import Lock
from typing import Protocol

import httpx

from investapp.catalog import load_universe
from investapp.config import get_settings
from investapp.models import (
    AssetCandidate,
    DiscoverySummary,
    MarketMover,
    ProviderStatus,
    RiskTolerance,
    UserProfile,
)
from investapp.services import exclusions, yahoo_health
from investapp.services.platforms import candidate_not_sold

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Core data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuoteSnapshot:
    symbol: str
    latest_price: float
    price_change_percent: float | None
    price_currency: str
    source: str
    quoted_at: float | None = None  # Unix time of the last trade, when the source tells


class QuoteProvider(Protocol):
    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        ...


@dataclass(frozen=True)
class ProviderStack:
    provider_name: str
    quote_provider: QuoteProvider
    universe: list[AssetCandidate]
    quote_source: str
    screening_source: str
    mode: str
    notes: list[str]


# ---------------------------------------------------------------------------
# Symbol / currency helpers
# ---------------------------------------------------------------------------

_SUFFIX_CURRENCY: dict[str, str] = {
    ".US": "USD",
    ".DE": "EUR",
    ".PA": "EUR",
    ".MI": "EUR",
    ".AS": "EUR",
    ".BR": "EUR",
    ".MC": "EUR",
    ".L": "GBP",
    ".T": "JPY",
    ".TO": "CAD",
    ".AX": "AUD",
    ".HK": "HKD",
}


def _currency_from_symbol(symbol: str) -> str:
    upper = symbol.upper()
    for suffix, currency in _SUFFIX_CURRENCY.items():
        if upper.endswith(suffix):
            return currency
    return "USD"


def _strip_exchange(symbol: str) -> str:
    """Return bare ticker without exchange suffix (e.g. 'VT.US' → 'VT')."""
    upper = symbol.upper()
    for suffix in _SUFFIX_CURRENCY:
        if upper.endswith(suffix):
            return upper[: -len(suffix)]
    return upper


def _to_yahoo_symbol(symbol: str) -> str:
    """Map exchange-suffixed 'VT.US' to Yahoo-style 'VT', 'SXR8.DE' to 'SXR8.DE'."""
    upper = symbol.upper()
    for suffix in _SUFFIX_CURRENCY:
        if upper.endswith(suffix):
            base = upper[: -len(suffix)]
            exchange = suffix.lstrip(".")
            yahoo_exchange = {
                "US": "",
                "DE": ".DE",
                "PA": ".PA",
                "MI": ".MI",
                "AS": ".AS",
                "L": ".L",
                "T": ".T",
                "TO": ".TO",
                "AX": ".AX",
                "HK": ".HK",
                "BR": ".BR",
                "MC": ".MC",
            }.get(exchange, f".{exchange}")
            return f"{base}{yahoo_exchange}"
    return upper


_BAD_CLOSE_JUMP = 0.15


def _with_quotes(symbols: list[str]) -> list[str]:
    """Without single bonds, whose symbol is their ISIN: Yahoo has no prices for them."""
    return [s for s in symbols if not _ISIN_SYMBOL.fullmatch(s.upper())]


def is_bad_close(closes: list[float], price: float) -> bool:
    """True when the last of ``closes`` looks like a data error rather than a real move: it jumps
    at least 15% from the close before it, and ``price`` is back where that one was (within a
    quarter of the jump). Yahoo has such bars, mostly for thinly traded ETFs."""
    if len(closes) < 2 or not closes[-2]:
        return False
    jump = abs(closes[-1] / closes[-2] - 1)
    return jump >= _BAD_CLOSE_JUMP and abs(price / closes[-2] - 1) <= jump / 4


# ---------------------------------------------------------------------------
# Demo  (no network, deterministic — for tests and offline use)
# ---------------------------------------------------------------------------

_ISIN_SYMBOL = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


class DemoQuoteProvider:
    """Returns no live quotes; the screening engine falls back to static catalog data."""

    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        return {}


# ---------------------------------------------------------------------------
# Yahoo Finance  (free, no key, real-time, chart API)
# ---------------------------------------------------------------------------

class YahooQuoteProvider:
    """Real-time quotes from the Yahoo Finance chart API. Free, no key. Concurrent per-symbol HTTP."""

    base_url = "https://query1.finance.yahoo.com/v8/finance/chart/"
    _max_workers = 8
    _max_failures = 24  # three per worker, so one dropped connection each does not end the run

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport  # tests inject httpx.MockTransport

    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        return self.fetch_quotes_checked(symbols)[0]

    def fetch_quotes_checked(
        self, symbols: list[str], budget_s: float | None = None
    ) -> tuple[dict[str, QuoteSnapshot], set[str]]:
        """Quotes, plus the symbols Yahoo gave no answer for (refused, unreachable, or not reached
        within ``budget_s``). A symbol Yahoo does not know is in neither.

        One request per symbol, so it stops early: at the first "too many requests", or after
        several failures in a row."""
        symbols = _with_quotes(symbols)
        quotes: dict[str, QuoteSnapshot] = {}
        unanswered: set[str] = set()
        deadline = None if budget_s is None else time.monotonic() + budget_s
        lock = Lock()
        failures = 0  # in a row
        refusal: int | None = None
        stop = False

        def _failed(symbol: str, status: int | None) -> None:
            nonlocal failures, refusal, stop
            with lock:
                unanswered.add(symbol)
                failures += 1
                if status in yahoo_health.REFUSAL_STATUS:
                    refusal = status
                if status == yahoo_health.TOO_MANY_REQUESTS or failures >= self._max_failures:
                    stop = True

        with httpx.Client(timeout=10.0, follow_redirects=True, transport=self._transport) as client:
            def _fetch_one(symbol: str) -> None:
                nonlocal failures
                if stop or (deadline is not None and time.monotonic() > deadline):
                    with lock:
                        unanswered.add(symbol)
                    return
                try:
                    response = client.get(
                        f"{self.base_url}{_to_yahoo_symbol(symbol)}",
                        params={"interval": "1d", "range": "5d"},
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                except httpx.HTTPError:
                    _failed(symbol, None)
                    return
                except httpx.InvalidURL:  # a malformed symbol must not end the run for the others
                    return
                if response.status_code in yahoo_health.REFUSAL_STATUS or response.status_code >= 500:
                    _failed(symbol, response.status_code)
                    return
                try:
                    quote = self._parse(symbol, response.json())
                except ValueError:  # not JSON
                    quote = None
                with lock:
                    failures = 0
                    if quote is not None:
                        quotes[symbol] = quote

            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                list(pool.map(_fetch_one, symbols))
        if refusal is not None or quotes:
            yahoo_health.report(yahoo_health.PRICES, refusal)
        return quotes, unanswered

    def _parse(self, symbol: str, data: dict) -> QuoteSnapshot | None:
        try:
            result = data["chart"]["result"][0]
            meta = result["meta"]
            price = float(meta["regularMarketPrice"])
            currency = str(meta.get("currency") or _currency_from_symbol(symbol))
            change_pct = meta.get("regularMarketChangePercent")
            if change_pct is None:
                # The last bar is the current session, so the one before it is the previous close.
                # meta's chartPreviousClose is the close before the whole requested range.
                closes = [c for c in result["indicators"]["quote"][0].get("close", []) if c is not None]
                if len(closes) >= 2 and closes[-2] and not is_bad_close(closes[:-1], price):
                    change_pct = (price - closes[-2]) / closes[-2] * 100
            return QuoteSnapshot(
                symbol=symbol,
                latest_price=price,
                price_change_percent=change_pct,
                price_currency=currency,
                source="yahoo",
                quoted_at=meta.get("regularMarketTime"),
            )
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    def fetch_historical_prices(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        *,
        raise_errors: bool = False,
        adjusted: bool = False,
    ) -> list[dict]:
        """Fetch daily OHLCV history for a symbol between start_date and end_date (ISO format).

        Returns a list of snapshot dicts compatible with AppRepository.bulk_save_price_snapshots.
        Each bar is labelled with its date in the exchange's time zone, not UTC: daily bars that
        open before midnight UTC (London-time FX at 23:00 UTC in summer, ASX) would otherwise
        land one day early.
        raise_errors re-raises transport/HTTP errors instead of returning [], so a caller can
        tell an outage from "no data" (FxService.rate_on uses it to start the FX cooldown).
        adjusted returns dividend-adjusted closes (total return) when Yahoo has them. Never
        store those: they change with every later dividend and would mix with plain closes.
        """
        import datetime as _dt
        from datetime import date

        try:
            period1 = int(
                _dt.datetime.combine(
                    date.fromisoformat(start_date), _dt.time.min, tzinfo=_dt.UTC
                ).timestamp()
            )
            period2 = int(
                _dt.datetime.combine(
                    date.fromisoformat(end_date), _dt.time.max, tzinfo=_dt.UTC
                ).timestamp()
            )
        except (ValueError, TypeError):
            return []

        if not _with_quotes([symbol]):
            return []
        yahoo_sym = _to_yahoo_symbol(symbol)
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                response = client.get(
                    f"{self.base_url}{yahoo_sym}",
                    params={
                        "interval": "1d",
                        "period1": period1,
                        "period2": period2,
                    },
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                response.raise_for_status()
                data = response.json()
        except Exception as exc:
            if (isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in yahoo_health.REFUSAL_STATUS):
                yahoo_health.report(yahoo_health.PRICES, exc.response.status_code)
            # Only transport/HTTP errors mean an outage; a non-JSON body is just no data.
            if raise_errors and isinstance(exc, httpx.HTTPError):
                raise
            return []

        try:
            result = data["chart"]["result"][0]
            meta = result["meta"]
            currency = str(meta.get("currency") or _currency_from_symbol(symbol))
            timestamps = result.get("timestamp", [])
            closes = result["indicators"]["quote"][0].get("close", [])
            if adjusted:
                adj = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose") or []
                closes = adj if len(adj) == len(timestamps) else closes
        except (KeyError, IndexError, TypeError):
            return []
        bar_tz: _dt.tzinfo = _dt.UTC
        if meta.get("exchangeTimezoneName"):
            from zoneinfo import ZoneInfo

            try:
                bar_tz = ZoneInfo(str(meta["exchangeTimezoneName"]))
            except (KeyError, ValueError):
                return []  # wrong dates are worse than none for the caller

        snapshots: list[dict] = []
        prev_close: float | None = None
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            try:
                recorded_at = _dt.datetime.fromtimestamp(ts, tz=bar_tz).date().isoformat()
            except (OSError, ValueError):
                continue
            change_pct = (close - prev_close) / prev_close * 100 if prev_close else None
            snapshots.append(
                {
                    "symbol": symbol,
                    "recorded_at": recorded_at,
                    "price": float(close),
                    "price_currency": currency,
                    "change_percent": change_pct,
                    "data_source": "yahoo_history",
                }
            )
            prev_close = close

        return snapshots

    def fetch_industry(self, symbol: str) -> str | None:
        """A company's main business, such as "Tobacco"; "" when Yahoo knows none, None without an answer.
        Yahoo's search gives it without the crumb that the fundamentals need."""
        yahoo_sym = _to_yahoo_symbol(symbol)
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True) as client:
                response = client.get(
                    "https://query1.finance.yahoo.com/v1/finance/search",
                    params={"q": yahoo_sym, "quotesCount": 5, "newsCount": 0},
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                response.raise_for_status()
                quotes = response.json()["quotes"]
            return next((q.get("industry") or "" for q in quotes if q.get("symbol") == yahoo_sym), "")
        except Exception:
            return None

    def fetch_splits(self, symbol: str, start_date: str) -> dict[str, tuple[float, float]] | None:
        """{day: (new units, old units)} since ``start_date``; None when Yahoo gave no answer."""
        from datetime import UTC, date, datetime, time
        from zoneinfo import ZoneInfo

        if not _with_quotes([symbol]):
            return {}
        start = datetime.combine(date.fromisoformat(start_date), time.min, tzinfo=UTC)
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                response = client.get(
                    f"{self.base_url}{_to_yahoo_symbol(symbol)}",
                    params={"interval": "1mo", "period1": int(start.timestamp()),
                            "period2": int(datetime.now(UTC).timestamp()), "events": "splits"},
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                response.raise_for_status()
                result = response.json()["chart"]["result"][0]
            tz = ZoneInfo(str(result["meta"].get("exchangeTimezoneName") or "UTC"))
            found = ((result.get("events") or {}).get("splits") or {}).values()
            return {
                datetime.fromtimestamp(s["date"], tz=tz).date().isoformat():
                    (float(s["numerator"]), float(s["denominator"]))
                for s in found if s["numerator"] > 0 and s["denominator"] > 0
            }
        except Exception as exc:
            if (isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in yahoo_health.REFUSAL_STATUS):
                yahoo_health.report(yahoo_health.PRICES, exc.response.status_code)
            return None

    def fetch_payouts(self, symbol: str, start_date: str) -> dict | None:
        """Dividends and splits since ``start_date`` in one request; None without an answer. Returns
        {"currency", "dividends": [(time, day, amount per share)], "splits": [(time, day, new shares per
        old one)]}, oldest first. The time is the opening of the first session without the dividend, or
        with the new shares; the day is that session's date at the exchange. Yahoo states an old
        dividend per share of today."""
        from datetime import UTC, date, datetime, time
        from zoneinfo import ZoneInfo

        start = datetime.combine(date.fromisoformat(start_date), time.min, tzinfo=UTC)
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True, transport=self._transport) as client:
                response = client.get(
                    f"{self.base_url}{_to_yahoo_symbol(symbol)}",
                    params={"interval": "1d", "period1": int(start.timestamp()),
                            "period2": int(datetime.now(UTC).timestamp()), "events": "div,splits"},
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                response.raise_for_status()
                result = response.json()["chart"]["result"][0]
            meta, events = result["meta"], result.get("events") or {}
            tz = ZoneInfo(str(meta.get("exchangeTimezoneName") or "UTC"))

            def dated(kind: str, value) -> list[tuple[datetime, str, float]]:
                rows = [(datetime.fromtimestamp(e["date"], UTC), value(e)) for e in (events.get(kind) or {}).values()]
                return sorted((at, at.astimezone(tz).date().isoformat(), v) for at, v in rows if v > 0)

            return {
                "currency": str(meta.get("currency") or _currency_from_symbol(symbol)),
                "dividends": dated("dividends", lambda e: float(e["amount"])),
                "splits": dated("splits", lambda e: float(e["numerator"]) / float(e["denominator"])),
            }
        except Exception as exc:
            if (isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in yahoo_health.REFUSAL_STATUS):
                yahoo_health.report(yahoo_health.PRICES, exc.response.status_code)
            return None

    def fetch_intraday_prices(self, symbol: str, range_key: str) -> list[dict]:
        """Fetch hourly bars for the last 1d or 5d from Yahoo's chart API. When the exchange was closed for the
        last 24 hours (a weekend, a holiday), "1d" is its last session.

        Uses period1/period2 timestamps (same auth path as fetch_historical_prices).
        Returns [{date: 'YYYY-MM-DD HH:MM', price: float, currency: str}, ...].
        Data is not stored in the DB — callers consume it directly.
        """
        import datetime as _dt

        days = 7 if range_key == "1d" else 5
        now_dt = _dt.datetime.now(tz=_dt.UTC)
        period1 = int((now_dt - _dt.timedelta(days=days)).timestamp())
        period2 = int(now_dt.timestamp())

        yahoo_sym = _to_yahoo_symbol(symbol)
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                response = client.get(
                    f"{self.base_url}{yahoo_sym}",
                    params={"interval": "60m", "period1": period1, "period2": period2},
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                response.raise_for_status()
                data = response.json()
        except Exception:
            return []

        try:
            result = data["chart"]["result"][0]
            meta = result["meta"]
            currency = str(meta.get("currency") or _currency_from_symbol(symbol))
            timestamps = result.get("timestamp", [])
            closes = result["indicators"]["quote"][0].get("close", [])
        except (KeyError, IndexError, TypeError):
            return []

        points: list[dict] = []
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            try:
                # ISO 8601 with explicit Z so JS new Date() parses as UTC and
                # the browser converts to the user's local timezone automatically.
                dt_str = _dt.datetime.fromtimestamp(ts, tz=_dt.UTC).strftime("%Y-%m-%dT%H:%M:00Z")
            except (OSError, ValueError):
                continue
            points.append({"date": dt_str, "price": float(close), "currency": currency})
        if range_key == "1d" and points:
            day_ago = (now_dt - _dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:00Z")
            last = _dt.datetime.fromisoformat(points[-1]["date"])
            session = (last - _dt.timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:00Z")
            since = min(day_ago, session)
            points = [p for p in points if p["date"] >= since]
        return points


# ---------------------------------------------------------------------------
# Yahoo Finance — batched quote endpoint (the high-throughput default)
# ---------------------------------------------------------------------------

class YahooAuth:
    """Yahoo cookie + crumb session credentials, shared by every endpoint that
    Yahoo gates behind a crumb (batched quotes, quoteSummary, timeseries)."""

    _cookie_probe_url = "https://fc.yahoo.com"
    _crumb_url = "https://query2.finance.yahoo.com/v1/test/getcrumb"
    _user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )

    def __init__(self) -> None:
        self._cookies: httpx.Cookies | None = None
        self._crumb: str | None = None
        self._auth_lock = Lock()

    @property
    def crumb(self) -> str | None:
        return self._crumb

    @property
    def user_agent(self) -> str:
        return self._user_agent

    def ensure(self, client: httpx.Client, force: bool = False) -> bool:
        """Populate cookies and crumb on ``client``. Returns True on success. After Yahoo refuses
        a crumb, no new one is requested for a while (``yahoo_health.token_refusal``)."""
        with self._auth_lock:
            if not force and self._crumb and self._cookies:
                client.cookies = self._cookies
                return True
            if yahoo_health.token_refusal() is not None:
                return False
            try:
                # The fc.yahoo.com probe sets an A3 cookie even on its 404 response.
                client.cookies.clear()
                client.get(self._cookie_probe_url, headers={"User-Agent": self._user_agent})
                resp = client.get(self._crumb_url, headers={"User-Agent": self._user_agent})
                if resp.status_code in yahoo_health.REFUSAL_STATUS:
                    yahoo_health.token_refused(resp.status_code)
                if resp.status_code != 200 or not resp.text.strip():
                    return False
                self._cookies = httpx.Cookies(client.cookies)
                self._crumb = resp.text.strip()
                return True
            except Exception:
                return False


class YahooBatchedQuoteProvider:
    """Fetches quotes from Yahoo's batched ``/v7/finance/quote`` endpoint.

    Up to ~100 symbols per request; multiple batches dispatched in parallel.
    This is the production-default quote provider — necessary to keep cold
    fetches under 10s when the universe has hundreds of symbols.

    Yahoo gates this endpoint behind a "crumb" session token (since mid-2024),
    handled by ``YahooAuth`` once per instance. On 401 we refresh and retry once.
    When Yahoo still gives no answer, prices come from the chart endpoint, which needs no crumb."""

    base_url = "https://query1.finance.yahoo.com/v7/finance/quote"
    _batch_size = 100
    _max_workers = 4
    # The fallback sends one request per symbol. Page loads quote the whole universe, so it is
    # limited in time, and its answers are shared by every instance for a few minutes.
    _fallback_budget_s = 20.0
    _fallback_cache: dict[str, "_CachedQuote"] = {}
    _fallback_lock = Lock()

    def __init__(
        self,
        auth: YahooAuth | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._auth = auth or YahooAuth()
        self._transport = transport  # tests inject httpx.MockTransport
        self._chart = YahooQuoteProvider(transport=transport)

    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        return self.fetch_quotes_checked(symbols)[0]

    def fetch_quotes_checked(
        self, symbols: list[str]
    ) -> tuple[dict[str, QuoteSnapshot], set[str]]:
        """Quotes, plus the symbols Yahoo gave no answer for. Those say nothing about whether the
        symbol exists; a symbol Yahoo does not know is in neither."""
        symbols = _with_quotes(symbols)
        if not symbols:
            return {}, set()

        yahoo_to_original: dict[str, str] = {}
        for original in symbols:
            yahoo_to_original[_to_yahoo_symbol(original)] = original

        yahoo_symbols = list(yahoo_to_original.keys())
        for yahoo in yahoo_symbols:
            # Yahoo's own name for USDEUR=X is EUR=X, and answers may carry either.
            if len(yahoo) == 8 and yahoo.startswith("USD") and yahoo.endswith("=X"):
                yahoo_to_original.setdefault(yahoo[3:], yahoo_to_original[yahoo])
        batches = [
            yahoo_symbols[i: i + self._batch_size]
            for i in range(0, len(yahoo_symbols), self._batch_size)
        ]

        results: dict[str, QuoteSnapshot] = {}
        unanswered: list[str] = []
        refusal: int | None = None
        with httpx.Client(timeout=15.0, follow_redirects=True, transport=self._transport) as client:

            def _fetch_batch(
                batch: list[str], _retry: bool = False
            ) -> tuple[dict[str, QuoteSnapshot] | None, int | None]:
                """(quotes, None), or (None, HTTP status if there was one) without an answer."""
                try:
                    response = client.get(
                        self.base_url,
                        params={"symbols": ",".join(batch), "crumb": self._auth.crumb or ""},
                        headers={"User-Agent": self._auth.user_agent},
                    )
                    if response.status_code == 401 and not _retry:
                        # crumb expired — refresh once and retry the batch.
                        if self._auth.ensure(client, force=True):
                            return _fetch_batch(batch, _retry=True)
                    if response.status_code != 200:
                        return None, response.status_code
                    payload = response.json()
                except Exception:
                    return None, None
                return self._parse_batch(payload, yahoo_to_original), None

            if self._auth.ensure(client):
                with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                    for batch, (quotes, status) in zip(batches, pool.map(_fetch_batch, batches)):
                        if quotes is None:
                            unanswered += [yahoo_to_original[y] for y in batch]
                            if status in yahoo_health.REFUSAL_STATUS:
                                refusal = status
                        else:
                            results.update(quotes)
            else:
                unanswered = [yahoo_to_original[y] for y in yahoo_symbols]
                refusal = yahoo_health.token_refusal()

        if refusal is not None or results:
            yahoo_health.report(yahoo_health.QUOTES, refusal)
        if not unanswered:
            return results, set()
        logger.warning("Yahoo quotes: no answer for %d of %d symbols (HTTP %s); using the chart endpoint",
                       len(unanswered), len(symbols), refusal)
        fallback, still_unanswered = self._from_chart(unanswered)
        return {**results, **fallback}, still_unanswered

    def _from_chart(self, symbols: list[str]) -> tuple[dict[str, QuoteSnapshot], set[str]]:
        with self._fallback_lock:
            quotes = {
                s: entry.quote for s in symbols
                if (entry := self._fallback_cache.get(s)) is not None and entry.is_fresh()
            }
        fresh, unanswered = self._chart.fetch_quotes_checked(
            [s for s in symbols if s not in quotes], budget_s=self._fallback_budget_s)
        now = time.time()
        with self._fallback_lock:
            self._fallback_cache.update(
                {s: _CachedQuote(quote=q, fetched_at=now) for s, q in fresh.items()})
        return {**quotes, **fresh}, unanswered

    def _parse_batch(
        self,
        payload: dict,
        yahoo_to_original: dict[str, str],
    ) -> dict[str, QuoteSnapshot]:
        out: dict[str, QuoteSnapshot] = {}
        try:
            entries = payload["quoteResponse"]["result"]
        except (KeyError, TypeError):
            return out
        for entry in entries or []:
            try:
                yahoo_sym = entry.get("symbol")
                original = yahoo_to_original.get(yahoo_sym)
                if not original:
                    continue
                price = entry.get("regularMarketPrice")
                if price is None:
                    continue
                price = float(price)
                change_pct = entry.get("regularMarketChangePercent")
                if change_pct is not None:
                    change_pct = float(change_pct)
                currency = entry.get("currency") or _currency_from_symbol(original)
                out[original] = QuoteSnapshot(
                    symbol=original,
                    latest_price=price,
                    price_change_percent=change_pct,
                    price_currency=str(currency),
                    source="yahoo",
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out


# ---------------------------------------------------------------------------
# Alpha Vantage  (optional, requires free API key, 25 req/day)
# ---------------------------------------------------------------------------

class AlphaVantageQuoteProvider:
    """End-of-day quotes from Alpha Vantage. Needs INVESTAPP_ALPHA_VANTAGE_KEY.
    Free tier: 25 requests/day, 5/minute — we add a small delay between calls."""

    base_url = "https://www.alphavantage.co/query"
    _call_delay = 13.0  # seconds between calls to stay inside 5/min

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        quotes: dict[str, QuoteSnapshot] = {}
        with httpx.Client(timeout=12.0) as client:
            for i, symbol in enumerate(symbols):
                if i > 0:
                    time.sleep(self._call_delay)
                bare = _strip_exchange(symbol)
                try:
                    response = client.get(
                        self.base_url,
                        params={
                            "function": "GLOBAL_QUOTE",
                            "symbol": bare,
                            "apikey": self.api_key,
                        },
                    )
                    response.raise_for_status()
                    quote = self._parse(symbol, response.json())
                    if quote is not None:
                        quotes[symbol] = quote
                except Exception:
                    continue
        return quotes

    def _parse(self, symbol: str, data: dict) -> QuoteSnapshot | None:
        try:
            gq = data.get("Global Quote") or data.get("Global Quote ")
            if not gq:
                return None
            price_str = gq.get("05. price", "")
            prev_str = gq.get("08. previous close", "")
            change_str = gq.get("10. change percent", "").replace("%", "")
            if not price_str:
                return None
            price = float(price_str)
            change_pct: float | None = None
            if change_str:
                change_pct = float(change_str)
            elif prev_str:
                prev = float(prev_str)
                if prev:
                    change_pct = (price - prev) / prev * 100
            return QuoteSnapshot(
                symbol=symbol,
                latest_price=price,
                price_change_percent=change_pct,
                price_currency=_currency_from_symbol(symbol),
                source="alpha_vantage",
            )
        except (KeyError, TypeError, ValueError):
            return None


# ---------------------------------------------------------------------------
# Twelve Data  (optional, requires free API key, 800 credits/day)
# ---------------------------------------------------------------------------

class TwelveDataQuoteProvider:
    """Real-time quotes from Twelve Data. Needs INVESTAPP_TWELVE_DATA_KEY.
    Free tier: 800 credits/day, 8 requests/minute. Batches up to 8 symbols."""

    base_url = "https://api.twelvedata.com/price"
    _batch_size = 8
    _call_delay = 8.0  # seconds between batches (≤ 8/min)

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def fetch_quotes(self, symbols: list[str]) -> dict[str, QuoteSnapshot]:
        quotes: dict[str, QuoteSnapshot] = {}
        batches = [
            symbols[i: i + self._batch_size]
            for i in range(0, len(symbols), self._batch_size)
        ]
        with httpx.Client(timeout=12.0) as client:
            for batch_idx, batch in enumerate(batches):
                if batch_idx > 0:
                    time.sleep(self._call_delay)
                bare_symbols = [_strip_exchange(s) for s in batch]
                symbol_map = dict(zip(bare_symbols, batch))  # bare → original
                try:
                    response = client.get(
                        self.base_url,
                        params={
                            "symbol": ",".join(bare_symbols),
                            "apikey": self.api_key,
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    batch_quotes = self._parse_batch(data, symbol_map)
                    quotes.update(batch_quotes)
                except Exception:
                    continue
        return quotes

    def _parse_batch(
        self, data: dict | list, symbol_map: dict[str, str]
    ) -> dict[str, QuoteSnapshot]:
        results: dict[str, QuoteSnapshot] = {}

        # Single symbol returns a dict; multiple symbols returns {symbol: {...}}
        if isinstance(data, dict) and "price" in data:
            items = {list(symbol_map.keys())[0]: data}
        elif isinstance(data, dict):
            items = data
        else:
            return results

        for bare, payload in items.items():
            original_symbol = symbol_map.get(bare.upper(), bare)
            quote = self._parse_single(original_symbol, payload)
            if quote is not None:
                results[original_symbol] = quote

        return results

    def _parse_single(self, symbol: str, payload: dict) -> QuoteSnapshot | None:
        try:
            price = float(payload["price"])
            return QuoteSnapshot(
                symbol=symbol,
                latest_price=price,
                price_change_percent=None,  # price-only endpoint
                price_currency=_currency_from_symbol(symbol),
                source="twelve_data",
            )
        except (KeyError, TypeError, ValueError):
            return None


# ---------------------------------------------------------------------------
# Composite provider  — Yahoo-only primary fetch + dynamic cross-validation
# ---------------------------------------------------------------------------

_QUOTE_CACHE_TTL_SECONDS = 300  # 5 minutes


@dataclass
class _CachedQuote:
    quote: QuoteSnapshot
    fetched_at: float = field(default_factory=time.time)

    def is_fresh(self, ttl: float = _QUOTE_CACHE_TTL_SECONDS) -> bool:
        return (time.time() - self.fetched_at) < ttl


@dataclass
class CompositeQuoteProvider:
    """Quote provider for a large (~hundreds to ~thousands) universe.

    Architecture:
      * ``fetch_quotes(symbols)`` calls **only the primary provider** (Yahoo
        batched). It is the one source that can return quotes for the whole
        universe in seconds.
      * ``cross_validate(top_symbols)`` re-fetches the given (typically
        ``top-50``) subset from the secondary providers (Twelve Data, when its
        API key is configured) and compares against the cached primary prices,
        populating ``.consistency_issues`` with any deviations above
        ``consistency_threshold_pct``.

    The 5-minute cache keeps page loads instant after the first fetch.
    Pass ``force_refresh=True`` to bypass the cache (monitoring cycle)."""

    primary: tuple[str, QuoteProvider]                            # (name, provider) — fetches all symbols
    secondaries: list[tuple[str, QuoteProvider]] = field(default_factory=list)  # cross-validation only
    consistency_threshold_pct: float = 1.5
    consistency_issues: list[str] = field(default_factory=list, compare=False)
    _cache: dict[str, _CachedQuote] = field(default_factory=dict, compare=False, repr=False)
    _cache_lock: Lock = field(default_factory=Lock, compare=False, repr=False)

    # Back-compat: the registry / tests may want to enumerate "all providers".
    @property
    def providers(self) -> list[tuple[str, QuoteProvider]]:
        return [self.primary] + list(self.secondaries)

    def fetch_quotes(
        self,
        symbols: list[str],
        force_refresh: bool = False,
    ) -> dict[str, QuoteSnapshot]:
        if not symbols:
            self._active_sources = []
            return {}

        # Step 1 — serve from cache when possible.
        cached: dict[str, QuoteSnapshot] = {}
        to_fetch: list[str] = []
        if force_refresh:
            to_fetch = list(symbols)
        else:
            with self._cache_lock:
                for symbol in symbols:
                    entry = self._cache.get(symbol)
                    if entry is not None and entry.is_fresh():
                        cached[symbol] = entry.quote
                    else:
                        to_fetch.append(symbol)

        if not to_fetch:
            self._active_sources = ["cache"]
            return cached

        # Step 2 — primary provider fetches the missing symbols.
        primary_name, primary_provider = self.primary
        try:
            fresh = primary_provider.fetch_quotes(to_fetch)
        except Exception:
            fresh = {}

        self._active_sources = [primary_name] if fresh else []

        now = time.time()
        merged: dict[str, QuoteSnapshot] = dict(cached)
        with self._cache_lock:
            for symbol, quote in fresh.items():
                merged[symbol] = quote
                self._cache[symbol] = _CachedQuote(quote=quote, fetched_at=now)

        return merged

    def cross_validate(self, top_symbols: list[str]) -> list[str]:
        """Fetch *top_symbols* from secondary providers and flag price disagreements
        against the cached primary prices. Returns the new ``consistency_issues``
        list (also stored on the instance)."""
        self.consistency_issues = []
        if not top_symbols or not self.secondaries:
            return []

        # Snapshot the current primary cache (may include results from prior fetch_quotes).
        with self._cache_lock:
            primary_prices = {
                sym: entry.quote.latest_price
                for sym, entry in self._cache.items()
                if sym in top_symbols
            }

        if not primary_prices:
            return []

        # Run all secondary providers concurrently for the same subset.
        def _call(item: tuple[str, QuoteProvider]) -> tuple[str, dict[str, QuoteSnapshot]]:
            name, provider = item
            try:
                return name, provider.fetch_quotes(top_symbols)
            except Exception:
                return name, {}

        secondary_results: dict[str, dict[str, QuoteSnapshot]] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(self.secondaries))) as pool:
            for name, quotes in pool.map(_call, self.secondaries):
                if quotes:
                    secondary_results[name] = quotes

        primary_name = self.primary[0]
        issues: list[str] = []
        for symbol, primary_price in primary_prices.items():
            sources: dict[str, float] = {primary_name: primary_price}
            for name, quotes in secondary_results.items():
                q = quotes.get(symbol)
                if q is not None:
                    sources[name] = q.latest_price

            if len(sources) < 2:
                continue

            price_vals = list(sources.values())
            median = sorted(price_vals)[len(price_vals) // 2]
            if median == 0:
                continue

            for src, price in sources.items():
                deviation_pct = abs(price - median) / median * 100
                if deviation_pct > self.consistency_threshold_pct:
                    issues.append(
                        f"{symbol}: {src} reports {price:.2f} "
                        f"({deviation_pct:+.1f}% vs consensus {median:.2f})"
                    )

        self.consistency_issues = issues
        return issues


# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

class ProviderRegistry:
    """Resolves a provider-name string into a ``ProviderStack``.

    The universe is the same across all modes — every entry in
    ``data/universes/*.csv`` (loaded once at app startup). Modes differ only in
    the *quote source* used. ``multi`` (the default) uses Yahoo's batched
    endpoint for bulk fetching and Twelve Data as a cross-validation secondary
    for the top-50 by recommendation score (handled in the monitoring cycle,
    not here)."""

    def resolve(self, provider_name: str) -> ProviderStack:
        normalized = provider_name.strip().lower()
        settings = get_settings()
        universe = load_universe()

        if normalized in {"demo", "offline"}:
            return ProviderStack(
                provider_name="demo",
                quote_provider=DemoQuoteProvider(),
                universe=universe,
                quote_source="static_catalog",
                screening_source="loaded_universe",
                mode="demo",
                notes=["Demo mode: no network calls. Quotes come from the static universe."],
            )

        if normalized in {"yahoo", "yahoo-finance", "yahoo-batched"}:
            return ProviderStack(
                provider_name="yahoo",
                quote_provider=YahooBatchedQuoteProvider(),
                universe=universe,
                quote_source="yahoo",
                screening_source="loaded_universe",
                mode="single_provider",
                notes=["Yahoo Finance batched quote endpoint — fast, no cross-validation."],
            )

        # Default + fallback: "multi" with Yahoo batched as the primary fetch
        # source and Twelve Data as the cross-validation secondary (when configured).
        return ProviderStack(
            provider_name="multi",
            quote_provider=self._build_composite(settings),
            universe=universe,
            quote_source="composite",
            screening_source="loaded_universe",
            mode="multi_provider",
            notes=[
                "Multi-provider: Yahoo batched (primary, all symbols) + Twelve Data "
                "(secondary, top-50 cross-validation in monitoring cycles)."
            ],
        )

    def _build_composite(self, settings) -> CompositeQuoteProvider:
        primary: tuple[str, QuoteProvider] = ("yahoo", YahooBatchedQuoteProvider())
        secondaries: list[tuple[str, QuoteProvider]] = []
        if settings.twelve_data_key:
            secondaries.append(("twelve_data", TwelveDataQuoteProvider(settings.twelve_data_key)))
        return CompositeQuoteProvider(primary=primary, secondaries=secondaries)


# ---------------------------------------------------------------------------
# Screening engine
# ---------------------------------------------------------------------------

_CANDIDATE_LIMIT = 400  # cap persisted/transported candidate count


class ScreeningEngine:
    def build_summary(
        self,
        stack: ProviderStack,
        profile: UserProfile | None = None,
        *,
        repo=None,
        live_tiers: set[str] | None = None,
    ) -> DiscoverySummary:
        quotes, consistency_issues = self._load_quotes(stack, repo=repo, live_tiers=live_tiers)
        enriched = self._enrich_candidates(
            [c for c in stack.universe if not _ISIN_SYMBOL.fullmatch(c.symbol)], quotes)  # no ranking without live prices
        screened = self._screen_candidates(enriched, profile)
        # Cap the persisted/UI candidate list — with a ~1000-symbol universe the
        # full screened list can be hundreds of entries, blowing up snapshot JSON.
        # 200 is plenty for the dashboard, recommendation pipeline, and alerts.
        if len(screened) > _CANDIDATE_LIMIT:
            screened = screened[:_CANDIDATE_LIMIT]

        active_sources: list[str] = []
        if isinstance(stack.quote_provider, CompositeQuoteProvider):
            active_sources = getattr(stack.quote_provider, "_active_sources", [])
        elif quotes:
            active_sources = [stack.quote_source]

        provider_status = ProviderStatus(
            provider_name=stack.provider_name,
            quote_source=stack.quote_source,
            screening_source=stack.screening_source,
            mode=stack.mode,
            fallback_used=stack.provider_name.endswith("fallback"),
            notes=stack.notes + self._coverage_notes(enriched, quotes),
            consistency_issues=consistency_issues,
            active_sources=active_sources,
        )

        return DiscoverySummary(
            provider_status=provider_status,
            universe_size=len(enriched),
            screened_count=len(screened),
            quote_coverage_count=len(quotes),
            top_movers=self._top_movers(enriched),
            candidates=screened,
        )

    def _load_quotes(
        self,
        stack: ProviderStack,
        *,
        repo=None,
        live_tiers: set[str] | None = None,
    ) -> tuple[dict[str, QuoteSnapshot], list[str]]:
        all_symbols = [c.symbol for c in stack.universe]

        if live_tiers is not None and repo is not None:
            tier_map = repo.get_symbol_tiers(all_symbols)
            live_symbols = [s for s in all_symbols if tier_map.get(s) in live_tiers]
            cached_symbols = [s for s in all_symbols if tier_map.get(s) not in live_tiers]
        else:
            live_symbols = all_symbols
            cached_symbols = []

        quotes: dict[str, QuoteSnapshot] = {}
        if live_symbols:
            try:
                quotes = stack.quote_provider.fetch_quotes(live_symbols)
            except Exception:
                return {}, ["Quote fetch failed; static catalog values used."]

        if cached_symbols and repo:
            cached_rows = repo.get_latest_price_snapshots_as_dicts(cached_symbols)
            # An older row's daily move is not today's: keep its price, drop its change.
            recent = (date.today() - timedelta(days=3)).isoformat()
            for symbol, row in cached_rows.items():
                if symbol not in quotes:
                    quotes[symbol] = QuoteSnapshot(
                        symbol=symbol,
                        latest_price=row["price"],
                        price_change_percent=row.get("change_percent")
                        if row.get("recorded_at", recent) >= recent else None,
                        price_currency=row.get("price_currency") or "USD",
                        source="db_cache",
                    )

        consistency_issues: list[str] = []
        if isinstance(stack.quote_provider, CompositeQuoteProvider):
            consistency_issues = stack.quote_provider.consistency_issues

        return quotes, consistency_issues

    def _enrich_candidates(
        self,
        candidates: list[AssetCandidate],
        quotes: dict[str, QuoteSnapshot],
    ) -> list[AssetCandidate]:
        enriched: list[AssetCandidate] = []
        for candidate in candidates:
            quote = quotes.get(candidate.symbol)
            if quote is None:
                enriched.append(candidate)
                continue
            enriched.append(
                candidate.model_copy(
                    update={
                        "latest_price": quote.latest_price,
                        "price_change_percent": quote.price_change_percent,
                        "price_currency": quote.price_currency,
                        "data_source": quote.source,
                    }
                )
            )
        return enriched

    def _screen_candidates(
        self,
        candidates: list[AssetCandidate],
        profile: UserProfile | None,
    ) -> list[AssetCandidate]:
        if profile is None:
            return candidates

        # Never brought back below, even when nothing else fits.
        candidates = [c for c in candidates
                      if not candidate_not_sold(profile, c) and not exclusions.matches(profile, c)]
        risk_limit = self._risk_limit(profile)
        screened: list[AssetCandidate] = []
        for candidate in candidates:
            if candidate.asset_type not in profile.preferred_assets:
                continue
            if profile.preferred_regions and "Global" not in candidate.regions:
                if not (set(profile.preferred_regions) & set(candidate.regions)):
                    continue
            if profile.preferred_sectors and "diversified" not in candidate.sectors:
                if not (set(profile.preferred_sectors) & set(candidate.sectors)):
                    continue
            if self._risk_rank(candidate.risk_level) > risk_limit:
                continue
            if (
                profile.max_ter_pct is not None
                and candidate.ter_pct is not None
                and candidate.ter_pct > profile.max_ter_pct
            ):
                continue
            screened.append(candidate)

        if screened:
            return screened

        asset_type_fallback = [c for c in candidates if c.asset_type in profile.preferred_assets]
        if asset_type_fallback:
            return asset_type_fallback

        return candidates

    def _risk_limit(self, profile: UserProfile) -> int:
        target = profile.suitability_profile.max_drawdown_comfort
        declared_rank = self._risk_rank(profile.risk_tolerance)
        # Hard cap only for severely risk-misaligned profiles.
        if target < 10:
            return min(declared_rank, self._risk_rank(RiskTolerance.conservative))
        if target < 20:
            return min(declared_rank, self._risk_rank(RiskTolerance.balanced))
        # For moderate drawdown comfort, allow one level above the declared tolerance
        # so a balanced user can still see growth ETFs and stocks.
        return min(declared_rank + 1, 3)

    def _risk_rank(self, risk: RiskTolerance) -> int:
        return {
            RiskTolerance.conservative: 0,
            RiskTolerance.balanced: 1,
            RiskTolerance.growth: 2,
            RiskTolerance.aggressive: 3,
        }[risk]

    def _coverage_notes(
        self,
        candidates: list[AssetCandidate],
        quotes: dict[str, QuoteSnapshot],
    ) -> list[str]:
        if not candidates:
            return ["No candidates available from the provider stack."]
        if not quotes:
            return ["Live quote enrichment unavailable; static catalog values used."]
        if len(quotes) < len(candidates):
            return [f"Live quotes available for {len(quotes)} of {len(candidates)} assets."]
        return ["Live quote enrichment covered the full universe."]

    def _top_movers(self, candidates: list[AssetCandidate]) -> list[MarketMover]:
        movers = sorted(
            [c for c in candidates if c.price_change_percent is not None],
            key=lambda c: abs(c.price_change_percent or 0.0),
            reverse=True,
        )
        return [
            MarketMover(
                symbol=c.symbol,
                name=c.name,
                move_percent=float(c.price_change_percent or 0.0),
                direction="up" if (c.price_change_percent or 0.0) >= 0 else "down",
            )
            for c in movers[:5]
        ]
