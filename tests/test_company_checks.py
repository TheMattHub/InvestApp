"""The two checks on a company: earnings quality, and the growth its price assumes."""
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import CompanyStatements, StatementYear
from investapp.services import company_checks as cc
from investapp.services import yahoo_health
from investapp.storage import AppRepository, init_db

TODAY = date(2026, 12, 24)


def _years(**changes) -> list[StatementYear]:
    """Four sound years. A change is one value for the last year, or a list of four."""
    lines = {
        "revenue": [1000, 1050, 1100, 1150], "net_income": [100, 105, 110, 115],
        "operating_cash": [130, 135, 140, 150], "free_cash": [100, 105, 110, 115],
        "total_assets": [2000] * 4, "receivables": [100, 105, 110, 115], "inventory": [100, 105, 110, 115],
        "shares": [100] * 4}
    for name, value in changes.items():
        lines[name] = value if isinstance(value, list) else [*lines.get(name, [None] * 4)[:3], value]
    return [StatementYear(period_end=f"{2022 + i}-12-31", **{k: v[i] for k, v in lines.items()}) for i in range(4)]


def _company(symbol="AAA", **changes) -> CompanyStatements:
    about = {k: changes.pop(k) for k in ("currency", "sector", "industry", "has_current_assets", "shares_now",
                                         "value_then", "value_day", "latest") if k in changes}
    shares = about.pop("shares_now", 100)
    return CompanyStatements(symbol=symbol, fetched_at=datetime.now(UTC).isoformat(), shares=shares, annual=_years(**changes),
                             **{"currency": "EUR", "sector": "Industrials", "has_current_assets": True, **about})


def _check(value=2000.0, **changes):
    return cc.check(_company(**changes), value, today=TODAY)


def _status(checks) -> dict[str, str]:
    return {p.title: p.status for p in checks.earnings.points}


# ── Earnings quality ──────────────────────────────────────────────────

def test_a_sound_company() -> None:
    e = _check().earnings
    assert e.verdict == "solid" and {p.status for p in e.points} == {"good"} and len(e.points) == 5
    assert e.points[0].text == "For every 100 of profit from 2022 to 2025, 129 arrived as cash."


@pytest.mark.parametrize("changes, verdict, point", [
    ({"operating_cash": [50, 50, 50, 60]}, "weak", ("Profit and cash", "weak")),
    ({"operating_cash": 30}, "mixed", ("Latest year", "weak")),  # one odd year is not enough
    ({"operating_cash": 30, "inventory": 200}, "weak", ("Unsold stock", "weak")),
    ({"receivables": 160}, "mixed", ("Unpaid customer bills", "weak")),
    ({"receivables": 130}, "solid", ("Unpaid customer bills", "watch")),
    ({"shares": [100, 108, 116, 125]}, "mixed", ("Number of shares", "weak")),
    ({"share_pay": 60}, "mixed", ("Staff paid in shares", "weak")),
    ({"net_income": -20}, "mixed", ("Latest year", "watch")),
])
def test_what_is_flagged(changes, verdict, point) -> None:
    checks = _check(**changes)
    assert checks.earnings.verdict == verdict
    assert _status(checks)[point[0]] == point[1]


def test_a_company_that_loses_money_has_no_profits_to_check() -> None:
    e = _check(net_income=[-100, -90, -80, 20], operating_cash=[-50, -40, -30, -20]).earnings
    assert e.verdict == "losses" and "used up cash" in e.text
    assert "Profit and cash" not in {p.title for p in e.points}


def test_small_lines_and_missing_years_give_no_verdict() -> None:
    assert "Unsold stock" not in _status(_check(inventory=[1, 1, 1, 9]))
    assert _check(operating_cash=[None, None, 140, 150]).earnings.verdict == "unknown"


# ── Growth in the price ───────────────────────────────────────────────

@pytest.mark.parametrize("growth", [-0.1, 0.0, 0.07, 0.25])
def test_the_growth_found_gives_the_price_back(growth) -> None:
    assert cc.assumed_growth(cc._worth(50, growth, cc.RETURN), 50) == pytest.approx(growth, abs=1e-6)


def test_growing_with_prices_is_worth_the_textbook_formula() -> None:
    assert cc._worth(100, 0.025, 0.08) == pytest.approx(100 * 1.025 / (0.08 - 0.025))


def test_levels_and_words() -> None:
    low, high, extreme = _check(1500).growth, _check(6000).growth, _check(1e6).growth
    assert (low.level, high.level, extreme.level) == ("low", "high", "extreme")
    assert "not a bargain by itself" in low.text and "less than the company" not in high.text
    assert "more than 40% a year" in extreme.text and "To earn 7%" not in extreme.text
    assert high.sales_growth_pct == pytest.approx(4.8, abs=0.1)


def test_pay_in_shares_and_minorities_raise_the_growth_needed() -> None:
    base = _check(3000).growth.assumed_pct
    assert _check(3000, share_pay=[30] * 4).growth.assumed_pct > base
    assert _check(3000, minorities=600).growth.assumed_pct > base


@pytest.mark.parametrize("changes, words", [
    ({"free_cash": [-10, -10, -10, 50]}, "no cash is left"), ({"free_cash": [None, None, 1, 1]}, "Fewer than three"),
    ({"currency": "TRY"}, "TRY"), ({"sector": "Utilities"}, "Utilities keep investing")])
def test_when_the_growth_cannot_be_worked_out(changes, words) -> None:
    growth = _check(**changes).growth
    assert growth.level == "unknown" and growth.assumed_pct is None and words in growth.text


def test_uneven_cash_and_rent_are_pointed_out() -> None:
    assert "rough figure" in _check(free_cash=[-20, 100, 100, 100]).growth.caveats[0]
    assert "rents a lot" in _check(leases=500).growth.caveats[0]
    assert _check(leases=500, currency="USD").growth.caveats == []


# ── Companies the checks don't suit ───────────────────────────────────

@pytest.mark.parametrize("about, status", [
    ({"sector": "Financial Services", "industry": "Banks—Regional"}, "not_suited"),
    ({"sector": "Financial Services", "industry": "Insurance—Diversified"}, "not_suited"),
    ({"sector": "Financial Services", "industry": "Credit Services", "has_current_assets": False}, "not_suited"),
    ({"sector": "Financial Services", "industry": "Credit Services"}, "ok"),  # such as Visa
    ({"sector": "Real Estate"}, "not_suited"), ({"sector": None, "has_current_assets": False}, "not_suited")])
def test_banks_insurers_and_property(about, status) -> None:
    checks = _check(**about)
    assert checks.status == status
    assert status == "ok" or checks.reason and checks.earnings is None and checks.growth is None


def test_old_figures_are_refused() -> None:
    assert cc.check(_company(), 2000, today=date(2028, 1, 1)).status == "no_figures"


def test_the_ai_gets_percentages_only() -> None:
    view = cc.ai_view(_check())
    assert view["earnings_quality"]["operating_cash_as_share_of_profit"] == "129% (good)"
    assert view["growth_in_the_price"]["spare_cash_growth_needed_a_year_for_ten_years"].endswith("%")
    assert set(cc.ai_view(_check(sector="Real Estate"))) == {"not_done"}


# ── Yahoo's answer ────────────────────────────────────────────────────

def _payload(**series) -> dict:
    return {"timeseries": {"result": [{"meta": {"type": [name]}, name: [None, *(
        {"asOfDate": day, "currencyCode": currency, "reportedValue": {"raw": value}}
        for day, value, currency in points)]} for name, points in series.items()]}}


def _line(*values, currency="EUR", first=2023):
    return [(f"{first + i}-12-31", v, currency) for i, v in enumerate(values)]


def test_parse_reads_years_and_market_value() -> None:
    s = cc.parse("AAA", _payload(
        annualNetIncome=_line(1, 2, 3), annualOperatingRevenue=_line(10, 20, 30), annualFreeCashFlow=_line(4, 5, 6),
        annualCapitalExpenditure=_line(-1, -1, -2), annualReceivables=_line(7, 8, 9), annualAccountsReceivable=_line(5, 6),
        annualOrdinarySharesNumber=_line(50, 50, 50), quarterlyOrdinarySharesNumber=[("2026-09-30", 48, "EUR")],
        trailingOperatingRevenue=[("2025-06-30", 25, "EUR"), ("2026-09-30", 33, "EUR")],
        quarterlyPbRatio=[("2026-09-30", 2.0, None)], quarterlyCommonStockEquity=[("2026-09-30", 40, "EUR")]), "2026-12-24")
    assert [y.operating_cash for y in s.annual] == [5, 6, 8]  # worked out when Yahoo leaves it empty
    assert [y.receivables for y in s.annual] == [7, 8, 9]  # never a mix of two lines
    assert (s.latest.revenue, s.shares, s.value_then, s.value_day) == (33, 48, 80, "2026-09-30")
    assert not s.has_current_assets
    assert cc.parse("AAA", _payload(), "2026-12-24") is None


def test_years_in_another_reporting_currency_are_left_out() -> None:
    s = cc.parse("AAA", _payload(annualNetIncome=[("2023-12-31", 9, "USD"), *_line(2, 3, first=2024)]), "2026-12-24")
    assert (s.currency, [y.net_income for y in s.annual]) == ("EUR", [2, 3])


def test_fetch_uses_yahoos_symbol_and_says_when_refused() -> None:
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if "search" in request.url.path:
            return httpx.Response(200, json={"quotes": [{"symbol": "TSLA", "sector": "Consumer Cyclical"}]})
        return httpx.Response(200, json=_payload(annualNetIncome=_line(1, 2, 3)))

    assert cc.fetch("TSLA.US", httpx.MockTransport(answer)).sector == "Consumer Cyclical"
    assert asked[0].endswith("/TSLA")
    with pytest.raises(yahoo_health.YahooRefused):
        cc.fetch("TSLA.US", httpx.MockTransport(lambda r: httpx.Response(429)))
    assert cc.fetch("X", httpx.MockTransport(lambda r: httpx.Response(404))) is None


# ── Storage, price and endpoint ───────────────────────────────────────

@pytest.fixture()
def repo(monkeypatch, tmp_path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "checks.db"))
    monkeypatch.setenv("INVESTAPP_FUNDAMENTALS_ENABLED", "1")
    get_settings.cache_clear()
    init_db()
    monkeypatch.setattr(cc.CompanyCheckService, "_retry_at", {})
    return AppRepository()


def _price(repo, price, symbol="AAA", currency="EUR", days_ago=0) -> None:
    day = (date.today() - timedelta(days=days_ago)).isoformat()
    repo.bulk_save_price_snapshots([{"symbol": symbol, "recorded_at": day, "price": price, "price_currency": currency}])


def _value(repo, **about) -> float | None:
    return cc.CompanyCheckService(repo)._value(_company(**about), True)[0]


def test_market_value_is_price_times_shares(repo) -> None:
    _price(repo, 30.0)
    assert _value(repo) == 3000
    assert _value(repo, value_then=2500, value_day="2026-09-30") == 3000


def test_market_value_in_pence_and_in_another_currency(repo) -> None:
    repo.upsert_fx_rates({"GBPUSD=X": 1.25})
    _price(repo, 2000.0, "SHEL.L", "GBp")
    assert _value(repo, symbol="SHEL.L", currency="USD") == pytest.approx(2500)


def test_a_unit_that_stands_for_several_shares(repo) -> None:
    repo.upsert_fx_rates({"USDTWD=X": 30.0})
    _price(repo, 50.0, "TSM.US", "USD")
    about = {"symbol": "TSM.US", "currency": "TWD"}
    assert _value(repo, **about, value_then=30_000, value_day="2026-09-30") == 30_000  # not 150,000
    assert _value(repo, **about) is None  # nothing to compare with: no figure


def test_no_or_old_price_means_no_growth_figure(repo) -> None:
    _price(repo, 30.0, days_ago=40)
    checks = cc.CompanyCheckService(repo, lambda s: _company(s)).run("AAA")
    assert checks.growth.level == "unknown" and "No recent price" in checks.growth.text


def test_figures_are_kept_for_a_week_and_outlive_a_refusal(repo) -> None:
    asked = []

    def fetcher(symbol):
        asked.append(symbol)
        if len(asked) > 1:
            raise yahoo_health.YahooRefused(429)
        return _company(symbol)

    service = cc.CompanyCheckService(repo, fetcher)
    assert service.stored("AAA") is None
    assert service.run("AAA").status == service.run("AAA").status == "ok" and asked == ["AAA"]
    old = _company().model_copy(update={"fetched_at": (datetime.now(UTC) - timedelta(days=9)).isoformat()})
    repo.save_company_statements([old])
    assert service.run("AAA").status == service.run("AAA").status == "ok"
    assert asked == ["AAA", "AAA"]  # refused once, then left alone for a while
    assert "could not be fetched" in service.run("BBB").reason


def test_endpoint(repo, monkeypatch) -> None:
    monkeypatch.setattr(cc, "fetch", lambda symbol: _company(symbol) if symbol == "AAA" else None)
    _price(repo, 30.0)
    client = TestClient(create_app())
    found = client.get("/api/companies/aaa/checks").json()
    assert found["status"] == "ok" and found["growth"]["assumed_pct"] is not None
    assert client.get("/api/companies/ZZZ/checks").json()["status"] == "no_figures"
    assert client.get("/api/companies/IT0003121677/checks").status_code == 200
