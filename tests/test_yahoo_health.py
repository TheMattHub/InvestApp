"""Yahoo refusing requests: the price fallback, what is reported, and what is left untouched."""
import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import FundamentalsSnapshot
from investapp.services import yahoo_health
from investapp.services.fundamentals import FundamentalsService, YahooFundamentalsProvider
from investapp.services.providers import YahooAuth, YahooBatchedQuoteProvider, YahooQuoteProvider
from investapp.storage import AppRepository, init_db


def _chart(**meta) -> httpx.Response:
    return httpx.Response(200, json={"chart": {"result": [{
        "meta": {"regularMarketPrice": 110.0, "currency": "USD", "chartPreviousClose": 80.0, **meta},
        "indicators": {"quote": [{"close": [90.0, 100.0, None, 110.0]}]},
    }]}})


class _Yahoo:
    """Fake Yahoo: status per endpoint, and a count of the requests each one got."""

    def __init__(self, crumb=200, quote=200, chart=200, known=("AAPL", "MSFT")) -> None:
        self.status = {"crumb": crumb, "quote": quote, "chart": chart}
        self.known = known
        self.calls = {"crumb": 0, "quote": 0, "chart": 0}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "fc.yahoo.com":
            return httpx.Response(404)
        kind = "crumb" if "getcrumb" in path else "chart" if "/chart/" in path else "quote"
        self.calls[kind] += 1
        if self.status[kind] != 200:
            return httpx.Response(self.status[kind])
        if kind == "crumb":
            return httpx.Response(200, text="crumb")
        if kind == "chart":
            return _chart() if path.rsplit("/", 1)[1] in self.known else httpx.Response(404, json={})
        return httpx.Response(200, json={"quoteResponse": {"result": [
            {"symbol": s, "regularMarketPrice": 5.0, "regularMarketChangePercent": 1.0, "currency": "USD"}
            for s in request.url.params["symbols"].split(",") if s in self.known
        ]}})


def _batched(yahoo: _Yahoo) -> YahooBatchedQuoteProvider:
    return YahooBatchedQuoteProvider(transport=httpx.MockTransport(yahoo))


@pytest.mark.parametrize("meta, expected", [
    ({"regularMarketChangePercent": 9.5}, 9.5),  # Yahoo's own figure
    ({}, 10.0),  # else against the previous session, not the close before the 5-day window
])
def test_chart_quote_change_is_for_one_day(meta, expected):
    provider = YahooQuoteProvider(transport=httpx.MockTransport(lambda request: _chart(**meta)))
    assert provider.fetch_quotes(["AAPL"])["AAPL"].price_change_percent == pytest.approx(expected)


@pytest.mark.parametrize("closes, price, expected", [
    ([495.8, 520.6, 669.5, None, 523.3], 523.3, None),  # one bad bar, back the next day
    ([100.0, 101.0, 80.0, 78.0], 78.0, -2.5),  # a real fall that stays
    ([100.0, 101.0, 80.0], 80.0, -20.79),  # a real fall today
    ([100.0, 104.0, 100.0], 100.0, -3.85),  # an ordinary swing
])
def test_one_bad_close_does_not_become_a_daily_move(closes, price, expected):
    chart = httpx.Response(200, json={"chart": {"result": [{
        "meta": {"regularMarketPrice": price, "currency": "GBp"},
        "indicators": {"quote": [{"close": closes}]},
    }]}})
    provider = YahooQuoteProvider(transport=httpx.MockTransport(lambda request: chart))
    quote = provider.fetch_quotes(["EQQQ.L"])["EQQQ.L"]
    assert quote.latest_price == price
    assert quote.price_change_percent == (None if expected is None else pytest.approx(expected, abs=0.01))


def test_refused_login_falls_back_to_chart_prices_and_is_reported():
    yahoo = _Yahoo(crumb=429)
    quotes, unanswered = _batched(yahoo).fetch_quotes_checked(["AAPL", "MSFT", "NOPE"])

    assert set(quotes) == {"AAPL", "MSFT"} and quotes["AAPL"].latest_price == 110.0
    assert unanswered == set()  # NOPE was answered: Yahoo does not know it
    [warning] = yahoo_health.warnings()
    assert "refusing live quotes (too many requests" in warning

    # A second provider neither repeats the login request nor re-fetches the prices.
    before = dict(yahoo.calls)
    assert set(_batched(yahoo).fetch_quotes(["AAPL", "MSFT"])) == {"AAPL", "MSFT"}
    assert yahoo.calls == before


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refused_quote_batch_falls_back(status):
    quotes = _batched(_Yahoo(quote=status)).fetch_quotes(["AAPL"])
    assert quotes["AAPL"].latest_price == 110.0
    assert len(yahoo_health.warnings()) == 1


def test_working_quotes_use_no_fallback_and_clear_the_warning():
    yahoo_health.report(yahoo_health.QUOTES, 429)
    yahoo = _Yahoo()
    quotes, unanswered = _batched(yahoo).fetch_quotes_checked(["AAPL", "NOPE"])
    assert set(quotes) == {"AAPL"} and unanswered == set()
    assert yahoo.calls["chart"] == 0
    assert yahoo_health.warnings() == []


def test_everything_refused_stops_early_and_says_prices_are_missing():
    yahoo = _Yahoo(crumb=429, chart=429)
    symbols = [f"S{i}" for i in range(300)]
    quotes, unanswered = _batched(yahoo).fetch_quotes_checked(symbols)
    assert quotes == {} and unanswered == set(symbols)
    assert yahoo.calls["chart"] <= YahooQuoteProvider._max_workers
    assert any("Some prices are missing" in w for w in yahoo_health.warnings())


def test_malformed_symbol_does_not_stop_the_others():
    quotes, unanswered = _batched(_Yahoo(crumb=429)).fetch_quotes_checked(["BAD\nSYMBOL", "AAPL"])
    assert set(quotes) == {"AAPL"} and unanswered == set()


def test_unreachable_yahoo_is_unanswered_but_not_a_refusal():
    def down(request):
        raise httpx.ConnectError("down")

    provider = YahooBatchedQuoteProvider(transport=httpx.MockTransport(down))
    assert provider.fetch_quotes_checked(["AAPL"]) == ({}, {"AAPL"})
    assert yahoo_health.warnings() == []


def test_dollar_pair_is_found_under_yahoos_own_name():
    provider = YahooBatchedQuoteProvider()
    seen = {}
    provider._auth.ensure = lambda client, force=False: True

    def handler(request):
        seen["symbols"] = request.url.params["symbols"]
        return httpx.Response(200, json={"quoteResponse": {"result": [
            {"symbol": "EUR=X", "regularMarketPrice": 0.93, "currency": "EUR"}]}})

    provider._transport = httpx.MockTransport(handler)
    assert provider.fetch_quotes(["USDEUR=X"])["USDEUR=X"].latest_price == 0.93
    assert seen["symbols"] == "USDEUR=X"


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "yahoo.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    init_db()
    return AppRepository()


def _signed_in() -> YahooAuth:
    auth = YahooAuth()
    auth._crumb = "c"
    auth._cookies = httpx.Cookies()
    return auth


def test_half_refused_fundamentals_raise_instead_of_returning_a_partial_snapshot():
    def handler(request):
        if "quoteSummary" in request.url.path:
            return httpx.Response(429)
        return httpx.Response(200, json={"timeseries": {"result": []}})

    provider = YahooFundamentalsProvider(auth=_signed_in(), transport=httpx.MockTransport(handler))
    with pytest.raises(yahoo_health.YahooRefused):
        provider.fetch("AAPL")


def test_refused_fundamentals_keep_stored_figures_stop_early_and_are_reported(repo):
    old = FundamentalsSnapshot(symbol="S0", kind="stock", fetched_at="2020-01-01T00:00:00+00:00",
                               content_hash="old")
    repo.upsert_fundamentals(old)
    calls = []

    class _Refusing:
        def fetch(self, symbol):
            calls.append(symbol)
            raise yahoo_health.YahooRefused(429)

    symbols = [f"S{i}" for i in range(100)]
    report = FundamentalsService(repo, provider=_Refusing()).refresh(symbols)

    assert report.refused == 100 and report.fetched == 0
    assert len(calls) < 20
    assert repo.get_fundamentals(["S0"])["S0"].content_hash == "old"
    assert "company data for 100 of 100 assets" in yahoo_health.warnings()[0]


def test_page_shows_the_refusal_only_while_it_lasts(repo):
    client = TestClient(create_app())
    assert "refusing live quotes" not in client.get("/").text
    yahoo_health.report(yahoo_health.QUOTES, 429)
    assert client.get("/").text.count("Yahoo is refusing live quotes") == 2  # Dashboard, Provider Stack
