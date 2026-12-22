"""Scorecard: settling AI views at their horizon, and the per-source summary."""
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.config import get_settings
from investapp.services import fx
from investapp.services.analysis import scorecard
from investapp.services.analysis.scorecard import (
    SettlementService,
    direction,
    due_day,
    hit_rate_range,
    independent_views,
    summary,
)
from investapp.services.providers import YahooQuoteProvider
from investapp.storage import AppRepository, get_connection, init_db

# Bound at import: conftest replaces the module attribute so the scheduler never runs it.
run_job = scorecard.run_settlement_job

START = date(2026, 1, 5)
DUE = START + timedelta(days=365)
AFTER = DUE + timedelta(days=1)
LATE = DUE + timedelta(days=31)


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "score.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


class FakePrices:
    """{symbol: (currency, {date: price})}; an exception value is raised instead."""

    def __init__(self, series):
        self.series, self.calls = series, []

    def fetch_historical_prices(self, symbol, start, end, *, raise_errors, adjusted):
        assert raise_errors and adjusted
        self.calls.append(symbol)
        entry = self.series.get(symbol, ("USD", {}))
        if isinstance(entry, Exception):
            raise entry
        currency, prices = entry
        return [{"symbol": symbol, "recorded_at": d.isoformat(), "price": p,
                 "price_currency": currency}
                for d, p in sorted(prices.items()) if start <= d.isoformat() <= end]


class FakeFx:
    def __init__(self, rates=None):
        self.rates = rates or {}

    def rate_on(self, currency, base, day):
        return self.rates.get((currency, base, day))


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.test")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(status, request=request))


def _span(first, last, currency="USD", start=START, end=DUE):
    return currency, {start: first, end: last}


def _add(repo, symbol="AAPL", conviction=0.6, **kw) -> int:
    row = {"symbol": symbol, "source": "blend", "rating": None, "conviction": conviction,
           "horizon_days": 252, "benchmark": "CSPX.L", "price_at_decision": 100.0,
           "benchmark_price": 100.0, "created_at": f"{START}T09:00:00+00:00"}
    return repo.insert_ai_decision({**row, **kw})


def _run(repo, series, today=AFTER, rates=None):
    prices = FakePrices(series)
    return run_job(repo, SettlementService(repo, prices, FakeFx(rates)), today), prices


def _row(repo, decision_id):
    with get_connection() as conn:
        return conn.execute("SELECT * FROM ai_decisions WHERE decision_id = ?",
                            (decision_id,)).fetchone()


def test_horizon_is_trading_days():
    assert due_day("2026-01-05T09:00:00+00:00", 252) == date(2027, 1, 5)
    assert due_day("2026-01-05T09:00:00+00:00", 126) == START + timedelta(days=182)
    assert due_day("2026-01-05T23:30:00-05:00", 252) == date(2027, 1, 6)  # UTC day
    assert due_day("2026-01-05", None) is None and due_day("junk", 252) is None


def test_direction_uses_rating_thresholds():
    assert [direction(c, None) for c in (0.5, 0.15, 0.1, 0.0, -0.1, -0.15, -0.9)] == \
        [1, 1, 0, 0, 0, -1, -1]
    assert direction(None, "Sell") == -1 and direction(None, None) == 0


def test_settles_with_excess_return_against_stored_benchmark(repo):
    i = _add(repo)
    counts, _ = _run(repo, {"AAPL": _span(50, 60), "CSPX.L": _span(200, 220)})
    assert counts == {"due": 1, "scored": 1, "unscored": 0, "waiting": 0}
    row = _row(repo, i)
    assert row["excess_return"] == pytest.approx(0.10)
    assert row["settled_at"] and row["settlement_note"] is None
    # The logged prices are evidence and stay untouched (100 here vs 50 refetched: a split).
    assert row["price_at_decision"] == 100.0
    job = repo.get_last_job_run("settle_ai_views")
    assert job.status == "success" and "1 AI views scored" in job.result["message"]


def test_not_due_until_the_horizon_day_is_over(repo):
    i = _add(repo)
    counts, prices = _run(repo, {"AAPL": _span(50, 60), "CSPX.L": _span(1, 1)}, today=DUE)
    assert counts is None and prices.calls == [] and _row(repo, i)["settled_at"] is None
    assert repo.get_last_job_run("settle_ai_views") is None


def test_never_settles_twice(repo):
    i = _add(repo)
    _run(repo, {"AAPL": _span(50, 60), "CSPX.L": _span(1, 1)})
    before = _row(repo, i)
    counts, _ = _run(repo, {"AAPL": _span(50, 500), "CSPX.L": _span(1, 1)}, today=LATE)
    assert counts is None
    assert repo.settle_ai_decision(i, 9.0) is False
    assert _row(repo, i) == before


def test_overlapping_runs_count_a_row_once(repo):
    i = _add(repo)
    series = {"AAPL": _span(50, 60), "CSPX.L": _span(1, 1)}
    slow = SettlementService(repo, FakePrices(series), FakeFx())
    rows = slow.due(AFTER)
    _run(repo, series)
    assert slow.settle(rows, AFTER)["scored"] == 0
    assert _row(repo, i)["excess_return"] == pytest.approx(0.2)


def test_weekend_uses_the_previous_close_but_not_a_stale_one(repo):
    ok, stale = _add(repo), _add(repo, "OLD")
    friday = timedelta(days=3)
    series = {"AAPL": _span(10, 12, start=START - friday, end=DUE - friday),
              "OLD": _span(10, 12, end=DUE - timedelta(days=11)), "CSPX.L": _span(10, 11)}
    counts, _ = _run(repo, series)
    assert counts["scored"] == 1 and counts["waiting"] == 1
    assert _row(repo, ok)["excess_return"] == pytest.approx(0.1)
    assert _row(repo, stale)["settled_at"] is None


def test_currency_is_converted_into_the_benchmarks(repo):
    i = _add(repo, "MC.PA")
    rates = {("EUR", "USD", START): 1.0, ("EUR", "USD", DUE): 1.1}
    _run(repo, {"MC.PA": _span(100, 110, "EUR"), "CSPX.L": _span(100, 100)}, rates=rates)
    assert _row(repo, i)["excess_return"] == pytest.approx(0.21)


def test_pence_and_pounds_need_no_rate(repo):
    i = _add(repo, "VOD.L", benchmark="X.L")
    _run(repo, {"VOD.L": _span(100, 110, "GBp"), "X.L": _span(1, 1, "GBP")})
    assert _row(repo, i)["excess_return"] == pytest.approx(0.1)


@pytest.mark.parametrize(("series", "note"), [
    ({"CSPX.L": _span(1, 1)}, "no_price"),
    ({"AAPL": _http_error(404), "CSPX.L": _span(1, 1)}, "no_price"),
    ({"AAPL": _span(1, 2)}, "no_benchmark_price"),
    ({"AAPL": _span(1, 2, "EUR"), "CSPX.L": _span(1, 1)}, "no_fx_rate"),
])
def test_missing_data_waits_then_closes_without_a_score(repo, series, note):
    i = _add(repo)
    assert _run(repo, series)[0]["waiting"] == 1
    assert _row(repo, i)["settled_at"] is None
    assert _run(repo, series, today=LATE)[0]["unscored"] == 1
    row = _row(repo, i)
    assert row["settled_at"] and row["excess_return"] is None and row["settlement_note"] == note


@pytest.mark.parametrize("error", [httpx.ConnectError("down"), _http_error(429), _http_error(503)])
def test_outage_never_closes_a_view_and_stops_early(repo, error):
    symbols = ["A", "B", "C", "D", "E"]
    ids = [_add(repo, s) for s in symbols]
    counts, prices = _run(repo, dict.fromkeys(symbols, error), today=LATE)
    assert counts["waiting"] == 5 and prices.calls == ["A", "B", "C"]
    assert all(_row(repo, i)["settled_at"] is None for i in ids)


def test_fx_outage_never_closes_a_view(repo, monkeypatch):
    i = _add(repo)
    monkeypatch.setattr(fx, "cooling_down", lambda: True)
    series = {"AAPL": _span(1, 2, "EUR"), "CSPX.L": _span(1, 1)}
    assert _run(repo, series, today=LATE)[0]["waiting"] == 1
    assert _row(repo, i)["settled_at"] is None


def test_benchmark_itself_and_missing_horizon_close_without_prices(repo):
    same, none = _add(repo, "CSPX.L"), _add(repo, horizon_days=None)
    counts, prices = _run(repo, {})
    assert counts["unscored"] == 2 and prices.calls == []
    assert _row(repo, same)["settlement_note"] == "is_benchmark"
    assert _row(repo, none)["settlement_note"] == "no_horizon"


def test_each_symbol_is_fetched_once(repo):
    later = START + timedelta(days=7)
    _add(repo)
    _add(repo, source="garp")
    _add(repo, created_at=f"{later}T09:00:00+00:00")
    end = DUE + timedelta(days=7)
    series = {s: ("USD", {START: 1, later: 1, DUE: 2, end: 2}) for s in ("AAPL", "CSPX.L")}
    counts, prices = _run(repo, series, today=end + timedelta(days=1))
    assert counts["scored"] == 3 and sorted(prices.calls) == ["AAPL", "CSPX.L"]


def test_unexpected_error_is_recorded_as_a_failed_run(repo):
    _add(repo)
    assert _run(repo, {"AAPL": RuntimeError("boom")})[0] is None
    assert repo.get_last_job_run("settle_ai_views").status == "failed"


def test_summary_signs_returns_by_side_and_keeps_neutral_views_out(repo):
    for symbol, conviction, excess in [("A", 0.6, 0.10), ("A", 0.6, -0.04), ("B", -0.6, -0.06),
                                       ("C", 0.0, 0.50), ("D", 0.6, 0.0)]:
        repo.settle_ai_decision(_add(repo, symbol, conviction), excess)
    repo.settle_ai_decision(_add(repo, "E"), None, "no_price")
    _add(repo, "F")
    _add(repo, "G", source="garp", horizon_days=126)
    out = summary(repo)
    blend, garp = out["sources"]
    assert blend == {"source": "blend", "pending": 1, "scored": 4, "hits": 2, "no_direction": 1,
                     "unscored": 1, "assets": 3, "hit_rate": 0.5,
                     "avg_excess_return": pytest.approx(0.03),
                     # A counts twice for one outcome: 4 views on 3 assets are worth 16 / 6.
                     "independent": pytest.approx(16 / 6),
                     "hit_rate_low": pytest.approx(0.1167, abs=1e-3),
                     "hit_rate_high": pytest.approx(0.8833, abs=1e-3)}
    assert garp["pending"] == 1 and garp["hit_rate"] is None and garp["avg_excess_return"] is None
    assert out["next_due"] == due_day(str(START), 126).isoformat()


def test_independent_views_discount_repeats():
    def weekly(count, horizon=365):
        starts = [START + timedelta(weeks=i) for i in range(count)]
        return [(s, s + timedelta(days=horizon)) for s in starts]

    assert independent_views({}) == 0
    assert independent_views({"A": weekly(1), "B": weekly(1)}) == 2
    assert independent_views({"A": weekly(20)}) == 1
    # Three years of weekly one-year views: three separate years, not 157 results.
    assert independent_views({"A": weekly(157)}) == pytest.approx(3)
    # Back-to-back windows share no days.
    assert independent_views({"A": [(START, DUE), (DUE, DUE + timedelta(days=365))]}) == 2
    # One asset logged 50 times outweighs ten logged once.
    assert independent_views({"A": weekly(50), **{f"B{i}": weekly(1) for i in range(10)}}) < 1.5


def test_hit_rate_range():
    assert hit_rate_range(0.6, 20) == pytest.approx((0.3866, 0.7812), abs=1e-4)
    low, high = hit_rate_range(1.0, 1)
    assert low == pytest.approx(0.2065, abs=1e-4) and high == 1.0
    assert hit_rate_range(0.0, 5)[0] == 0.0


def test_summary_empty(repo):
    assert summary(repo) == {"sources": [], "next_due": None}


def test_old_database_gains_the_note_column(repo):
    with get_connection() as conn:
        conn.execute("ALTER TABLE ai_decisions DROP COLUMN settlement_note")
    with pytest.raises(sqlite3.OperationalError):
        repo.list_ai_decision_outcomes()
    init_db()
    assert repo.list_ai_decision_outcomes() == []


def test_adjusted_closes_come_from_adjclose_only_when_asked(monkeypatch):
    payload = {"chart": {"result": [{
        "meta": {"currency": "USD"}, "timestamp": [1767600000, 1767686400],
        "indicators": {"quote": [{"close": [100.0, 101.0]}], "adjclose": [{"adjclose": [97.0, 98.0]}]},
    }]}}
    monkeypatch.setattr(httpx.Client, "get", lambda self, url, **k: httpx.Response(
        200, json=payload, request=httpx.Request("GET", url)))

    def closes(**kw):
        return [b["price"] for b in YahooQuoteProvider().fetch_historical_prices(
            "KO", "2026-01-05", "2026-01-06", **kw)]

    assert closes() == [100.0, 101.0]
    assert closes(adjusted=True) == [97.0, 98.0]
    del payload["chart"]["result"][0]["indicators"]["adjclose"]
    assert closes(adjusted=True) == [100.0, 101.0]


def test_job_runs_nightly_and_at_start_up(repo):
    from investapp.app import _build_scheduler
    from investapp.services.runtime import MonitoringWorkflow
    job = _build_scheduler(MonitoringWorkflow()).get_job("settle_ai_views")
    assert "hour='1'" in str(job.trigger) and job.next_run_time is not None
    assert job.max_instances == 1 and job.coalesce


def test_endpoint_and_card(repo):
    from investapp.app import create_app
    client = TestClient(create_app())
    assert client.get("/api/ai/scorecard").json() == {"sources": [], "next_due": None}
    _add(repo)
    assert client.get("/api/ai/scorecard").json()["sources"][0]["pending"] == 1
    html = client.get("/").text
    assert 'id="ai-scorecard-body"' in html and "_loadAiScorecard();" in html
    assert "No AI views recorded yet" in html
