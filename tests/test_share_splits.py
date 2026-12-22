"""Share splits: asked once, recorded once, undone by deleting the entry."""
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import TransactionInput
from investapp.services import share_splits, true_returns
from investapp.services.assistant import checkup, holding_changes
from investapp.services.assistant.changes import InvalidChange
from investapp.services.transactions import TransactionError, TransactionService
from investapp.storage import AppRepository, get_connection, init_db

SYMBOL = "NVDA.US"


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    init_db()
    return AppRepository()


def tx(kind="buy", quantity=10.0, price=600.0, day="2024-01-10", **more):
    return TransactionInput(symbol=SYMBOL, kind=kind, quantity=quantity, price=price, traded_at=day,
                            currency="USD", **more)


def held(repo):
    entry = next(e for e in repo.get_watchlist("default") if e.symbol == SYMBOL)
    meta = repo.get_holding_metadata(entry.entry_id)
    return meta and (meta.quantity, entry.entry_price, meta.purchase_date)


def two_splits(repo):
    repo.save_splits(SYMBOL, {"2021-07-20": (4, 1), "2024-06-10": (10, 1)})


def answers(repo):
    return [[(c.count, c.quantity) for c in p.choices] for p in share_splits.pending(repo)]


def settle(repo, count):
    choice = next(c for c in share_splits.pending(repo)[0].choices if c.count == count)
    return TransactionService().apply(add=share_splits.entries_for(repo, SYMBOL, choice))


def test_a_split_keeps_the_cost_and_deleting_it_brings_the_question_back(repo):
    service = TransactionService()
    service.apply(add=[tx(fee=10)])
    two_splits(repo)
    assert answers(repo) == [[(1, 100), (0, 10)]]  # the split before the purchase is no question
    assert held(repo) == (10, 601, "2024-01-10")  # nothing changes by itself
    change = settle(repo, 1)
    assert held(repo) == (100, pytest.approx(60.1), "2024-01-10")
    assert answers(repo) == []
    service.undo(change)
    assert held(repo) == (10, 601, "2024-01-10")
    assert answers(repo) == [[(1, 100), (0, 10)]]


def test_numbers_that_already_count_the_split_stay(repo):
    TransactionService().apply(add=[tx(quantity=100, price=60)])
    two_splits(repo)
    settle(repo, 0)
    assert held(repo) == (100, 60, "2024-01-10")
    assert answers(repo) == []


def test_several_splits_are_one_question(repo):
    TransactionService().apply(add=[tx(quantity=1, price=800, day="2021-01-10")])
    two_splits(repo)
    assert answers(repo) == [[(2, 40), (1, 10), (0, 1)]]
    settle(repo, 1)  # typed in after the first split, before the second
    assert held(repo)[0] == 10 and answers(repo) == []
    assert [t.quantity for t in TransactionService().list(symbol=SYMBOL) if t.kind == "split"] == [10, 1]


def test_a_split_is_never_recorded_twice(repo):
    service = TransactionService()
    service.apply(add=[tx()])
    split = tx("split", 10, day="2024-06-10")
    service.apply(add=[split])
    assert service.apply(add=[split, split]).skipped == [0, 1]
    assert held(repo)[0] == 100
    repo.save_splits(SYMBOL, {"2024-06-07": (10, 1)})  # another source, another date
    assert answers(repo) == []
    second = service.apply(add=[tx("split", 2, day="2025-06-10")]).created_ids[0]
    with pytest.raises(TransactionError, match="already recorded"):
        service.apply(correct={second: split})
    with pytest.raises(TransactionError, match="another kind"):
        service.apply(correct={second: tx()})
    service.apply(correct={second: tx("split", 3, day="2025-06-10")})
    assert held(repo)[0] == 300


def test_trades_on_the_day_of_the_split_are_in_new_shares(repo):
    service = TransactionService()
    service.apply(add=[tx(), tx("buy", 5, 120, "2024-06-10"), tx("split", 10, day="2024-06-10"),
                       tx("sell", 50, 130, "2024-06-10T14:00:00+00:00")])
    assert held(repo)[0] == 55


def test_a_later_sale_in_new_shares_leaves_only_answers_that_fit(repo):
    service = TransactionService()
    service.apply(add=[tx(quantity=100, price=60), tx("sell", 60, 130, "2024-08-01")])
    repo.save_splits(SYMBOL, {"2024-06-10": (1, 10)})  # 100 would become 10, too few for the sale
    assert answers(repo) == []


def test_an_undated_holding_counts_from_the_day_it_was_entered(repo):
    TransactionService().apply(add=[tx(day=None)])
    two_splits(repo)
    assert answers(repo) == []
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    repo.save_splits(SYMBOL, {tomorrow: (3, 1)})
    assert answers(repo) == [[(1, 30), (0, 10)]]


def test_check_stores_splits_and_replaces_prices_in_old_shares(repo, monkeypatch):
    TransactionService().apply(add=[tx()])
    row = {"symbol": SYMBOL, "price_currency": "USD", "change_percent": None, "data_source": "yahoo_history"}
    repo.bulk_save_price_snapshots([row | {"recorded_at": "2024-06-07", "price": 1200.0},
                                    row | {"recorded_at": "2024-06-11", "price": 121.0}])
    asked = []
    monkeypatch.setattr(share_splits, "_fetch_splits",
                        lambda s, start: asked.append(start) or {"2024-06-10": (10.0, 1.0)})
    share_splits.check(repo)  # no prices to be had: tried again next time
    assert repo.get_latest_price_snapshot(SYMBOL).price == 121
    fetched = []

    def prices(symbol, start, end):
        fetched.append(start)
        return [row | {"recorded_at": "2024-06-07", "price": 120.0},
                row | {"recorded_at": "2024-06-11", "price": 999.0}]

    monkeypatch.setattr(share_splits, "_fetch_prices", prices)
    share_splits.check(repo)
    share_splits.check(repo)
    assert asked == ["2024-01-10"] * 3 and fetched == ["2024-06-07"]
    assert [p.price for p in repo.get_price_history(SYMBOL, "2024-01-01", "2024-12-31")] == [120, 121]


def test_prices_are_fetched_again_while_yahoo_may_still_be_changing_them(repo, monkeypatch):
    today = datetime.now(UTC).date()
    old = (today - timedelta(days=30)).isoformat()
    TransactionService().apply(add=[tx(day=old)])
    row = {"symbol": SYMBOL, "price_currency": "USD", "change_percent": None, "data_source": "yahoo_history",
           "recorded_at": old, "price": 5.0}
    repo.bulk_save_price_snapshots([row])
    monkeypatch.setattr(share_splits, "_fetch_splits", lambda s, start: {today.isoformat(): (2.0, 1.0)})
    calls = []
    monkeypatch.setattr(share_splits, "_fetch_prices", lambda *a: calls.append(a) or [row])
    share_splits.check(repo)
    share_splits.check(repo)
    assert len(calls) == 2


def test_true_returns_wait_for_the_answer_and_then_count_the_split_as_no_money(repo, monkeypatch):
    days = [datetime(2024, 1, 1, tzinfo=UTC).date() + timedelta(days=i) for i in range(1200)]
    monkeypatch.setattr(true_returns, "_fetch",
                        lambda symbol, start: true_returns.Closes(days, [1.0] * len(days), "EUR"))
    TransactionService().apply(add=[tx()])
    repo.save_price_snapshot(SYMBOL, 120.0, "USD", None, "test")
    repo.upsert_fx_rates({"USDEUR=X": 1.0})
    two_splits(repo)
    assert true_returns.true_returns(repo).left_out == {SYMBOL: "split"}
    settle(repo, 1)
    result = true_returns.true_returns(repo)
    assert result.left_out == {} and result.gain == pytest.approx(result.value - 6000)


def test_the_check_up_and_the_assistant_know_splits(repo):
    TransactionService().apply(add=[tx()])
    two_splits(repo)
    assert "had a share split" in checkup._splits(repo)[0].title
    settle(repo, 1)
    assert checkup._splits(repo) == []
    assert len(holding_changes._entries(SYMBOL)) == 2
    fresh, others, _ = holding_changes.new_trades(SYMBOL, [("2024-01-10", 10.0, 600.0)])
    assert fresh == [] and others == []  # a broker's file never replaces a split
    from investapp.catalog import load_catalog
    asset = next(a for a in load_catalog() if a.symbol.startswith("NVDA"))
    with pytest.raises(InvalidChange, match="splits"):
        holding_changes.correct(asset.model_copy(update={"symbol": SYMBOL}), repo.get_asset_row(SYMBOL), quantity=5)


def test_the_page_can_ask_and_answer(repo):
    with TestClient(create_app()) as client:
        client.post("/api/transactions/", json=[tx().model_dump()])
        two_splits(repo)
        question = client.get("/api/transactions/splits").json()[0]
        assert question["splits"] == ["10 for 1 on 2024-06-10"]
        url, answer = f"/api/transactions/splits/{SYMBOL}", question["choices"][0]
        assert client.post(url, json=answer | {"quantity": 7}).status_code == 409
        assert client.post(url, json=answer).status_code == 201
        assert client.post(url, json=answer).status_code == 409
        assert client.get("/api/transactions/splits").json() == []
        assert held(repo)[0] == 100
        assert client.post("/api/transactions/", json=[tx("split", 2).model_dump() | {"traded_at": None}]).status_code == 422


def test_a_database_from_before_splits_keeps_its_entries_and_ids(repo, monkeypatch, tmp_path):
    service = TransactionService()
    service.apply(add=[tx(), tx("sell", 2, 700, "2024-02-01"), tx("sell", 1, 700, "2024-02-02")])
    service.apply(delete=[3])
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM transactions").fetchall()]
        create = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'transactions'").fetchone()["sql"]
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "old.db"))
    from investapp.config import get_settings
    get_settings.cache_clear()
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute(create.replace(", 'split'", ""))
    marks = ", ".join("?" * len(rows[0]))
    old.executemany(f"INSERT INTO transactions VALUES ({marks})", [list(r.values()) for r in rows])
    old.execute("UPDATE sqlite_sequence SET seq = 3")
    old.commit()
    old.close()
    init_db()
    init_db()
    with get_connection() as conn:
        assert [dict(r) for r in conn.execute("SELECT * FROM transactions").fetchall()] == rows
        assert conn.execute("SELECT COUNT(*) AS n FROM sqlite_master WHERE tbl_name = 'transactions' "
                            "AND name LIKE 'idx_%'").fetchone()["n"] == 2
    assert service.apply(add=[tx("split", 10, day="2024-06-10")]).created_ids == [4]
