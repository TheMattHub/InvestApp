"""Company fundamentals and ETF profiles from Yahoo (quoteSummary + timeseries).

Parsing is split from fetching: ``parse_*`` and ``build_snapshot`` are pure so
they can be tested against saved fixtures; only ``YahooFundamentalsProvider``
touches the network.
"""
from __future__ import annotations

import hashlib
import json
import logging
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx

from investapp.models import (
    FundamentalsRefreshReport,
    FundamentalsSnapshot,
    FundProfile,
    PeriodFigures,
)
from investapp.services import yahoo_health
from investapp.services.providers import YahooAuth, _to_yahoo_symbol

logger = logging.getLogger(__name__)

_SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}"
_TIMESERIES_URL = "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}"
_SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
# summaryDetail is the only source of trailingPE and marketCap; deriving them
# from price/EPS is wrong when the listing currency differs from the reporting
# currency (e.g. JSE quotes in ZAc, reports in ZAR).
_MODULES = "summaryDetail,financialData,defaultKeyStatistics,summaryProfile,topHoldings,fundProfile"
# Yahoo leaves TotalRevenue empty for many companies and fills OperatingRevenue instead.
_TS_ATTR = {"TotalRevenue": "revenue", "OperatingRevenue": "revenue", "NetIncome": "net_income",
            "FreeCashFlow": "free_cash_flow"}
_TS_TYPES = ",".join(f"{p}{f}" for p in ("annual", "quarterly") for f in _TS_ATTR)

# The rest of the statements, asked for only when Yahoo refuses the key figures (fetch_statements).
_STATEMENT_FIELDS = ("OperatingRevenue", "NetIncome", "GrossProfit", "OperatingIncome", "FreeCashFlow",
                     "StockholdersEquity", "TotalDebt", "CurrentAssets", "CurrentLiabilities", "PeRatio", "PbRatio")
_STATEMENT_TYPES = ",".join(f"{p}{f}" for p in ("annual", "quarterly", "trailing") for f in _STATEMENT_FIELDS)
_STATEMENTS_ONLY = "key_figures_worked_out_from_statements"
_CURRENT = timedelta(days=200)  # half-yearly reporters publish that far apart

# metric name -> (module, Yahoo key)
_STOCK_METRICS = {
    "pe_trailing": ("summaryDetail", "trailingPE"),
    "pe_forward": ("defaultKeyStatistics", "forwardPE"),
    "price_to_book": ("defaultKeyStatistics", "priceToBook"),
    "roe": ("financialData", "returnOnEquity"),
    "gross_margin": ("financialData", "grossMargins"),
    "operating_margin": ("financialData", "operatingMargins"),
    "profit_margin": ("financialData", "profitMargins"),
    "debt_to_equity": ("financialData", "debtToEquity"),
    "current_ratio": ("financialData", "currentRatio"),
    "revenue_growth": ("financialData", "revenueGrowth"),
    "earnings_growth": ("financialData", "earningsGrowth"),
    "free_cash_flow": ("financialData", "freeCashflow"),
    "market_cap": ("summaryDetail", "marketCap"),
    "target_mean_price": ("financialData", "targetMeanPrice"),
    "recommendation_mean": ("financialData", "recommendationMean"),
}
_ASSET_MIX = {"cashPosition": "cash", "stockPosition": "stock", "bondPosition": "bond", "otherPosition": "other"}


def _raw(value) -> float | None:
    """Yahoo numbers are {"raw": 0.12, "fmt": "12%"}; an empty object means no data."""
    if isinstance(value, dict):
        value = value.get("raw")
    return float(value) if isinstance(value, (int, float)) else None


def parse_quote_summary(symbol: str, payload: dict) -> dict:
    """Return ``{kind, sector, industry, country, currency, metrics, fund}``."""
    try:
        result = payload["quoteSummary"]["result"][0] or {}
    except (KeyError, IndexError, TypeError):
        result = {}

    profile = result.get("summaryProfile") or {}
    top = result.get("topHoldings") or {}
    fund_profile = result.get("fundProfile")
    holdings = [
        {"symbol": h.get("symbol"), "name": h.get("holdingName"), "weight": _raw(h.get("holdingPercent"))}
        for h in top.get("holdings") or []
    ]

    fund = None
    # `is not None`: Yahoo may send fundProfile as {} for a fund with no fee data.
    if holdings or fund_profile is not None:
        stats = result.get("defaultKeyStatistics") or {}
        fees = (fund_profile or {}).get("feesExpensesInvestment") or {}
        expense = _raw(fees.get("annualReportExpenseRatio"))
        if expense is None:
            expense = _raw(stats.get("annualReportExpenseRatio"))
        weights = {}
        for entry in top.get("sectorWeightings") or []:
            for name, value in entry.items():
                if (weight := _raw(value)) is not None:
                    weights[name] = weight
        fund = FundProfile(
            expense_ratio=expense,
            total_assets=_raw(stats.get("totalAssets")),
            family=(fund_profile or {}).get("family") or stats.get("fundFamily"),
            top_holdings=holdings,
            sector_weights=weights,
            asset_mix={label: v for key, label in _ASSET_MIX.items() if (v := _raw(top.get(key))) is not None},
        )

    metrics = {
        name: _raw((result.get(module) or {}).get(key))
        for name, (module, key) in _STOCK_METRICS.items()
    }
    return {
        "kind": "fund" if fund else "stock",
        "sector": profile.get("sector"),
        "industry": profile.get("industry"),
        "country": profile.get("country"),
        "currency": (result.get("financialData") or {}).get("financialCurrency"),
        "metrics": {} if fund else metrics,
        "fund": fund,
    }


def parse_timeseries(payload: dict) -> tuple[list[PeriodFigures], list[PeriodFigures]]:
    """Merge the per-type series into (annual, quarterly) lists, ascending by period."""
    try:
        results = payload["timeseries"]["result"] or []
    except (KeyError, TypeError):
        results = []

    buckets: dict[str, dict[str, PeriodFigures]] = {"annual": {}, "quarterly": {}}
    for series in results:
        series_type = ((series.get("meta") or {}).get("type") or [""])[0]
        for prefix, bucket in buckets.items():
            field = series_type[len(prefix):] if series_type.startswith(prefix) else None
            if field not in _TS_ATTR:
                continue
            for point in series.get(series_type) or []:
                if not point or not point.get("asOfDate"):
                    continue
                period = bucket.setdefault(point["asOfDate"], PeriodFigures(period_end=point["asOfDate"]))
                value = _raw(point.get("reportedValue"))
                if field == "OperatingRevenue" and period.revenue is not None or value is None:
                    continue  # total revenue wins, in whichever order they arrive
                setattr(period, _TS_ATTR[field], value)
    return (
        [buckets["annual"][k] for k in sorted(buckets["annual"])],
        [buckets["quarterly"][k] for k in sorted(buckets["quarterly"])],
    )


def metrics_from_statements(payload: dict) -> tuple[dict[str, float | None], str | None]:
    """(key figures, currency) worked out from the published statements, in the units Yahoo's own
    key figures use. P/E and P/B are Yahoo's, at the end of the last reported quarter."""
    series: dict[str, dict[str, float]] = {}
    currency = None
    for result in ((payload.get("timeseries") or {}).get("result") or []):
        name = ((result.get("meta") or {}).get("type") or [""])[0]
        for point in result.get(name) or []:
            if point and point.get("asOfDate") and (value := _raw(point.get("reportedValue"))) is not None:
                series.setdefault(name, {})[point["asOfDate"]] = value
                currency = currency or point.get("currencyCode")
    newest = max((max(v) for v in series.values()), default=None)
    if newest is None:
        return {}, None
    oldest_current = (date.fromisoformat(newest) - _CURRENT).isoformat()

    def last(field: str, *periods: str) -> float | None:
        for period in periods:
            points = series.get(period + field) or {}
            if points and (day := max(points)) >= oldest_current:
                return points[day]
        return None

    def flow(field: str) -> float | None:
        """Twelve months: up to the last quarter, else the last full year."""
        value = last(field, "trailing")
        annual = series.get(f"annual{field}")
        return value if value is not None or not annual else annual[max(annual)]

    def ratio(a: float | None, b: float | None) -> float | None:
        return a / b if a is not None and b is not None and b > 0 else None

    def growth(field: str) -> float | None:
        """The last quarter against the same quarter a year before."""
        points = series.get(f"quarterly{field}") or {}
        if not points:
            return None
        day = date.fromisoformat(max(points))
        before = [v for d, v in points.items() if abs((day - date.fromisoformat(d)).days - 365) <= 10]
        change = ratio(points[max(points)], before[0]) if before else None
        return None if change is None else change - 1

    revenue, income = flow("OperatingRevenue"), flow("NetIncome")
    equity = last("StockholdersEquity", "quarterly", "annual")
    debt = ratio(last("TotalDebt", "quarterly", "annual"), equity)
    metrics = dict.fromkeys(_STOCK_METRICS) | {
        "pe_trailing": last("PeRatio", "quarterly"),
        "price_to_book": last("PbRatio", "quarterly"),
        "roe": ratio(income, equity),
        "gross_margin": ratio(flow("GrossProfit"), revenue),
        "operating_margin": ratio(flow("OperatingIncome"), revenue),
        "profit_margin": ratio(income, revenue),
        "debt_to_equity": None if debt is None else debt * 100,
        "current_ratio": ratio(last("CurrentAssets", "quarterly", "annual"),
                               last("CurrentLiabilities", "quarterly", "annual")),
        "revenue_growth": growth("OperatingRevenue"),
        "earnings_growth": growth("NetIncome"),
        "free_cash_flow": flow("FreeCashFlow"),
    }
    return metrics, currency


def _is_half_yearly(quarterly: list[PeriodFigures]) -> bool:
    if len(quarterly) < 2:
        return False
    dates = [date.fromisoformat(p.period_end) for p in quarterly]
    return statistics.median((b - a).days for a, b in zip(dates, dates[1:])) > 120


def build_snapshot(
    symbol: str,
    summary: dict,
    annual: list[PeriodFigures],
    quarterly: list[PeriodFigures],
    fetched_at: str,
) -> FundamentalsSnapshot:
    kind = summary.get("kind", "stock")
    metrics = summary.get("metrics", {})
    fund = summary.get("fund")

    gaps = [f"missing:{name}" for name, value in metrics.items() if value is None]
    if not quarterly:
        gaps.append("no_quarterly_data")
    if len(annual) < 3:
        gaps.append("short_history")
    if kind == "fund" and not (fund and fund.top_holdings):
        gaps.append("no_holdings")

    # fetched_at is excluded so an unchanged refresh hashes identically.
    hashed = {
        "metrics": metrics,
        "annual": [p.model_dump() for p in annual],
        "quarterly": [p.model_dump() for p in quarterly],
        "fund": fund.model_dump() if fund else None,
    }
    return FundamentalsSnapshot(
        symbol=symbol,
        fetched_at=fetched_at,
        kind=kind,
        sector=summary.get("sector"),
        industry=summary.get("industry"),
        country=summary.get("country"),
        currency=summary.get("currency"),
        metrics=metrics,
        annual=annual,
        quarterly=quarterly,
        fund=fund,
        data_gaps=gaps,
        half_yearly_reporter=_is_half_yearly(quarterly),
        content_hash=hashlib.sha256(json.dumps(hashed, sort_keys=True).encode()).hexdigest(),
    )


class YahooFundamentalsProvider:
    def __init__(self, auth: YahooAuth | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self._auth = auth or YahooAuth()
        self._transport = transport  # tests inject httpx.MockTransport

    def _get(self, client: httpx.Client, url: str, params: dict) -> dict | None:
        """GET with the crumb; a 401 refreshes auth once. None on a failure; YahooRefused when
        Yahoo will not serve us, which says nothing about the symbol."""
        for attempt in (0, 1):
            try:
                response = client.get(
                    url,
                    params={**params, "crumb": self._auth.crumb or ""},
                    headers={"User-Agent": self._auth.user_agent},
                )
                if response.status_code == 401 and attempt == 0 and self._auth.ensure(client, force=True):
                    continue
                if response.status_code in yahoo_health.REFUSAL_STATUS:
                    raise yahoo_health.YahooRefused(response.status_code)
                if response.status_code != 200:
                    return None
                return response.json()
            except yahoo_health.YahooRefused:
                raise
            except Exception:
                logger.debug("Yahoo fundamentals request failed: %s", url, exc_info=True)
                return None
        return None

    def fetch(self, symbol: str) -> FundamentalsSnapshot | None:
        """Snapshot for one symbol; None on 404 or when Yahoo returns nothing usable.
        Raises YahooRefused rather than return half a snapshot, which would replace a full one."""
        now = int(time.time())
        yahoo = _to_yahoo_symbol(symbol)  # the lists say TSLA.US, Yahoo says TSLA
        with httpx.Client(timeout=15.0, follow_redirects=True, transport=self._transport) as client:
            if not self._auth.ensure(client):
                if (status := yahoo_health.token_refusal()) is not None:
                    raise yahoo_health.YahooRefused(status)
                return None
            summary_payload = self._get(client, _SUMMARY_URL.format(symbol=yahoo), {"modules": _MODULES})
            ts_payload = self._get(
                client,
                _TIMESERIES_URL.format(symbol=yahoo),
                {"type": _TS_TYPES, "period1": now - 5 * 365 * 86400, "period2": now},
            )
        summary = parse_quote_summary(symbol, summary_payload or {})
        annual, quarterly = parse_timeseries(ts_payload or {})
        has_summary = summary["fund"] is not None or any(v is not None for v in summary["metrics"].values())
        if not (has_summary or annual or quarterly):
            return None
        fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        return build_snapshot(symbol, summary, annual, quarterly, fetched_at)

    def fetch_statements(self, symbol: str) -> FundamentalsSnapshot | None:
        """A company's snapshot from its published statements alone, which Yahoo hands out without
        the token it sometimes refuses. None for funds, which publish none."""
        now = int(time.time())
        yahoo = _to_yahoo_symbol(symbol)
        headers = {"User-Agent": self._auth.user_agent}
        with httpx.Client(timeout=15.0, follow_redirects=True, transport=self._transport) as client:
            response = client.get(
                _TIMESERIES_URL.format(symbol=yahoo), headers=headers,
                params={"type": _STATEMENT_TYPES, "period1": now - 5 * 365 * 86400, "period2": now})
            if response.status_code in yahoo_health.REFUSAL_STATUS:
                raise yahoo_health.YahooRefused(response.status_code)
            if response.status_code != 200:
                return None
            payload = response.json()
            annual, quarterly = parse_timeseries(payload)
            if not (annual or quarterly):
                return None
            about: dict = {}
            try:
                found = client.get(_SEARCH_URL, headers=headers,
                                   params={"q": yahoo, "quotesCount": 5, "newsCount": 0}).json()["quotes"]
                about = next((q for q in found if q.get("symbol") == yahoo), {})
            except Exception:
                logger.debug("Yahoo search failed for %s", yahoo, exc_info=True)
        metrics, currency = metrics_from_statements(payload)
        summary = {"kind": "stock", "sector": about.get("sector"), "industry": about.get("industry"),
                   "currency": currency, "metrics": metrics}
        fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        snapshot = build_snapshot(symbol, summary, annual, quarterly, fetched_at)
        snapshot.data_gaps += [_STATEMENTS_ONLY, "valuation_at_last_quarter_end"]
        return snapshot


_FUNDAMENTALS_TYPES = {"stock", "etf"}


class FundamentalsService:
    def __init__(self, repo, provider: YahooFundamentalsProvider | None = None) -> None:
        self._repo = repo
        self._provider = provider or YahooFundamentalsProvider()

    def default_symbols(self) -> list[str]:
        """Holdings + watchlist + hot tier, stocks and ETFs only, de-duplicated."""
        from investapp.storage import DEFAULT_PROFILE_ID

        entries = self._repo.get_watchlist(DEFAULT_PROFILE_ID)
        types: dict[str, str] = {e.symbol: "" for e in entries}  # symbol -> asset_type
        # Manual holdings carry their own asset type; the catalog covers the rest.
        by_entry = {e.entry_id: e.symbol for e in entries}
        for entry_id, meta in self._repo.get_all_holding_metadata(DEFAULT_PROFILE_ID).items():
            if meta.asset_type and entry_id in by_entry:
                types[by_entry[entry_id]] = meta.asset_type
        types.update(self._repo.get_catalog_asset_types([s for s, t in types.items() if not t]))
        selected = [s for s, t in types.items() if t in _FUNDAMENTALS_TYPES]
        selected += [
            c.symbol for c in self._repo.load_active_catalog(tier="hot") if c.asset_type in _FUNDAMENTALS_TYPES
        ]
        return list(dict.fromkeys(selected))

    def refresh(self, symbols: list[str], max_age_days: int = 7, max_workers: int = 4) -> FundamentalsRefreshReport:
        symbols = list(dict.fromkeys(symbols))
        stale = self._repo.get_stale_fundamentals_symbols(symbols, max_age_days)
        report = FundamentalsRefreshReport(skipped_fresh=len(symbols) - len(stale))

        refusals: list[int] = []

        def fetch(symbol: str) -> FundamentalsSnapshot | None:
            if yahoo_health.TOO_MANY_REQUESTS in refusals:  # more requests would prolong it
                refusals.append(yahoo_health.TOO_MANY_REQUESTS)
                return None
            try:
                return self._provider.fetch(symbol)
            except yahoo_health.YahooRefused as exc:
                refusals.append(exc.status)
                return None
            except Exception:
                logger.warning("Fundamentals fetch failed for %s", symbol, exc_info=True)
                return None

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(fetch, stale))
        if refusals:
            results = self._from_statements(stale, results, max_workers)
        for symbol, snapshot in zip(stale, results):
            if snapshot is None:
                report.failed.append(symbol)
                continue
            report.fetched += 1
            if self._repo.upsert_fundamentals(snapshot):
                report.changed += 1
        report.refused = len(refusals)
        if refusals or report.fetched:
            yahoo_health.report(yahoo_health.FUNDAMENTALS, refusals[0] if refusals else None,
                                refused=len(refusals), total=len(stale))
        return report

    def _from_statements(
        self, symbols: list[str], results: list[FundamentalsSnapshot | None], max_workers: int,
    ) -> list[FundamentalsSnapshot | None]:
        """Fill in for the symbols Yahoo refused. Full figures already stored stay, though old."""
        stored = self._repo.get_fundamentals(symbols)
        stopped = False

        def fill(symbol: str, snapshot: FundamentalsSnapshot | None) -> FundamentalsSnapshot | None:
            nonlocal stopped
            old = stored.get(symbol)
            if snapshot is not None or stopped or (old and _STATEMENTS_ONLY not in old.data_gaps):
                return snapshot
            try:
                return self._provider.fetch_statements(symbol)
            except yahoo_health.YahooRefused:
                stopped = True
            except Exception:
                logger.warning("Statements fetch failed for %s", symbol, exc_info=True)
            return None

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            return list(pool.map(fill, symbols, results))

    def run_weekly(self) -> FundamentalsRefreshReport:
        report = self.refresh(self.default_symbols())
        logger.info(
            "refresh_fundamentals: fetched=%d changed=%d failed=%d refused=%d skipped_fresh=%d",
            report.fetched, report.changed, len(report.failed), report.refused, report.skipped_fresh,
        )
        return report
