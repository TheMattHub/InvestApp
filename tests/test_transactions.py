"""The record of buys, sells and dividends, and the holding worked out from it."""
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import TransactionInput
from investapp.services import portfolio as portfolio_module
from investapp.services.portfolio import PortfolioService
from investapp.services.transactions import TransactionError, TransactionService
from investapp.storage import AppRepository, get_connection, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    init_db()
    return AppRepository()


def tx(kind="buy", quantity=10.0, price=100.0, day="2026-01-10", symbol="VWCE.DE", **more):
    more.setdefault("currency", "EUR")
    if kind in ("dividend", "fee"):
        quantity, price = 0, None
    return TransactionInput(symbol=symbol, kind=kind, quantity=quantity, price=price,
                            traded_at=day, **more)


def held(repo, symbol="VWCE.DE"):
    """(quantity, average price, purchase date), or None when it is not owned."""
    entry = next((e for e in repo.get_watchlist("default") if e.symbol == symbol), None)
    meta = entry and repo.get_holding_metadata(entry.entry_id)
    return meta and (meta.quantity, entry.entry_price, meta.purchase_date)


def dump(*tables):
    with get_connection() as conn:
        return [[{k: v for k, v in r.items() if k not in ("entry_id", "added_at")}
                 for r in conn.execute(f"SELECT * FROM {t}").fetchall()] for t in tables]


STATE = ("transactions", "watchlist_entries", "holding_metadata")


def test_buying_more_averages_the_cost_with_fees(repo):
    service = TransactionService()
    service.apply(add=[tx(fee=10), tx(quantity=2.5, price=130, day="2026-03-01")])
    quantity, average, bought = held(repo)
    assert quantity == 12.5 and bought == "2026-01-10"
    assert average == pytest.approx((1010 + 325) / 12.5)


def test_selling_keeps_the_average_and_a_full_sale_keeps_the_history(repo):
    service = TransactionService()
    service.apply(add=[tx(), tx("sell", 4, 150, "2026-02-01")])
    assert held(repo) == (6, 100, "2026-01-10")
    service.apply(add=[tx("sell", 6, 160, "2026-03-01")])
    assert held(repo) is None
    assert repo.is_on_watchlist("default", "VWCE.DE")
    assert len(service.list(symbol="VWCE.DE")) == 3
    # Buying again starts afresh, even in another currency.
    service.apply(add=[tx(quantity=1, price=200, day="2026-04-01", currency="USD")])
    assert held(repo) == (1, 200, "2026-04-01")


def test_a_sale_known_by_its_day_follows_that_days_timed_buys(repo):
    service = TransactionService()
    service.apply(add=[tx(day="2026-01-10T09:30:00+00:00")])
    service.apply(add=[tx("sell", 4, 150, "2026-01-10")])
    assert held(repo)[0] == 6


def test_dividends_do_not_change_the_holding(repo):
    TransactionService().apply(add=[tx(), tx("dividend", day="2026-05-01", amount=12.5)])
    assert held(repo) == (10, 100, "2026-01-10")


@pytest.mark.parametrize("bad, message", [
    (tx("sell", 11, day="2026-02-01"), "You had 10"),
    (tx("sell", 1, day="2025-12-01"), "You had 0"),
    (tx(currency="USD"), "recorded in EUR"),
])
def test_one_wrong_entry_saves_none(repo, bad, message):
    service = TransactionService()
    service.apply(add=[tx()])
    before = dump(*STATE)
    with pytest.raises(TransactionError, match=message):
        service.apply(add=[tx(symbol="MSFT.US"), bad])
    assert dump(*STATE) == before


def test_a_repeated_import_is_skipped_and_listed(repo):
    service = TransactionService()
    rows = [tx(import_ref="T1"), tx("sell", 2, day="2026-02-01", import_ref="T2")]
    assert len(service.apply(add=rows).created_ids) == 2
    again = service.apply(add=[*rows, tx(quantity=1, day="2026-03-01", import_ref="T3")])
    assert again.skipped == [0, 1] and len(again.created_ids) == 1
    assert held(repo)[0] == 9


def test_correct_and_delete_recompute(repo):
    service = TransactionService()
    first, second = service.apply(add=[tx(), tx(day="2026-02-01", price=200)]).created_ids
    change = service.apply(correct={first: tx(quantity=20, price=50, day="2026-01-05")})
    assert (change.before[0].quantity, change.after[0].quantity) == (10, 20)
    assert held(repo) == (30, 100, "2026-01-05")
    service.apply(delete=[first])
    assert held(repo) == (10, 200, "2026-02-01")
    with pytest.raises(TransactionError):
        service.apply(delete=[first])


def test_undo_restores_everything_exactly(repo):
    service = TransactionService()
    ids = service.apply(add=[tx(), tx(day="2026-02-01")]).created_ids
    before = dump(*STATE)
    for make in (
        lambda: service.apply(add=[tx(symbol="MSFT.US")]),  # new to the watchlist: leaves again
        lambda: service.apply(add=[tx("sell", 20, day="2026-03-01")]),
        lambda: service.apply(correct={ids[0]: tx(quantity=1)}, delete=[ids[1]]),
        lambda: service.remove_holding("VWCE.DE"),
    ):
        service.undo(make())
    assert dump("transactions", "holding_metadata") == [before[0], before[2]]
    assert [e.symbol for e in repo.get_watchlist("default")] == ["VWCE.DE"]


def test_undo_brings_back_the_watchlist_row_of_a_removed_asset(repo):
    service = TransactionService()
    repo.add_to_watchlist("default", "VWCE.DE", "World ETF", notes="core")
    service.apply(add=[tx()])
    before = repo.get_watchlist("default")[0].model_dump(exclude={"entry_id"})
    service.undo(service.remove_holding("VWCE.DE"))
    assert repo.get_watchlist("default")[0].model_dump(exclude={"entry_id"}) == before
    service.apply(add=[tx("sell", 10, 150, "2026-02-01")])
    sold = repo.get_watchlist("default")[0].model_dump(exclude={"entry_id"})
    service.undo(service.remove_holding("VWCE.DE"))  # sold, only watched
    assert repo.get_watchlist("default")[0].model_dump(exclude={"entry_id"}) == sold
    assert held(repo) is None


def test_undo_is_refused_when_a_later_sale_needs_the_buy(repo):
    service = TransactionService()
    service.apply(add=[tx()])
    more = service.apply(add=[tx(day="2026-02-01")])
    service.apply(add=[tx("sell", 15, day="2026-03-01")])
    with pytest.raises(TransactionError):
        service.undo(more)


def test_a_holding_saved_before_becomes_an_opening_buy(repo):
    entry = repo.add_to_watchlist("default", "OLD.DE", "Old holding", entry_price=None)
    repo.save_holding_metadata(entry.entry_id, quantity=3, sectors=["energy"], is_external=True)
    init_db()
    init_db()
    (opening,) = TransactionService().list(symbol="OLD.DE")
    assert (opening.source, opening.quantity, opening.price, opening.traded_at) == ("opening", 3, None, None)
    TransactionService().apply(add=[tx(symbol="OLD.DE", quantity=1)])
    # No invented average while one buy has no price; what the asset is survives.
    assert held(repo, "OLD.DE") == (4, None, None)
    meta = repo.get_holding_metadata(entry.entry_id)
    assert meta.is_external and meta.sectors == ["energy"]


def test_pence_and_pounds_mix(repo):
    TransactionService().apply(add=[
        tx(symbol="BP.L", quantity=10, price=500, currency="GBp"),
        tx(symbol="BP.L", quantity=10, price=7, currency="GBP", day="2026-02-01")])
    assert held(repo, "BP.L")[:2] == (20, 6)


class _Fx:
    rates = {"2026-01-10": 0.8, "2026-02-01": 1.0}

    def __init__(self, repo):
        pass

    def rate_on(self, currency, base, day):
        return self.rates.get(day.isoformat())


def test_the_holding_rate_is_the_cost_weighted_average_of_its_buys(repo):
    service = TransactionService()
    service.apply(add=[tx(currency="USD"), tx(currency="USD", price=300, day="2026-02-01")])
    fill = PortfolioService(fx_service_factory=_Fx).fill_entry_fx_rates
    assert fill("default", repo) == 1
    (entry,) = repo.get_watchlist("default")
    assert repo.get_holding_metadata(entry.entry_id).entry_fx_rate == pytest.approx(0.95)
    assert fill("default", repo) == 0
    # Selling keeps it; a new buy needs its own rate first.
    service.apply(add=[tx("sell", 5, day="2026-03-01", currency="USD")])
    assert repo.get_holding_metadata(entry.entry_id).entry_fx_rate == pytest.approx(0.95)
    service.apply(add=[tx(currency="USD", day="2026-03-05")])
    assert repo.get_holding_metadata(entry.entry_id).entry_fx_rate is None


def test_backup_round_trip_keeps_trades_once(repo, monkeypatch, tmp_path):
    TransactionService().apply(add=[tx(), tx("sell", 4, day="2026-02-01")])
    backup = repo.export_data()
    before = dump("transactions")
    repo.import_data(backup)
    assert dump("transactions") == before
    TransactionService().apply(add=[tx("sell", 6, day="2026-03-01")])
    repo.import_data(backup)  # sold here since: the backup must not bring it back
    assert held(repo) is None

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "other.db"))
    get_settings.cache_clear()
    init_db()
    repo.import_data(backup)
    assert held(repo) == (6, 100, "2026-01-10") and len(TransactionService().list()) == 2
    del backup["transactions"]  # an older backup
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "third.db"))
    get_settings.cache_clear()
    init_db()
    repo.import_data(backup)
    assert [t.quantity for t in TransactionService().list()] == [6]


@pytest.mark.parametrize("bad", [
    {"kind": "buy"}, {"kind": "sell", "quantity": -1}, {"kind": "dividend"},
    {"kind": "buy", "quantity": 1, "traded_at": "2199-01-01"},
    {"kind": "buy", "quantity": 1, "traded_at": "soon"},
    {"kind": "buy", "quantity": float("nan")},
])
def test_nonsense_is_refused(bad):
    with pytest.raises(ValueError):
        TransactionInput(symbol="X", **bad)


def test_timestamps_are_kept_in_utc():
    assert tx(day="2026-01-10T09:30:00+02:00").traded_at == "2026-01-10T07:30:00+00:00"


@pytest.fixture()
def client(repo, monkeypatch):
    monkeypatch.setattr(portfolio_module, "FxService", _Fx)
    return TestClient(create_app())


def test_endpoints(client, repo):
    body = {"symbol": "VWCE.DE", "kind": "buy", "quantity": 2, "price": 100, "currency": "EUR"}
    made = client.post("/api/transactions/", json=[body])
    assert made.status_code == 201
    (tx_id,) = made.json()["created_ids"]
    refused = client.post("/api/transactions/", json=[{**body, "kind": "sell", "quantity": 3}])
    assert refused.status_code == 422 and "can't sell 3" in refused.json()["detail"]
    assert client.put(f"/api/transactions/{tx_id}", json={**body, "quantity": 5}).status_code == 200
    assert held(repo)[0] == 5
    assert [t["quantity"] for t in client.get("/api/transactions/?symbol=VWCE.DE").json()] == [5]
    assert client.delete(f"/api/transactions/{tx_id}").status_code == 200
    assert client.delete(f"/api/transactions/{tx_id}").status_code == 422
    assert held(repo) is None


def test_adding_a_holding_records_a_buy_and_removing_it_forgets_it(client, repo):
    body = {"symbol": "VWCE.DE", "name": "World ETF", "quantity": 2, "entry_price": 100}
    assert client.post("/api/watchlist/", json={**body, "quantity": 0}).status_code == 422
    assert not repo.is_on_watchlist("default", "VWCE.DE")
    assert client.post("/api/watchlist/", json=body).status_code == 201
    form = {**body, "purchase_date": "2026-01-10"}
    client.post("/dashboard/watchlist/add", data=form, follow_redirects=False)
    assert held(repo)[0] == 4  # the form adds to what is owned
    entry_id = repo.get_watchlist("default")[0].entry_id
    assert client.put(f"/api/portfolio/holdings/{entry_id}/metadata?quantity=9").status_code == 409
    assert client.delete("/api/watchlist/VWCE.DE").status_code == 204
    assert TransactionService().list() == []
