"""Macro-economic data providers.

Both providers are free and require no API key:
  - FRED (Federal Reserve Economic Data): US rates, inflation, yields
  - ECB Data Portal: European rates and EUR/USD exchange rate
"""
import csv
import time
from dataclasses import dataclass, field
from io import StringIO
from threading import Lock, Thread

import httpx

from investapp.models import MacroDataPoint

# ---------------------------------------------------------------------------
# FRED  (Federal Reserve Economic Data)
# ---------------------------------------------------------------------------

_FRED_SERIES: list[tuple[str, str, str]] = [
    # (series_id, human name, unit)
    ("FEDFUNDS",  "Fed Funds Rate",        "% p.a."),
    ("DGS10",     "US 10Y Treasury Yield", "% p.a."),
    ("DGS2",      "US 2Y Treasury Yield",  "% p.a."),
    ("CPIAUCSL",  "US CPI (level)",        "index"),
    ("VIXCLS",    "VIX (Volatility Index)","pts"),
]


class FREDMacroProvider:
    """Pulls the latest observation for each FRED series via the public CSV graph endpoint."""

    base_url = "https://fred.stlouisfed.org/graph/fredgraph.csv"

    def fetch(self) -> list[MacroDataPoint]:
        results: list[MacroDataPoint] = []
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            for series_id, name, unit in _FRED_SERIES:
                point = self._fetch_series(client, series_id, name, unit)
                if point is not None:
                    results.append(point)
        return results

    def _fetch_series(
        self,
        client: httpx.Client,
        series_id: str,
        name: str,
        unit: str,
    ) -> MacroDataPoint | None:
        try:
            response = client.get(self.base_url, params={"id": series_id})
            response.raise_for_status()
            rows = list(csv.DictReader(StringIO(response.text)))
            # FRED renamed the date column from "DATE" to "observation_date" in 2024;
            # accept either so the parser survives future renames.
            date_key = "observation_date" if rows and "observation_date" in rows[0] else "DATE"
            valid = [r for r in rows if r.get(date_key) and r.get(series_id) and r[series_id] != "."]
            if not valid:
                return None
            latest = valid[-1]
            return MacroDataPoint(
                name=name,
                value=latest[series_id],
                date=latest[date_key],
                unit=unit,
                source="FRED",
            )
        except Exception:
            return None


# ---------------------------------------------------------------------------
# ECB Data Portal
# ---------------------------------------------------------------------------

@dataclass
class _ECBSeries:
    flow_ref: str
    key: str
    name: str
    unit: str


_ECB_SERIES: list[_ECBSeries] = [
    _ECBSeries(
        flow_ref="FM",
        key="B.U2.EUR.4F.KR.MRR_FR.LEV",
        name="ECB Main Refinancing Rate",
        unit="% p.a.",
    ),
    _ECBSeries(
        flow_ref="EXR",
        key="D.USD.EUR.SP00.A",
        name="EUR/USD Exchange Rate",
        unit="USD per EUR",
    ),
    _ECBSeries(
        flow_ref="ILM",
        key="M.U2.EUR.4F.KR.EUR_RT_MM.ZV.D",
        name="EURIBOR 3M",
        unit="% p.a.",
    ),
]


class ECBMacroProvider:
    """Fetches macro indicators from the ECB Data Portal REST API. No key needed."""

    base_url = "https://data-api.ecb.europa.eu/service/data"

    def fetch(self) -> list[MacroDataPoint]:
        results: list[MacroDataPoint] = []
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            for series in _ECB_SERIES:
                point = self._fetch_series(client, series)
                if point is not None:
                    results.append(point)
        return results

    def _fetch_series(
        self,
        client: httpx.Client,
        series: _ECBSeries,
    ) -> MacroDataPoint | None:
        try:
            url = f"{self.base_url}/{series.flow_ref}/{series.key}"
            response = client.get(
                url,
                params={"format": "csvdata", "lastNObservations": "1"},
                headers={"Accept": "text/csv"},
            )
            response.raise_for_status()
            rows = list(csv.DictReader(StringIO(response.text)))
            valid = [
                r for r in rows
                if r.get("OBS_VALUE") and r["OBS_VALUE"] not in {"", "NaN", "."}
            ]
            if not valid:
                return None
            latest = valid[-1]
            date = latest.get("TIME_PERIOD", latest.get("time_period", ""))
            return MacroDataPoint(
                name=series.name,
                value=f"{float(latest['OBS_VALUE']):.4g}",
                date=date,
                unit=series.unit,
                source="ECB",
            )
        except Exception:
            return None


# ---------------------------------------------------------------------------
# MacroService — combines both providers
# ---------------------------------------------------------------------------

_MACRO_CACHE_TTL_SECONDS = 3600  # 1 hour — macro indicators move daily at most


@dataclass
class _CachedMacro:
    items: list[MacroDataPoint]
    fetched_at: float = field(default_factory=time.time)

    def is_fresh(self, ttl: float = _MACRO_CACHE_TTL_SECONDS) -> bool:
        return (time.time() - self.fetched_at) < ttl


class MacroService:
    """Fetches macro context from FRED and ECB. Both are free, no API key.
    Returns an empty list on any network failure so it never blocks the main cycle.
    Results are cached in memory for 1 hour, shared by every instance, so neither the
    dashboard nor the other callers re-hit the upstream APIs."""

    _cache: _CachedMacro | None = None
    _cache_lock = Lock()
    _refreshing = Lock()  # held while latest() refreshes in the background

    def __init__(self) -> None:
        self._fred = FREDMacroProvider()
        self._ecb = ECBMacroProvider()

    def latest(self) -> list[MacroDataPoint]:
        """The last known figures at once, however old. Stale ones are refreshed in the background."""
        with MacroService._cache_lock:
            cached = MacroService._cache
        if (cached is None or not cached.is_fresh()) and MacroService._refreshing.acquire(blocking=False):
            Thread(target=self._refresh, daemon=True, name="macro-refresh").start()
        return list(cached.items) if cached is not None else []

    def _refresh(self) -> None:
        try:
            self.get_context()
        finally:
            MacroService._refreshing.release()

    def get_context(self) -> list[MacroDataPoint]:
        with MacroService._cache_lock:
            if MacroService._cache is not None and MacroService._cache.is_fresh():
                return list(MacroService._cache.items)

        results: list[MacroDataPoint] = []
        try:
            results.extend(self._fred.fetch())
        except Exception:
            pass
        try:
            results.extend(self._ecb.fetch())
        except Exception:
            pass

        with MacroService._cache_lock:
            if not results and MacroService._cache is not None:
                results = list(MacroService._cache.items)  # an outage must not blank known figures
            MacroService._cache = _CachedMacro(items=list(results))
        return results
