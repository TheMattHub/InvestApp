"""The wide list: search, exchanges, ISINs, Yahoo's search, and taking a find into the catalog."""
import csv
import gzip
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import PROJECT_ROOT, get_settings
from investapp.models import AssetCandidate
from investapp.routers import universe
from investapp.services import listings
from investapp.services.assistant.service import AssistantService
from investapp.services.isin_lookup import IsinLookupService
from investapp.services.profile import ProfileService
from investapp.storage import AppRepository, init_db

SEARCH_ONLINE = listings.search_online  # conftest closes the network door
WORLD, TESLA, CREDEM = "IE00B4L5Y983", "US88160R1014", "IT0003121677"
_ROWS = [
    ("SWDA.MI", "iShares Core MSCI World UCITS ETF", WORLD, "EUR", "etf", "Global", "", "growth", ""),
    ("EUNL.DE", "iShares Core MSCI World UCITS ETF", WORLD, "EUR", "etf", "Global", "", "growth", ""),
    ("IWDA.AS", "iShares Core MSCI World UCITS ETF", WORLD, "EUR", "etf", "Global", "", "growth", ""),
    ("CE.MI", "Credito Emiliano S.p.A.", CREDEM, "EUR", "stock", "Europe", "financials", "growth", "4"),
    ("TSLA", "Tesla, Inc.", TESLA, "USD", "stock", "United States", "consumer", "growth", "6"),
    ("1TSLA.MI", "Tesla, Inc.", TESLA, "EUR", "stock", "United States", "consumer", "growth", "6"),
    ("OR.PA", "L'Oréal S.A.", "FR0000120321", "EUR", "stock", "Europe", "consumer", "growth", "6"),
]


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    packed = tmp_path / "list.csv.gz"
    with gzip.open(packed, "wt", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows([
            ("symbol", "name", "isin", "currency", "type", "region", "sector", "risk", "size"), *_ROWS])
    monkeypatch.setattr(listings, "FILE", packed)
    init_db()
    repo = AppRepository()
    repo.save_profile(ProfileService().default_profile().model_copy(update={"country": "Italia"}))
    return repo


def _curate(repo, symbol, name, kind, isin=None):
    repo.bulk_upsert_catalog([(AssetCandidate(
        asset_id=symbol.lower().replace(".", "-"), symbol=symbol, name=name, asset_type=kind, regions=["Global"],
        sectors=["diversified"], risk_level="growth", notes="", isin=isin), "curated", [])])


def _symbols(query: str, **params) -> list[str]:
    client = TestClient(create_app())
    answer = client.get("/api/universe/search", params={"q": query, "verified_only": False, **params}).json()
    return [r["symbol"] for r in answer["results"]]


def test_check_digit_and_typed_isins():
    assert listings.valid_isin(WORLD) and not listings.valid_isin("IE00B4L5Y984")
    assert listings.typed_isin("ie00 b4l5 y983") == WORLD
    assert listings.typed_isin("Tesla") is None


def test_an_isin_finds_every_exchange_with_the_persons_own_first(repo):
    _curate(repo, "EUNL.DE", "iShares Core MSCI World", "etf", WORLD)
    assert _symbols("ie00 b4l5 y983") == ["SWDA.MI", "EUNL.DE", "IWDA.AS"]
    assert _symbols(WORLD, exchange="AS") == ["IWDA.AS"]


def test_words_in_any_order_and_without_accents(repo):
    assert _symbols("world ishares")[0] == "SWDA.MI"
    assert _symbols("loreal") == _symbols("L'Oréal") == ["OR.PA"]
    assert _symbols("100%") == []


def test_a_companys_main_listing_comes_before_its_copies(repo):
    assert _symbols("tesla") == ["TSLA", "1TSLA.MI"]
    _curate(repo, "TSLA.US", "Tesla", "stock")
    assert _symbols("tesla") == ["TSLA.US", "1TSLA.MI"], "one asset, though the lists spell it two ways"


def test_an_index_filter_leaves_the_wide_list_out(repo):
    assert _symbols("tesla", index="SP500") == []


def test_the_apps_own_isin_wins_over_the_wide_list(repo):
    _curate(repo, "EUNL.DE", "Another share class", "etf", "LU0290358497")
    assert _symbols(WORLD) == ["SWDA.MI", "IWDA.AS"]


def test_watching_a_find_puts_it_in_the_catalog(repo):
    client = TestClient(create_app())
    assert client.post("/api/watchlist/", json={"symbol": "CE.MI", "name": "Credem"}).status_code == 201
    row = repo.get_catalog_entry("CE.MI")
    assert (row["source"], row["isin"], json.loads(row["sectors_json"])) == ("listing", CREDEM, ["financials"])
    assert "CE.MI" in {a.symbol for a in repo.load_full_catalog()}


def test_a_bare_name_from_the_sec_gets_its_details(repo):
    asset = listings.candidate(listings.get("TSLA")).model_copy(update={"isin": None, "sectors": ["diversified"]})
    repo.bulk_upsert_catalog([(asset, "sec_edgar", [])])
    repo.set_catalog_active_tier("TSLA", "warm")
    listings.adopt(repo, "TSLA")
    row = repo.get_catalog_entry("TSLA")
    assert (row["source"], row["isin"], row["active"], row["tier"]) == ("listing", TESLA, 1, "warm")


def test_missing_isins_are_filled_in_and_survive_a_reload_of_the_lists(repo):
    _curate(repo, "TSLA.US", "Tesla", "stock")
    _curate(repo, "CE.MI", "Quite Different", "stock")
    assert listings.fill_isins(repo) == 1
    _curate(repo, "TSLA.US", "Tesla", "stock")
    assert repo.get_catalog_entry("TSLA.US")["isin"] == TESLA
    assert repo.get_catalog_entry("CE.MI")["isin"] is None, "a ticker used by another company"


def test_isin_lookup_offers_the_exchanges(repo):
    _curate(repo, "EUNL.DE", "iShares Core MSCI World", "etf", WORLD)
    found = IsinLookupService().lookup(WORLD, "MI")
    assert (found.symbol, found.price_currency, found.source) == ("SWDA.MI", "EUR", "catalog")
    assert [x.exchange for x in found.listings] == ["Milan", "Xetra, Germany", "Amsterdam"]


def test_openfigi_tickers_are_translated_to_yahoos(repo, monkeypatch):
    payload = [{"data": [
        {"ticker": "ABC", "name": "ABC SPA", "exchCode": "GY", "securityType": "Common Stock"},
        {"ticker": "ABC", "name": "ABC SPA", "exchCode": "IM", "securityType": "Common Stock"},
        {"ticker": "ABC", "name": "ABC SPA", "exchCode": "XX", "securityType": "Common Stock"}]}]
    monkeypatch.setattr(httpx.Client, "post", lambda self, *a, **k: httpx.Response(200, json=payload))
    found = IsinLookupService().lookup("IT0000000000", "MI")
    assert (found.source, [x.symbol for x in found.listings]) == ("openfigi", ["ABC.MI", "ABC.DE"])


def test_yahoos_search_fills_the_rest(repo, monkeypatch):
    def answer(request):
        assert request.url.params["q"] == "newco"
        return httpx.Response(200, json={"quotes": [
            {"symbol": "NEW.MI", "longname": "NewCo S.p.A.", "quoteType": "EQUITY", "sector": "Financial Services"},
            {"symbol": "EURUSD=X", "quoteType": "CURRENCY"}]})

    monkeypatch.setattr(listings, "search_online",
                        lambda q: SEARCH_ONLINE(q, transport=httpx.MockTransport(answer)))
    assert _symbols("newco") == []
    assert _symbols("newco", online=True) == ["NEW.MI"]
    listings.adopt(repo, "NEW.MI")
    assert json.loads(repo.get_catalog_entry("NEW.MI")["sectors_json"]) == ["financials"]


def test_a_silent_yahoo_is_reported(repo, monkeypatch):
    def refuse(q):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(universe.listings, "search_online", refuse)
    answer = TestClient(create_app()).get(
        "/api/universe/search", params={"q": "credito", "verified_only": False, "online": True}).json()
    assert answer["online_failed"] and [r["symbol"] for r in answer["results"]] == ["CE.MI"]


def test_the_assistant_finds_it_and_asks_which_exchange(repo):
    assert AssistantService(repo).handle("watch Credito Emiliano").change_set is not None
    _curate(repo, "EUNL.DE", "iShares Core MSCI World", "etf", WORLD)
    labels = [c.label for c in AssistantService(repo).handle(f"watch {WORLD}").choices]
    assert len(labels) == 2 and "Milan" in labels[0]  # the exchange at home comes first


def test_without_the_file_search_still_works(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(listings, "FILE", tmp_path / "none")
    _curate(repo, "EUNL.DE", "iShares Core MSCI World", "etf", WORLD)
    assert _symbols("world") == ["EUNL.DE"]


def test_the_shipped_file():
    with gzip.open(PROJECT_ROOT / "data" / "universes" / "_listings.csv.gz", "rt", encoding="utf-8") as text:
        rows = {r["symbol"]: r for r in csv.DictReader(text)}
    assert len(rows) > 100_000
    assert rows["SWDA.MI"]["isin"] == WORLD and rows["CE.MI"]["isin"] == CREDEM
    assert all(listings.valid_isin(r["isin"]) for r in rows.values() if r["isin"])
    assert {t for r in rows.values() for t in r["type"].split("|")} == {"stock", "etf", "bond", "fund"}


def test_known_mistakes_of_the_source_are_corrected(monkeypatch):
    """Rebuilding the list keeps the corrections, and drops one once the source has changed."""
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / "scripts"))
    from build_listings import _FIXES, corrected

    rbot = {"symbol": "RBOT.MI", "name": "iShares Automation & Robotics UCITS ETF USD (Acc)", "isin": "IE00BYWZ0333"}
    assert corrected([rbot]) == [rbot | {"isin": "IE00BYZK4552"}]
    changed = rbot | {"isin": "IE00B4L5Y983"}
    assert corrected([changed]) == [changed]

    with _FIXES.open(encoding="utf-8", newline="") as text:
        fixes = list(csv.DictReader(text))
    assert len({f["symbol"] for f in fixes}) == len(fixes)
    assert all(f["wrong"] != f["right"] and (not f["right"] or listings.valid_isin(f["right"])) for f in fixes)
    with gzip.open(PROJECT_ROOT / "data" / "universes" / "_listings.csv.gz", "rt", encoding="utf-8") as text:
        shipped = {r["symbol"]: r for r in csv.DictReader(text)}
    assert not [f["symbol"] for f in fixes if f["symbol"] in shipped
                and shipped[f["symbol"]]["isin"] != f["right"]]


def test_a_ticker_under_another_isin_is_noticed(monkeypatch):
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / "scripts"))
    from check_listing_isins import mismatches

    acc, dist = "IE00BYZK4552", "IE00BYWZ0333"
    rows = [{"symbol": "RBOT.MI", "isin": dist}, {"symbol": "RBOT.L", "isin": acc}, {"symbol": "RBOD.L", "isin": dist},
            {"symbol": "OLD.MI", "isin": dist}]
    tickers = {acc: {("IM", "RBOT"), ("LN", "RBOT")}, dist: {("LN", "RBOD")}}
    assert mismatches(rows, tickers) == [(rows[0], [acc])]


def test_everyday_names_find_the_company(repo):
    assert listings.meanings("Eni Spa") == ["Eni"] and listings.meanings("SE") == ["SE"]
    assert _symbols("credem") == ["CE.MI"]
    assert _symbols("Credito Emiliano spa") == ["CE.MI"]


def test_a_ticker_typed_without_its_exchange_is_the_one_at_home(repo):
    assert listings.typed_ticker(repo, " swda ") == "SWDA.MI"
    assert listings.typed_ticker(repo, "TSLA", "EUR") == "TSLA"  # not listed in Milan under that ticker
    assert listings.typed_ticker(repo, "EUNL.DE") == "EUNL.DE"
    assert listings.typed_ticker(repo, "ZZZZ") == "ZZZZ"
    client = TestClient(create_app())
    client.post("/api/watchlist/", json={"symbol": "CE", "name": "Credem", "asset_id": "ce", "quantity": 3, "entry_price": 10})
    bought = client.get("/api/transactions/").json()[0]
    assert (bought["symbol"], bought["currency"]) == ("CE.MI", "EUR")


def test_a_backup_brings_listings_and_typed_prices_back(repo, monkeypatch, tmp_path):
    bond = "IT0005508590"
    client = TestClient(create_app())
    for symbol, kind in (("CE.MI", "stock"), (bond, "bond")):
        assert client.post("/api/watchlist/", json={
            "symbol": symbol, "name": symbol, "asset_id": symbol.lower(), "asset_type": kind, "quantity": 5,
            "entry_price": 1, "price_currency": "EUR", "purchase_date": "2025-02-03"}).status_code == 201
    assert client.put(f"/api/prices/{bond}", json={"price": 98.5}).status_code == 204
    backup = client.get("/api/data/export").content

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "other" / "new.db"))
    get_settings.cache_clear()
    init_db()
    answer = TestClient(create_app()).post("/api/data/import", files={"file": ("BACKUP.JSON", backup)}).json()
    assert answer["imported"]["typed_prices"] == 1
    fresh = AppRepository()
    assert fresh.get_latest_price_snapshot(bond).price == pytest.approx(0.985)
    assert fresh.search_catalog("credito emiliano")[0]["symbol"] == "CE.MI"
