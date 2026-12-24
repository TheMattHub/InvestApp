from datetime import UTC, datetime
import copy
import json
from pathlib import Path

import httpx

from investapp.services.fundamentals import (
    YahooFundamentalsProvider,
    build_snapshot,
    parse_quote_summary,
    parse_timeseries,
)
from investapp.services.providers import YahooAuth

FIXTURES = Path(__file__).parent / "fixtures" / "yahoo"


def _load(symbol: str, kind: str) -> dict:
    return json.loads((FIXTURES / f"{symbol}_{kind}.json").read_text(encoding="utf-8"))


def _snapshot(symbol: str, summary_payload: dict | None = None, fetched_at: str = "2026-10-29T00:00:00Z"):
    summary = parse_quote_summary(symbol, summary_payload or _load(symbol, "summary"))
    annual, quarterly = parse_timeseries(_load(symbol, "timeseries"))
    return build_snapshot(symbol, summary, annual, quarterly, fetched_at)


def test_parse_stock_metrics():
    snap = _snapshot("ENI.MI")
    assert snap.kind == "stock"
    assert isinstance(snap.metrics["roe"], float)
    assert snap.sector
    assert set(snap.metrics) == {
        "pe_trailing", "pe_forward", "price_to_book", "roe", "gross_margin",
        "operating_margin", "profit_margin", "debt_to_equity", "current_ratio",
        "revenue_growth", "earnings_growth", "free_cash_flow", "market_cap",
        "target_mean_price", "recommendation_mean",
    }


def test_parse_timeseries_periods():
    annual, quarterly = parse_timeseries(_load("ENI.MI", "timeseries"))
    assert len(annual) == 4
    assert len(quarterly) >= 4
    assert [p.period_end for p in annual] == sorted(p.period_end for p in annual)
    assert [p.period_end for p in quarterly] == sorted(p.period_end for p in quarterly)
    assert annual[-1].revenue is not None


def test_no_quarterly_data_gap():
    snap = _snapshot("NPN.JO")
    assert "no_quarterly_data" in snap.data_gaps
    assert snap.quarterly == []


def test_etf_profile():
    snap = _snapshot("SWDA.L")
    assert snap.kind == "fund"
    assert len(snap.fund.top_holdings) == 10
    assert set(snap.fund.top_holdings[0]) == {"symbol", "name", "weight"}
    assert snap.fund.sector_weights
    assert snap.fund.expense_ratio is not None
    assert "no_holdings" not in snap.data_gaps


def test_missing_metric_listed_as_gap():
    payload = copy.deepcopy(_load("ENI.MI", "summary"))
    del payload["quoteSummary"]["result"][0]["financialData"]["returnOnEquity"]
    snap = _snapshot("ENI.MI", payload)
    assert snap.metrics["roe"] is None
    assert "missing:roe" in snap.data_gaps


def test_half_yearly_reporter_detected():
    snap = _snapshot("ENI.MI")
    assert snap.half_yearly_reporter is False
    half = snap.model_copy(update={"quarterly": [
        snap.quarterly[0].model_copy(update={"period_end": "2025-06-30"}),
        snap.quarterly[0].model_copy(update={"period_end": "2025-12-31"}),
    ]})
    annual, quarterly = half.annual, half.quarterly
    rebuilt = build_snapshot("X", {"kind": "stock", "metrics": {}}, annual, quarterly, "t")
    assert rebuilt.half_yearly_reporter is True


def test_content_hash_ignores_fetched_at():
    a = _snapshot("ENI.MI", fetched_at="2026-10-29T00:00:00Z")
    b = _snapshot("ENI.MI", fetched_at="2026-11-30T00:00:00Z")
    assert a.content_hash == b.content_hash
    assert a.content_hash != _snapshot("NPN.JO").content_hash


def _provider(handler) -> YahooFundamentalsProvider:
    auth = YahooAuth()
    auth._crumb = "c"
    auth._cookies = httpx.Cookies()
    return YahooFundamentalsProvider(auth=auth, transport=httpx.MockTransport(handler))


def test_fetch_404_returns_none():
    provider = _provider(lambda request: httpx.Response(404, json={}))
    assert provider.fetch("0P0000XYZ") is None


def test_fetch_returns_snapshot_from_both_endpoints():
    def handler(request: httpx.Request) -> httpx.Response:
        name = "summary" if "quoteSummary" in request.url.path else "timeseries"
        return httpx.Response(200, json=_load("ENI.MI", name))

    snap = _provider(handler).fetch("ENI.MI")
    assert snap is not None and snap.kind == "stock" and len(snap.annual) == 4


def test_fetch_refreshes_auth_once_on_401():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "getcrumb" in request.url.path:
            return httpx.Response(200, text="fresh")
        if request.url.host == "fc.yahoo.com":
            return httpx.Response(404)
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401)
        name = "summary" if "quoteSummary" in request.url.path else "timeseries"
        return httpx.Response(200, json=_load("ENI.MI", name))

    snap = _provider(handler).fetch("ENI.MI")
    assert snap is not None


# --- Task 5: storage + refresh service ---

import pytest  # noqa: E402

from investapp.config import get_settings  # noqa: E402
from investapp.models import AssetCandidate  # noqa: E402
from investapp.services.fundamentals import FundamentalsService  # noqa: E402
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, init_db  # noqa: E402


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "portfolio.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


_CAND = dict(regions=[], sectors=[], risk_level="balanced", notes="")


class _StubProvider:
    def __init__(self, snapshots: dict, raises: set | None = None) -> None:
        self.snapshots = snapshots
        self.raises = raises or set()
        self.calls: list[str] = []

    def fetch(self, symbol: str):
        self.calls.append(symbol)
        if symbol in self.raises:
            raise RuntimeError("boom")
        return self.snapshots.get(symbol)


def test_upsert_reports_change_only_on_new_hash(repo):
    snap = _snapshot("ENI.MI")
    assert repo.upsert_fundamentals(snap) is True
    assert repo.upsert_fundamentals(snap.model_copy(update={"fetched_at": "2026-11-05T00:00:00Z"})) is False
    assert repo.upsert_fundamentals(snap.model_copy(update={"content_hash": "other"})) is True
    assert repo.get_fundamentals(["ENI.MI"])["ENI.MI"].content_hash == "other"
    assert [s.symbol for s in repo.get_fundamentals_by_sector(snap.sector)] == ["ENI.MI"]


def test_refresh_skips_fresh_symbols(repo):
    fresh = _snapshot("ENI.MI").model_copy(
        update={"fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    )
    repo.upsert_fundamentals(fresh)
    provider = _StubProvider({})
    report = FundamentalsService(repo, provider).refresh(["ENI.MI"])
    assert provider.calls == []
    assert report.skipped_fresh == 1 and report.fetched == 0


def test_refresh_continues_after_failure(repo):
    provider = _StubProvider({"ENI.MI": _snapshot("ENI.MI")}, raises={"BAD"})
    report = FundamentalsService(repo, provider).refresh(["BAD", "ENI.MI"], max_workers=1)
    assert report.failed == ["BAD"]
    assert report.fetched == 1 and report.changed == 1
    assert "ENI.MI" in repo.get_fundamentals(["ENI.MI", "BAD"])


def test_refresh_records_none_as_failed(repo):
    report = FundamentalsService(repo, _StubProvider({})).refresh(["GONE"])
    assert report.failed == ["GONE"] and report.fetched == 0


def test_default_symbols_include_holdings_and_hot_tier(repo):
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "HOLD", "Holding Inc")
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "BONDX", "A bond")
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "NOCAT", "Not in catalog")
    repo.bulk_upsert_catalog([
        (AssetCandidate(asset_id="hold", symbol="HOLD", name="Holding Inc", asset_type="stock", **_CAND), "curated", []),
        (AssetCandidate(asset_id="bondx", symbol="BONDX", name="A bond", asset_type="bond", **_CAND), "curated", []),
        (AssetCandidate(asset_id="hot1", symbol="HOT1", name="Hot ETF", asset_type="etf", **_CAND), "curated", []),
        (AssetCandidate(asset_id="hotb", symbol="HOTB", name="Hot bond", asset_type="bond", **_CAND), "curated", []),
        (AssetCandidate(asset_id="cold1", symbol="COLD1", name="Cold stock", asset_type="stock", **_CAND), "curated", []),
    ])
    for symbol, tier in (("HOT1", "hot"), ("HOTB", "hot"), ("COLD1", "cold")):
        repo.set_catalog_active_tier(symbol, tier)
    symbols = FundamentalsService(repo, _StubProvider({})).default_symbols()
    assert sorted(symbols) == ["HOLD", "HOT1"]


def test_empty_fund_profile_is_still_a_fund():
    """A5: Yahoo can return fundProfile as {} for a fund with no fee data."""
    payload = {"quoteSummary": {"result": [{"fundProfile": {}}]}}
    summary = parse_quote_summary("VWCE.DE", payload)
    assert summary["kind"] == "fund"
    assert summary["fund"] is not None


def test_no_fund_profile_no_holdings_is_a_stock():
    summary = parse_quote_summary("X", {"quoteSummary": {"result": [{}]}})
    assert summary["kind"] == "stock"


# --- A14: start-up refresh -------------------------------------------------

class _FakeService:
    def __init__(self):
        self.runs = 0

    def run_weekly(self):
        self.runs += 1


def _repo(monkeypatch, tmp_path):
    from investapp.config import get_settings
    from investapp.storage import AppRepository, init_db

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "f.db"))
    get_settings.cache_clear()
    init_db()
    return AppRepository()


def test_startup_refresh_runs_once_when_table_empty(monkeypatch, tmp_path):
    from investapp.app import start_fundamentals_bootstrap

    repo = _repo(monkeypatch, tmp_path)
    svc = _FakeService()
    thread = start_fundamentals_bootstrap(repo, svc, enabled=True)
    assert thread is not None and thread.daemon
    thread.join(5)
    assert svc.runs == 1


def test_startup_refresh_skipped_when_disabled_or_populated(monkeypatch, tmp_path):
    from investapp.app import start_fundamentals_bootstrap

    repo = _repo(monkeypatch, tmp_path)
    svc = _FakeService()
    assert start_fundamentals_bootstrap(repo, svc, enabled=False) is None
    snap = _snapshot("ENI.MI")
    repo.upsert_fundamentals(snap)
    assert start_fundamentals_bootstrap(repo, svc, enabled=True) is None
    assert svc.runs == 0


# --- Tickers, and the way round a refusal ---


def test_us_assets_are_asked_for_by_yahoos_ticker():
    asked = set()

    def handler(request: httpx.Request) -> httpx.Response:
        if "quoteSummary" in request.url.path or "timeseries" in request.url.path:
            asked.add(request.url.path.rpartition("/")[2])
        name = "summary" if "quoteSummary" in request.url.path else "timeseries"
        return httpx.Response(200, json=_load("ENI.MI", name))

    snap = _provider(handler).fetch("TSLA.US")
    assert snap.symbol == "TSLA.US" and asked == {"TSLA"}


def _statements(request: httpx.Request) -> httpx.Response:
    if "finance/search" in request.url.path:
        return httpx.Response(200, json={"quotes": [{"symbol": "TSLA", "sector": "Consumer Cyclical"}]})
    assert "crumb" not in request.url.params

    def series(name: str, **points: float) -> dict:
        return {"meta": {"type": [name]}, name: [
            {"asOfDate": day.replace("_", "-")[1:], "currencyCode": "USD", "reportedValue": {"raw": value}}
            for day, value in points.items()]}

    return httpx.Response(200, json={"timeseries": {"result": [
        series("annualOperatingRevenue", d2025_12_31=100.0), series("trailingOperatingRevenue", d2026_09_30=120.0),
        series("quarterlyOperatingRevenue", d2025_09_30=25.0, d2026_09_30=30.0),
        series("trailingNetIncome", d2026_09_30=12.0), series("trailingFreeCashFlow", d2025_06_30=-5.0),
        series("annualFreeCashFlow", d2025_12_31=9.0), series("quarterlyStockholdersEquity", d2026_09_30=60.0),
        series("quarterlyTotalDebt", d2026_09_30=30.0), series("quarterlyPeRatio", d2026_09_30=20.0)]}})


def test_key_figures_from_the_statements_alone():
    snap = YahooFundamentalsProvider(transport=httpx.MockTransport(_statements)).fetch_statements("TSLA.US")
    m = snap.metrics
    assert (m["pe_trailing"], m["roe"], m["debt_to_equity"]) == (20.0, 0.2, 50.0)
    assert m["profit_margin"] == pytest.approx(0.1) and m["revenue_growth"] == pytest.approx(0.2)
    assert m["free_cash_flow"] == 9.0, "twelve months ending long ago are older than the last full year"
    assert snap.annual[0].revenue == 100.0 and snap.sector == "Consumer Cyclical" and snap.currency == "USD"
    assert "key_figures_worked_out_from_statements" in snap.data_gaps


def test_a_refusal_falls_back_to_statements_but_keeps_full_figures(monkeypatch, tmp_path):
    from investapp.services import yahoo_health

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    repo = AppRepository()
    full = _snapshot("ENI.MI", fetched_at="2026-01-01T00:00:00Z")
    repo.upsert_fundamentals(full)

    class Refusing:
        asked = []

        def fetch(self, symbol):
            raise yahoo_health.YahooRefused(429)

        def fetch_statements(self, symbol):
            self.asked.append(symbol)
            return _snapshot("ENI.MI").model_copy(update={"symbol": symbol})

    report = FundamentalsService(repo, Refusing()).refresh(["ENI.MI", "TSLA.US"])
    assert Refusing.asked == ["TSLA.US"] and report.fetched == 1 and report.failed == ["ENI.MI"]
    assert repo.get_fundamentals(["ENI.MI"])["ENI.MI"].fetched_at == full.fetched_at
