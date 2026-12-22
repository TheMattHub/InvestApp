"""Company lists of ETFs: issuer formats (recorded answers), refresh, look-through and overlap."""
import csv
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import EtfHoldings, EtfLine, FundamentalsSnapshot, FundProfile
from investapp.services import company_exposure
from investapp.services.company_exposure import CompanyExposureService, company_name_key
from investapp.services.etf_holdings import EtfHoldingsService, issuer_of
from investapp.storage import AppRepository, init_db

FIXTURES = Path(__file__).parent / "fixtures" / "etf_holdings"
WORLD, ALL_WORLD, INVESCO = "IE00B4L5Y983", "IE00BK5BQT80", "IE000716YHJ7"
FUNDS = {WORLD: "iShares Core MSCI World UCITS ETF", ALL_WORLD: "Vanguard FTSE All-World UCITS ETF",
         INVESCO: "Invesco FTSE All-World UCITS ETF"}
WEEK = timedelta(days=6)


@pytest.fixture()
def repo(monkeypatch, tmp_path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "etf.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


class Sites:
    """The issuers' websites, answering from recorded files; `override` maps a host to a reply."""

    def __init__(self, override=None):
        self.override, self.requests = override or {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host in self.override:
            return self.override[request.url.host]
        path = request.url.path
        if "product-screener" in path:
            name = "ishares_index.json"
        elif "get-product-data" in path:
            assert request.url.params["portfolioId"] == "251882"
            name = "ishares_holdings.json"
        elif path.endswith("/anlageprodukte"):
            name = "vanguard_products.html"
        elif path.endswith("/graphql"):
            body = json.loads(request.content)
            if body["operationName"] == "FundsQuery":
                name = "vanguard_funds.json"
            else:
                name = f"vanguard_holdings_{2 if body['variables']['lastItemKey'] else 1}.json"
        else:
            assert request.headers["Origin"] == "https://www.invesco.com"
            name = "invesco_holdings.json"
        return httpx.Response(200, content=(FIXTURES / name).read_bytes())


def _refresh(repo, sites, funds=FUNDS, max_age=WEEK):
    return EtfHoldingsService(repo, httpx.MockTransport(sites)).refresh(funds, max_age)


def test_reads_each_issuers_recorded_answer(repo):
    assert _refresh(repo, Sites()) == {"updated": 3, "failed": 0, "fresh": 0}
    stored = repo.get_etf_holdings(list(FUNDS))

    world = stored[WORLD]
    assert (world.as_of, len(world.lines), world.error) == ("2026-10-30", 20, None)
    assert world.lines[0] == EtfLine(name="APPLE", weight=5.6239, isin="US0378331005",
                                     ticker="AAPL", country="United States")
    # Two pages; the currency line on the second one is not a share.
    all_world = stored[ALL_WORLD]
    assert (all_world.as_of, len(all_world.lines)) == ("2026-09-30", 24)
    assert all_world.lines[-1].name == "Lupin Ltd" and all_world.lines[0].isin is None
    invesco = stored[INVESCO]
    assert invesco.as_of == "2026-10-30" and "ELI LILLY & CO NPV" in [x.name for x in invesco.lines]


def test_fresh_lists_are_not_downloaded_again(repo):
    _refresh(repo, Sites())
    sites = Sites()
    assert _refresh(repo, sites) == {"updated": 0, "failed": 0, "fresh": 3}
    assert sites.requests == []
    assert _refresh(repo, Sites(), max_age=timedelta(seconds=-5))["updated"] == 3


@pytest.mark.parametrize("reply, reason", [
    (httpx.Response(403), "iShares refused this network address"),
    (httpx.Response(500), "iShares answered with error 500"),
    (httpx.Response(200, text="<html>"), "iShares changed its format"),
    (httpx.Response(200, json=[]), "iShares changed its format"),
])
def test_a_failure_keeps_the_old_list_and_spares_the_other_funds(repo, reply, reason):
    _refresh(repo, Sites())
    counts = _refresh(repo, Sites({"www.ishares.com": reply}), max_age=timedelta(seconds=-5))
    assert counts == {"updated": 2, "failed": 1, "fresh": 0}
    world = repo.get_etf_holdings([WORLD])[WORLD]
    assert world.error == reason and len(world.lines) == 20
    # The next refresh tries again although the list is recent, and clears the error.
    assert _refresh(repo, Sites())["updated"] == 1
    assert repo.get_etf_holdings([WORLD])[WORLD].error is None


def test_unknown_fund_and_impossible_weights_are_reported(repo):
    unknown = {"IE00B5BMR087": "iShares Core S&P 500 UCITS ETF"}
    assert _refresh(repo, Sites(), unknown)["failed"] == 1
    assert repo.get_etf_holdings(list(unknown))["IE00B5BMR087"].error == "iShares does not list this fund"
    reply = httpx.Response(200, json={"holdings": [
        {"name": "A", "isin": "US0378331005", "weight": 5000}]})
    _refresh(repo, Sites({"dng-api.invesco.com": reply}), {INVESCO: FUNDS[INVESCO]})
    assert repo.get_etf_holdings([INVESCO])[INVESCO].error == "The weights do not add up"


def test_weights_that_are_not_numbers_are_dropped(repo):
    rows = [{"name": n, "isin": "US0378331005", "weight": w}
            for n, w in (("A", "NaN"), ("B", "Infinity"), ("C", None), ("D", 4.5))]
    _refresh(repo, Sites({"dng-api.invesco.com": httpx.Response(200, json={"holdings": rows})}),
             {INVESCO: FUNDS[INVESCO]})
    assert [x.name for x in repo.get_etf_holdings([INVESCO])[INVESCO].lines] == ["D"]


def test_only_one_refresh_at_a_time(repo):
    with EtfHoldingsService._lock:
        assert _refresh(repo, Sites()) is None


def test_issuer_of():
    assert issuer_of("iShares Core MSCI World UCITS ETF") == "ishares"
    assert issuer_of("iShares S&P 500 Swap UCITS ETF") is None
    assert issuer_of("Amundi STOXX Europe 600 UCITS ETF") is None and issuer_of("") is None


def test_company_name_key():
    for name in ("ALPHABET INC-CL A USD0.001", "Alphabet Inc", "ALPHABET CLASS C"):
        assert company_name_key(name) == "alphabet"
    assert company_name_key("ASML Holding N.V.") == company_name_key("ASML HOLDING") == "asml"
    assert company_name_key("VISA INC-CLASS A SHARES USD0.0001") == "visa"
    assert company_name_key("Lottery Corp Ltd/The") == "lottery"
    assert company_name_key("Nestlé S.A.") == "nestle"
    assert company_name_key("MERCK & CO INC") != company_name_key("Merck KGaA")
    assert company_name_key("Merck & Co. Inc.") != company_name_key("Merck")


# -- look-through ------------------------------------------------------------

def _hold(repo, symbol, name, asset_type, value):
    """A holding worth `value` EUR (no price stored, so it counts at its cost)."""
    entry = repo.add_to_watchlist("default", symbol, name, entry_price=value, price_currency="EUR")
    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=1, is_external=True,
                               asset_type=asset_type)


def _list(repo, isin, *lines, issuer="ishares"):
    repo.save_etf_holdings(EtfHoldings(
        isin=isin, issuer=issuer, as_of="2026-10-30", fetched_at="2026-11-01T00:00:00+00:00",
        lines=[EtfLine(name=n, weight=w, isin=i, ticker=t, country=c) for n, w, i, t, c in lines]))


def _by_name(result):
    return {c["name"]: c for c in result["companies"]}


def test_company_weight_adds_direct_shares_and_every_fund(repo):
    _hold(repo, "AAPL.US", "Apple", "stock", 100)
    _hold(repo, WORLD, FUNDS[WORLD], "etf", 500)
    _hold(repo, ALL_WORLD, FUNDS[ALL_WORLD], "etf", 400)
    _list(repo, WORLD, ("APPLE INC", 6.0, "US0378331005", "AAPL", "United States"),
          ("ALPHABET CLASS A", 3.0, "US02079K3059", "GOOGL", "United States"),
          ("ALPHABET CLASS C", 2.0, "US02079K1079", "GOOG", "United States"),
          ("OTHERS ONE", 80.0, None, None, None))
    _list(repo, ALL_WORLD, ("Apple Inc", 5.0, None, "AAPL", "US"),
          ("Alphabet Inc", 4.0, None, "GOOGL", "US"), ("Others Two", 85.0, None, None, None),
          issuer="vanguard")
    result = CompanyExposureService(repo).build()
    apple = _by_name(result)["Apple"]
    assert apple["portfolio_pct"] == pytest.approx(10 + 3 + 2) and apple["direct_pct"] == pytest.approx(10)
    assert [v["symbol"] for v in apple["via"]] == [WORLD, ALL_WORLD]
    assert _by_name(result)["Alphabet Inc"]["portfolio_pct"] == pytest.approx(2.5 + 1.6)
    # Apple min(6, 5) + Alphabet min(3 + 2, 4)
    assert result["overlaps"] == [{"a": WORLD, "b": ALL_WORLD, "overlap_pct": pytest.approx(9)}]
    assert result["seen_pct"] == pytest.approx(10 + 0.5 * 91 + 0.4 * 94)


def test_same_ticker_or_name_does_not_join_different_companies(repo):
    _hold(repo, "MRK.DE", "Merck", "stock", 100)
    _hold(repo, WORLD, FUNDS[WORLD], "etf", 100)
    _list(repo, WORLD, ("MERCK & CO INC", 10.0, "US58933Y1055", "MRK", "United States"),
          ("MERCK", 5.0, "DE0006599905", "MRK", "Germany"),
          ("SHELL", 4.0, "GB00BP6MXD84", "SHEL", "United Kingdom"),
          ("SHELL", 3.0, "MYL4324OO009", "SHELL", "Malaysia"))
    result = CompanyExposureService(repo).build()
    companies = _by_name(result)
    assert companies["MERCK & CO INC"]["portfolio_pct"] == pytest.approx(5)
    assert companies["Merck"]["portfolio_pct"] == pytest.approx(50 + 2.5)
    # One fund uses this name for companies in two countries, so the name joins nothing.
    assert [c["portfolio_pct"] for c in result["companies"] if c["name"] == "SHELL"] == [
        pytest.approx(2), pytest.approx(1.5)]


def test_largest_holdings_stand_in_for_a_missing_list(repo):
    _hold(repo, "LYP6.DE", "Amundi STOXX Europe 600 UCITS ETF", "etf", 100)
    _hold(repo, "BND", "Some bonds", "bond", 100)
    repo.upsert_fundamentals(FundamentalsSnapshot(
        symbol="LYP6.DE", fetched_at="2026-12-20T00:00:00+00:00", kind="fund",
        fund=FundProfile(top_holdings=[{"symbol": "ASML.AS", "name": "ASML Holding NV", "weight": 0.03}])))
    result = CompanyExposureService(repo).build()
    (fund,) = result["funds"]
    assert fund["source"] == "top_holdings" and fund["listed_pct"] == pytest.approx(3)
    assert fund["note"] == "No full list available for this fund"
    assert result["companies"][0]["portfolio_pct"] == pytest.approx(1.5)
    assert result["overlaps"] == [] and result["can_refresh"] is False


def test_listings_of_one_fund_count_as_one_position(repo):
    for symbol in ("IWDA.L", "EUNL.DE"):  # same ISIN in the catalogue
        _hold(repo, symbol, FUNDS[WORLD], "etf", 100)
    service = CompanyExposureService(repo)
    assert service.fund_isins() == {WORLD: FUNDS[WORLD]}
    (fund,) = service.build()["funds"]
    assert fund["portfolio_pct"] == pytest.approx(100) and fund["note"] == "Not downloaded yet"


def test_empty_portfolio(repo):
    result = CompanyExposureService(repo).build()
    assert result["companies"] == [] and result["funds"] == [] and result["seen_pct"] == 0


def test_endpoints_and_card(repo, monkeypatch):
    client = TestClient(create_app())
    assert client.get("/api/portfolio/look-through").json()["funds"] == []
    assert client.post("/api/portfolio/look-through/refresh").json() == {
        "updated": 0, "failed": 0, "fresh": 0}
    monkeypatch.setattr(company_exposure, "refresh_held_funds", lambda *a, **k: None)
    assert client.post("/api/portfolio/look-through/refresh").status_code == 409
    html = client.get("/").text
    assert 'id="portfolio-look-through"' in html and "loadLookThrough();" in html


def test_catalogue_isins_have_a_valid_check_digit():
    for path in (Path(__file__).parents[1] / "data" / "universes").glob("*.csv"):
        with path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if not (isin := row["isin"]):
                    continue
                digits = "".join(str(int(c, 36)) for c in isin)
                total = sum(sum(divmod(int(d) * (1 + i % 2), 10))
                            for i, d in enumerate(reversed(digits)))
                assert len(isin) == 12 and total % 10 == 0, (path.name, row["symbol"], isin)
