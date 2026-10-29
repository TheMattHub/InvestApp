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
