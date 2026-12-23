"""Share splits: asked once, recorded once, undone by deleting the entry."""
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import AssetCandidate, TransactionInput
from investapp.services import share_splits, true_returns
from investapp.services.assistant import checkup, holding_changes, holdings_import
from investapp.services.assistant import service as service_module
from investapp.services.assistant.service import AssistantService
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
    seen = holding_changes.new_trades(SYMBOL, [holding_changes.FileTrade("2024-01-10", 10.0, 600.0)])
    assert seen.fresh == [] and seen.others == []  # a broker's file never replaces a split


@pytest.fixture()
def owned(repo, monkeypatch):
    """10 bought at 600 before a 10 for 1 split. The function imports lines of a broker's file."""
    asset = AssetCandidate(asset_id="nvda-us", symbol=SYMBOL, name="NVIDIA Corporation", asset_type="stock",
                           regions=["United States"], sectors=["technology"], risk_level="growth", notes="",
                           price_currency="USD")
    for module in (holdings_import, service_module):
        monkeypatch.setattr(module, "load_catalog", lambda: [asset])
    TransactionService().apply(add=[tx()])
    repo.save_splits(SYMBOL, {"2024-06-10": (10, 1)})

    def load(*lines, title="Date,Type,Ticker,Shares,Price,Currency", **answers):
        return holdings_import.HoldingsImport(repo).run(
            "\n".join([title, *lines]), holdings_import.Answers(**answers))
    return load


def after(reply):
    assert reply.change_set, reply
    return reply.change_set.changes[0].after["holding"]["quantity"]


THEN, TODAY = "2024-01-10,buy,NVDA,10,600,USD", "2024-01-10,buy,NVDA,100,60,USD"
OTHER_THEN, OTHER_TODAY = "2024-02-10,buy,NVDA,5,700,USD", "2024-02-10,buy,NVDA,50,70,USD"


@pytest.mark.parametrize("counted", [0, 1])
def test_a_file_in_either_kind_of_shares_is_recognised(repo, owned, counted):
    settle(repo, counted)
    if not counted:  # the record is in today's shares
        old = next(t for t in TransactionService().list(symbol=SYMBOL) if t.kind == "buy")
        TransactionService().apply(correct={old.tx_id: tx(quantity=100, price=60)})
    for line in (THEN, TODAY):
        assert "nothing new" in owned(line).text
    assert after(owned(THEN, OTHER_THEN)) == after(owned(TODAY, OTHER_TODAY)) == 150


def test_a_file_that_shows_nothing_recorded_is_asked_about(repo, owned):
    settle(repo, 1)
    question = owned(OTHER_TODAY).questions
    assert [q.key for q in question] == ["held"]
    question = owned(OTHER_TODAY, held="replace").questions[0]
    assert question.key == "shares_are" and [o.label[:4] for o in question.options] == ["50, ", "500,"]
    assert after(owned(OTHER_TODAY, held="replace", shares_are="today")) == 50
    assert after(owned(OTHER_TODAY, held="add", shares_are="today")) == 150
    reply = owned(OTHER_THEN, held="add", shares_are="then")
    assert after(reply) == 150
    assert "5 bought then count as 50 now" in [line.after for line in reply.change_set.changes[0].lines]
    # Taken in, it is known the next time, whichever way it is shown.
    AssistantService(repo).log.apply(reply.change_set.set_id)
    assert held(repo)[0] == 150
    for lines in ((THEN, OTHER_THEN), (TODAY, OTHER_TODAY), (OTHER_TODAY,)):
        assert "nothing new" in owned(*lines).text


def test_trades_after_the_split_need_no_question(repo, owned):
    settle(repo, 1)
    assert after(owned("2024-07-01,sell,NVDA,30,120,USD", held="add")) == 70


def test_an_unanswered_split_comes_before_old_trades(repo, owned):
    assert "nothing new" in owned(TODAY).text  # the same trade, in other shares
    reply = owned(OTHER_TODAY, held="add")
    assert reply.change_set is None and "Portfolio page first" in reply.left_out[0]


def test_a_list_of_positions_is_in_todays_shares(repo, owned):
    settle(repo, 1)
    title = "Ticker,Shares,Average price,Currency,Purchase date"
    assert after(owned("NVDA,120,60,USD,2024-01-10", title=title, held="replace")) == 120
    assert after(owned("NVDA,120,60,USD,2024-01-10", title=title, held="add")) == 220
    reply = owned("NVDA,120,60,USD,2024-01-10", title=title, held="replace")
    AssistantService(repo).log.apply(reply.change_set.set_id)
    assert held(repo) == (120, 60, "2024-01-10")


def test_trades_without_prices_are_not_guessed_after_a_split(repo, owned):
    settle(repo, 1)
    reply = owned("2024-02-10,buy,NVDA,5,,USD", held="replace")
    assert reply.change_set is None and "lack a day or a price" in reply.left_out[0]


def test_owning_a_number_means_todays_shares(repo, owned):
    settle(repo, 1)
    reply = AssistantService(repo, always_ask=True).handle("I own 150 NVDA")
    assert after(reply) == 150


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
