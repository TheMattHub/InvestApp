"""Money-weighted return of the recorded trades, against the same money in a world ETF."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import TransactionInput
from investapp.services import true_returns as module
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository, init_db

TODAY = datetime.now(UTC).date()


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(module, "_cache", {})
    init_db()
    return AppRepository()


@pytest.fixture()
def yahoo(monkeypatch):
    """Closes per symbol as {days ago: price}; a day without one uses the last before it."""
    series: dict[str, tuple[str, dict[int, float]]] = {}

    def fetch(self, symbol, start, end, *, raise_errors=False, adjusted=False):
        assert adjusted
        currency, points = series.get(symbol, ("", {}))
        return [{"recorded_at": ago(d), "price": p, "price_currency": currency}
                for d, p in points.items() if start <= ago(d) <= end]

    monkeypatch.setattr(module.YahooQuoteProvider, "fetch_historical_prices", fetch)
    return series


def record(*rows):
    TransactionService().apply(add=[
        TransactionInput(symbol=s, kind=k, traded_at=None if d is None else ago(d), currency=c, **more)
        for s, k, d, c, more in rows])


def price(repo, symbol, value, currency="EUR"):
    repo.save_price_snapshot(symbol, value, currency, None, "test")


def test_yearly_rate_known_cases():
    rate = module.yearly_rate
    assert rate([(TODAY - timedelta(days=730), -100), (TODAY, 121)]) == pytest.approx(0.1)
    assert rate([(TODAY - timedelta(days=365), -100), (TODAY, 50)]) == pytest.approx(-0.5)
    assert rate([(TODAY, -100), (TODAY, 110)]) is None
    assert rate([]) is None


def test_return_and_the_same_money_in_the_index(repo, yahoo):
    # 1000 in two years ago, 1000 one year ago; 50 dividend; now worth 2500.
    record(("A.DE", "buy", 730, "EUR", {"quantity": 10, "price": 99, "fee": 10}),
           ("A.DE", "buy", 365, "EUR", {"quantity": 10, "price": 100}),
           ("A.DE", "dividend", 100, "EUR", {"amount": 50}))
    price(repo, "A.DE", 125)
    yahoo["SWDA.L"] = ("USD", {730: 100, 365: 100, 100: 125, 0: 125})
    yahoo["USDEUR=X"] = ("EUR", {730: 1.0, 365: 0.8, 100: 0.8, 0: 0.8})
    r = module.true_returns(repo)
    assert (r.value, r.gain, r.per_year, r.since) == (2500, 550, True, ago(730))
    assert r.dividends_12m == 50 and sum(y.amount for y in r.dividends) == 50
    # Index units: 1000/100 + 1000/80 - 50/100, each worth 100 EUR today.
    assert r.benchmark_value == pytest.approx(2200)
    growth = 1 + r.return_pct / 100
    assert 1000 * growth**2 + 1000 * growth - 50 * growth ** (100 / 365) == pytest.approx(2500, abs=1)
    assert r.benchmark_pct < r.return_pct


def test_under_a_year_shows_growth_so_far_and_sold_assets_count(repo, yahoo):
    record(("A.DE", "buy", 73, "EUR", {"quantity": 1, "price": 100}),
           ("A.DE", "sell", 0, "EUR", {"quantity": 1, "price": 110, "fee": 1}))
    r = module.true_returns(repo)
    assert (r.value, r.gain, r.per_year) == (0, 9, False)
    assert r.return_pct == pytest.approx(9)
    assert r.benchmark_value is None  # Yahoo has no index prices


def test_incomplete_assets_are_left_out_whole_and_named(repo, yahoo):
    record(("OK.DE", "buy", 400, "EUR", {"quantity": 1, "price": 100}),
           ("NODATE.DE", "buy", None, "EUR", {"quantity": 1, "price": 100}),
           ("NOPRICE.DE", "buy", 400, "EUR", {"quantity": 1}),
           ("NOVALUE.DE", "buy", 400, "EUR", {"quantity": 1, "price": 1}),
           ("NORATE.DE", "buy", 400, "CHF", {"quantity": 1, "price": 1}))
    for symbol in ("OK.DE", "NODATE.DE", "NOPRICE.DE", "NORATE.DE"):
        price(repo, symbol, 150)
    repo.upsert_fx_rates({"CHFEUR=X": 1.0})  # today's is known, the purchase day's is not
    r = module.true_returns(repo)
    assert r.left_out == {"NODATE.DE": "no_date", "NOPRICE.DE": "no_price",
                          "NOVALUE.DE": "no_value", "NORATE.DE": "no_rate"}
    assert (r.value, r.gain) == (150, 50)


def test_no_index_figure_when_the_index_would_have_run_out(repo, yahoo):
    record(("A.DE", "buy", 400, "EUR", {"quantity": 1, "price": 100}),
           ("A.DE", "sell", 10, "EUR", {"quantity": 1, "price": 900}))
    yahoo["SWDA.L"] = ("EUR", {400: 100, 10: 110, 0: 110})
    r = module.true_returns(repo)
    assert r.gain == 800 and r.benchmark_value is None and r.benchmark_pct is None


def test_pence_are_pounds(repo, yahoo):
    record(("BP.L", "buy", 400, "GBp", {"quantity": 10, "price": 500, "fee": 100}))
    price(repo, "BP.L", 600, "GBp")
    repo.upsert_fx_rates({"GBPEUR=X": 1.0})
    yahoo["GBPEUR=X"] = ("EUR", {400: 1.0, 0: 1.0})
    r = module.true_returns(repo)
    assert (r.value, r.gain) == (60, 9)


def test_endpoint_without_trades(repo, yahoo):
    body = TestClient(create_app()).get("/api/portfolio/returns").json()
    assert body["since"] is None and body["left_out"] == {}
