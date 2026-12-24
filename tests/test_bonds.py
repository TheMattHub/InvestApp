"""Single bonds: found by ISIN, kept per 1 of nominal, shown in percent, priced by hand."""
import csv
import gzip
import io
import sys
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import PROJECT_ROOT, get_settings
from investapp.models import TransactionInput
from investapp.services import bonds, listings
from investapp.services.assistant.checkup import check
from investapp.services.assistant.holdings_import import Answers, HoldingsImport
from investapp.services.assistant.service import AssistantService
from investapp.services.isin_lookup import IsinLookupService
from investapp.services.portfolio import PortfolioService
from investapp.services.profile import ProfileService
from investapp.services.providers import YahooBatchedQuoteProvider, YahooQuoteProvider
from investapp.services.transactions import TransactionError, TransactionService
from investapp.storage import AppRepository, init_db

BTP, OLD, FUND = "IT0005560948", "IT0004513641", "IE00B4L5Y983"
_BONDS = [
    (BTP, "BTP TF 4,2% MZ34, due 1 Mar 2034", "EUR", "4.2", "2034-03-01", "Europe", "conservative", "ITALIA 2034"),
    (OLD, "BTP TF 5% MZ25, due 1 Mar 2025", "EUR", "5", "2025-03-01", "Europe", "conservative", "ITALIA 2025"),
]


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    for name, rows in (("FILE", [("symbol", "name", "isin", "currency", "type", "region", "sector", "risk", "size"),
                                 ("SWDA.MI", "iShares Core MSCI World", FUND, "EUR", "etf", "Global", "", "growth", "")]),
                       ("BONDS_FILE", [("isin", "name", "currency", "coupon", "maturity", "region", "risk", "words"),
                                       *_BONDS])):
        packed = tmp_path / f"{name}.csv.gz"
        with gzip.open(packed, "wt", encoding="utf-8", newline="") as out:
            csv.writer(out).writerows(rows)
        monkeypatch.setattr(listings, name, packed)
    init_db()
    repo = AppRepository()
    repo.save_profile(ProfileService().default_profile().model_copy(update={"country": "Italia"}))
    return repo


@pytest.fixture()
def client(repo):
    return TestClient(create_app())


def _buy(client, symbol=BTP, price=0.98, nominal=10_000):
    answer = client.post("/api/transactions/", json=[{
        "symbol": symbol, "kind": "buy", "quantity": nominal, "price": price, "currency": "EUR",
        "traded_at": "2024-05-02", "name": "BTP", "asset_type": "bond"}])
    assert answer.status_code == 201, answer.text


def _holding(repo, symbol=BTP):
    return next(h for h in PortfolioService().get_portfolio_summary("default", repo).holdings if h.symbol == symbol)


@pytest.mark.parametrize("query", [BTP, "btp 2034", "italia 2034", "it00 0556 0948"])
def test_a_bond_is_found_with_its_coupon_and_maturity(client, query):
    found = client.get("/api/universe/search", params={"q": query, "verified_only": False}).json()["results"]
    assert [(r["symbol"], r["asset_type"], r["coupon"], r["maturity"], r["in_percent"], r["exchange"]) for r in found] \
        == [(BTP, "bond", "4.2", "2034-03-01", True, "Italian bond market")]


def test_a_bond_that_was_paid_back_is_not_offered_but_still_known(repo):
    assert listings.search("btp 2025") == []
    assert bonds.maturity(OLD) == date(2025, 3, 1)


def test_the_isin_lookup_fills_in_the_form(repo):
    found = IsinLookupService().lookup(BTP, "MI")
    assert (found.symbol, found.asset_type, found.price_currency) == (BTP, "bond", "EUR")


def test_value_follows_the_typed_price_and_says_its_day(client, repo):
    _buy(client)
    before = _holding(repo)
    assert (before.in_percent, before.current_value, before.cost_basis) == (True, None, 9_800)

    today = datetime.now(UTC).date()
    assert client.put(f"/api/prices/{BTP}", json={"price": 101.08}).status_code == 204
    h = _holding(repo)
    assert h.current_value == pytest.approx(10_108) and h.unrealized_pnl == pytest.approx(308)
    assert (h.price_day, h.price_is_old) == (today.isoformat(), False)

    points = client.get(f"/api/prices/{BTP}?horizon=1m").json()
    assert (points["last_price"], points["currency"]) == (101.08, "%")
    assert client.get(f"/api/prices/{BTP}?horizon=1d").status_code == 404


def test_an_old_price_a_missing_one_and_a_matured_bond_are_pointed_out(client, repo):
    _buy(client)
    assert f"{BTP} still needs a price" in [f.title for f in check(repo)]
    old = (datetime.now(UTC).date() - timedelta(days=40)).isoformat()
    client.put(f"/api/prices/{BTP}", json={"price": 99, "day": old})
    assert _holding(repo).price_is_old
    assert f"{BTP} has an old price" in [f.title for f in check(repo)]
    _buy(client, OLD)
    titles = [f.title for f in check(repo)]
    assert f"{OLD} has matured" in titles and f"{OLD} still needs a price" not in titles


@pytest.mark.parametrize("symbol, body", [
    (BTP, {"price": 0}), (BTP, {"price": 1001}), (BTP, {"price": 101, "day": "2999-01-01"}), ("SWDA.MI", {"price": 101})])
def test_prices_that_make_no_sense_are_refused(client, symbol, body):
    assert client.put(f"/api/prices/{symbol}", json=body).status_code == 422


def test_a_percentage_is_never_stored_as_money(repo):
    with pytest.raises(TransactionError, match="per 1 of nominal"):
        TransactionService().apply(add=[TransactionInput(symbol=BTP, kind="buy", quantity=1000, price=101.08)])
    # A fund whose ISIN was typed as its ticker is no bond.
    TransactionService().apply(add=[TransactionInput(symbol=FUND, kind="buy", quantity=1, price=101.08, asset_type="etf")])


def test_the_assistant_takes_percent_and_answers_in_percent(repo):
    reply = AssistantService(repo).handle(f"bought 10000 {BTP} at 98.5 on 2024-05-02")
    line = reply.change_set.changes[0].lines[0].after
    assert "10,000 nominal at 98.5%" in line
    assert reply.change_set.changes[0].after["entry_price"] == pytest.approx(0.985)


@pytest.mark.parametrize("text", [
    f"ISIN;Quantity;Average price;Currency\n{BTP};10000;98.50;EUR",
    f"Date;Type;ISIN;Quantity;Price;Currency\n2024-05-02;Buy;{BTP};10000;98.50;EUR"])
def test_a_brokers_file_is_read_in_percent(repo, text):
    done = HoldingsImport(repo).run(text, Answers(decimal=".", price_is_paid="yes"))
    assert done.change_set.changes[0].after["entry_price"] == pytest.approx(0.985)


def test_yahoo_is_never_asked(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("asked")

    monkeypatch.setattr("investapp.services.providers.httpx.Client", refuse)
    assert YahooQuoteProvider().fetch_historical_prices(BTP, "2024-01-01", "2024-02-01") == []
    assert YahooQuoteProvider().fetch_splits(BTP, "2024-01-01") == {}


def test_yahoos_batches_leave_bonds_out():
    from investapp.services.providers import _with_quotes

    assert _with_quotes([BTP, "SWDA.MI", "TSLA.US"]) == ["SWDA.MI", "TSLA.US"]
    assert YahooBatchedQuoteProvider().fetch_quotes_checked([]) == ({}, set())


def _record(isin, name, kind, venue, maturity="2034-03-01"):
    return (f"<RefData><FinInstrmGnlAttrbts><Id>{isin}</Id><FullNm>{name}</FullNm><ShrtNm>ITALIA/X</ShrtNm>"
            f"<ClssfctnTp>{kind}</ClssfctnTp><NtnlCcy>EUR</NtnlCcy></FinInstrmGnlAttrbts>"
            f"<TradgVnRltdAttrbts><Id>{venue}</Id></TradgVnRltdAttrbts><DebtInstrmAttrbts>"
            f"<MtrtyDt>{maturity}</MtrtyDt><IntrstRate><Fxd>4.20</Fxd></IntrstRate></DebtInstrmAttrbts></RefData>")


def test_the_list_keeps_bonds_on_the_italian_markets(monkeypatch):
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / "scripts"))
    import build_bonds

    xml = "<Document xmlns='urn:x'>" + "".join([
        _record(BTP, "BTP TF 4,2% MZ34 EUR", "DBFTFB", "MOTX"),
        _record(BTP, "BTPS 4.2 03/01/34", "DBFTFB", "MUND"),
        _record("IT0006769415", "A CERTIFICATE", "DEEVRB", "ETLX"),
        _record(OLD, "BTP TF 5% MZ25 EUR", "DBFTFB", "MOTX", "2025-03-01"),
    ]) + "</Document>"
    rows = build_bonds.build(list(build_bonds._read(io.BytesIO(xml.encode()))), date(2026, 12, 24))
    assert rows == [{
        "isin": BTP, "name": "BTP TF 4,2% MZ34, due 1 Mar 2034", "currency": "EUR", "coupon": "4.2",
        "maturity": "2034-03-01", "region": "Europe", "risk": "conservative", "words": "ITALIA 2034"}]
    sys.modules.pop("build_bonds")


def test_the_shipped_list_can_be_read(repo, monkeypatch):
    monkeypatch.setattr(listings, "BONDS_FILE", PROJECT_ROOT / "data" / "universes" / "_bonds.csv.gz")
    rows = list(listings._packed(listings.BONDS_FILE))
    assert len(rows) > 3000 and all(listings.valid_isin(r["isin"]) for r in rows)
    assert any(r["name"].startswith("BTP") for r in listings.search("btp"))
