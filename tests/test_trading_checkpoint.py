"""The checkpoint's rules, one by one. Everything starts from an order that may run by itself."""
import math
from datetime import UTC, datetime, timedelta

import pytest

from investapp.services.trading.checkpoint import (
    MESSAGES,
    Asset,
    Book,
    Controls,
    Inputs,
    Lock,
    OpenOrder,
    Pocket,
    Price,
    build_book,
    check,
)

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)


def _controls(**kw):
    return Controls(**{**dict(
        level=5, accounts=["sim-1"], currency="EUR", budget=1000, small_trade=100, max_trade=300, max_asset=500,
        max_day_value=600, max_day_trades=5, max_day_loss=50, max_total_loss=200), **kw})


def _asset(**kw):
    return Asset(**{**dict(symbol="AAA.DE", name="Alpha AG", isin="DE0000000001", types=frozenset({"stock"}),
                           currency="EUR", listed=True), **kw})


def _run(**kw):
    controls = kw.pop("controls", None) or _controls()
    return check(Inputs(**{**dict(
        now=NOW, account_id="sim-1", controls=controls, book=Book(), broker_is_live=False, fractional=True, side="buy",
        size_kind="amount", size=200, asset=_asset(), price=Price(10, "EUR", NOW - timedelta(minutes=5)),
        last_close=10.0, rate=1.0, cash=5000, held=0, result=0.0, fee_for=lambda v: 1.0), **kw}))


def _open(**kw):
    return OpenOrder(**{**dict(symbol="BBB.DE", side="buy", status="sending", automatic=True, quantity=10, value=200,
                               fee=1, pocket_quantity=10, updated_at=NOW), **kw})


def _code(d):
    return (d.outcome, d.code)


def test_an_order_inside_every_limit_is_sent():
    d = _run()
    assert _code(d) == ("send", "ok")
    assert d.quantity == pytest.approx(20) and d.pocket_quantity == d.quantity


@pytest.mark.parametrize(("kw", "code"), [
    ({"broker_is_live": True}, "live_not_allowed"),
    ({"takes_orders": False}, "no_orders"),
    ({"controls": _controls(paused=True)}, "paused"),
    ({"controls": _controls(level=1)}, "advice_only"),
    ({"controls": Controls()}, "not_set_up"),
    ({"account_id": ""}, "not_set_up"),
    ({"account_id": "sim-2"}, "not_set_up"),
    ({"asset": _asset(not_sold=True)}, "not_sold"),
    ({"asset": None}, "unknown_asset"),
    ({"asset": _asset(listed=False)}, "unknown_asset"),
    ({"asset": _asset(types=frozenset({"fund"}))}, "asset_not_allowed"),
    ({"side": "short"}, "bad_request"),
    ({"size_kind": "everything"}, "bad_request"),
    ({"size": -5}, "bad_request"),
    ({"size": math.nan}, "bad_request"),
    ({"size_kind": "percent_of_budget", "size": 101}, "bad_request"),
    ({"price": None}, "no_price"),
    ({"price": Price(math.nan, "EUR", NOW)}, "no_price"),
    ({"price": Price(0, "EUR", NOW)}, "no_price"),
    ({"price": Price(10, "GBP", NOW)}, "odd_price"),
    ({"price": Price(1000, "EUR", NOW)}, "odd_price"),  # pence taken for pounds
    ({"price": Price(4, "EUR", NOW)}, "odd_price"),
    ({"price": Price(10, "EUR", NOW - timedelta(days=6))}, "old_price"),
    ({"price": Price(10, "EUR", NOW + timedelta(hours=1))}, "old_price"),
    ({"rate": None}, "no_rate"),
    ({"size": 0.5}, "too_small"),
    ({"cash": 150}, "not_enough_cash"),
    ({"controls": _controls(locked_cash=4900)}, "not_enough_cash"),
    ({"side": "sell"}, "not_enough_shares"),
    ({"result": -50.0, "book": Book(day_start=0.0)}, "loss_cap"),
    ({"result": -200.0, "book": Book(day_start=-200.0)}, "loss_cap"),
    ({"open_orders": [_open(updated_at=NOW - timedelta(minutes=3))]}, "order_unclear"),
])
def test_refusals(kw, code):
    assert _code(_run(**kw)) == ("refuse", code)


@pytest.mark.parametrize(("kw", "code"), [
    ({"controls": _controls(level=2)}, "level_asks"),
    ({"controls": _controls(level=3)}, "level_asks"),
    ({"allows_automation": False}, "broker_asks"),
    ({"controls": _controls(level=4)}, "large"),
    ({"size": 301}, "large"),
    ({"price": Price(10, "EUR", NOW - timedelta(hours=20))}, "market_closed"),
    ({"price": Price(11.5, "EUR", NOW)}, "price_jump"),
    ({"last_close": None}, "no_reference"),
    ({"result": None}, "result_unknown"),
    ({"side": "sell", "held": 100}, "own_shares"),
    ({"book": Book(day_trades=5)}, "day_limit"),
    ({"book": Book(day_value=401)}, "day_limit"),
    ({"book": Book(pockets={"BBB.DE": Pocket(10, 850)})}, "over_budget"),
    ({"book": Book(realised=-850)}, "over_budget"),  # losses use the budget up
    ({"book": Book(pockets={"AAA.DE": Pocket(30, 350)})}, "asset_limit"),
    ({"book": Book(last={("AAA.DE", "sell"): NOW - timedelta(hours=2)})}, "reversal"),
])
def test_what_only_the_user_may_allow(kw, code):
    d = _run(**kw)
    assert _code(d) == ("ask", code)
    assert _code(_run(**{**kw, "approved": True})) == (
        ("refuse", "old_price") if code == "market_closed" else ("send", "ok"))


def test_gains_do_not_raise_the_budget():
    book = Book(realised=5000, pockets={"BBB.DE": Pocket(10, 900)})
    assert _code(_run(book=book)) == ("ask", "over_budget")


def test_orders_on_their_way_count_against_every_limit():
    sending = [_open(value=300), _open(symbol="CCC.DE", value=101)]
    assert _run(open_orders=sending).asks == ["day_limit"]
    assert _code(_run(open_orders=sending, cash=600)) == ("refuse", "not_enough_cash")
    sale = _open(symbol="AAA.DE", side="sell", quantity=15, pocket_quantity=15, automatic=False)
    d = _run(side="sell", size_kind="quantity", size=10, held=20, approved=True, open_orders=[sale])
    assert _code(d) == ("refuse", "not_enough_shares")


@pytest.mark.parametrize("lock", [
    Lock(kind="asset", key="aaa.de"),
    Lock(kind="asset", key="ALPHA.L", isin="DE0000000001"),  # the same share, listed elsewhere
    Lock(kind="asset", key="ALPHA.L", name="ALPHA  ag"),
    Lock(kind="type", key="stock"),
])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_a_lock_holds_even_for_an_approved_order(lock, side):
    for approved in (False, True):
        d = _run(controls=_controls(locks=[lock]), side=side, held=100, approved=approved)
        assert _code(d) == ("refuse", "locked")


def test_a_lock_without_isin_does_not_match_every_asset_without_isin():
    lock = Lock(kind="asset", key="OTHER")
    assert _run(controls=_controls(locks=[lock]), asset=_asset(isin="", name="")).outcome == "send"


@pytest.mark.parametrize(("name", "refused"), [
    ("ProShares UltraPro QQQ", True),
    ("WisdomTree NASDAQ 100 3x Daily Leveraged", True),
    ("Direxion Daily S&P 500 Bear 1X", True),
    ("Xtrackers ShortDAX Daily Inverse", True),
    ("iShares EUR Ultrashort Bond UCITS ETF", False),
    ("Vanguard Short-Term Bond ETF", False),
    ("Berkshire Hathaway B", False),
])
def test_leveraged_products(name, refused):
    assert (_run(asset=_asset(name=name)).code == "leveraged") is refused


def test_the_shipped_lists_are_not_refused_by_the_leverage_rule():
    import csv

    from investapp.config import PROJECT_ROOT
    names = [r["name"] for f in (PROJECT_ROOT / "data/universes").glob("*.csv")
             for r in csv.DictReader(f.open(encoding="utf-8"))]
    assert len(names) > 1000
    assert [n for n in names if _run(asset=_asset(name=n)).code == "leveraged"] == []


def test_repeats_and_floods():
    book = Book(last={("AAA.DE", "buy"): NOW - timedelta(minutes=9)})
    assert _code(_run(book=book)) == ("refuse", "repeat")
    assert _code(_run(open_orders=[_open(symbol="AAA.DE", status="waiting")])) == ("refuse", "repeat")
    waiting = [_open(symbol=f"X{n}", status="waiting") for n in range(10)]
    assert _code(_run(open_orders=waiting, size=400)) == ("refuse", "too_many_waiting")
    assert _run(open_orders=waiting).outcome == "send"


def test_automation_sells_only_what_it_bought():
    book = Book(pockets={"AAA.DE": Pocket(10, 100)})
    sell = dict(side="sell", size_kind="quantity", held=30, book=book)
    d = _run(**sell, size=10)
    assert d.outcome == "send" and d.pocket_quantity == 10
    assert _code(_run(**sell, size=11)) == ("ask", "own_shares")
    # Approved by the user: the user's own 20 shares go first.
    assert _run(**sell, size=15, approved=True).pocket_quantity == 0
    assert _run(**sell, size=25, approved=True).pocket_quantity == 5


def test_whole_shares_and_exchange_rate():
    d = _run(fractional=False, size=205, rate=0.9)
    assert d.quantity == 22 and d.value == pytest.approx(198)


def test_book_replays_buys_and_sales_with_fees():
    def fill(side, quantity, value, at, automatic=True, pocket=None, account="sim-1"):
        return {"kind": "filled", "created_at": at.isoformat(), "data": {
            "account_id": account, "symbol": "AAA.DE", "side": side, "quantity": quantity, "value": value, "fee": 1.0,
            "automatic": automatic, "pocket_quantity": quantity if pocket is None else pocket}}
    book = build_book([
        fill("buy", 10, 100, NOW - timedelta(days=2)),
        fill("buy", 10, 120, NOW - timedelta(days=1), automatic=False, pocket=0),
        fill("sell", 4, 60, NOW),
        fill("buy", 99, 999, NOW, account="sim-0"),
    ], "sim-1", NOW)
    assert book.pockets["AAA.DE"].quantity == pytest.approx(6)
    assert book.tied_up == pytest.approx(60.6)
    assert book.realised == pytest.approx(59 - 40.4)
    assert (book.day_trades, book.day_value) == (1, 60)
    assert book.result({}) is None
    assert book.result({"AAA.DE": 10}) == pytest.approx(18.6 - 0.6)


def test_messages_for_the_ai_hold_no_digits():
    assert not [m for m in MESSAGES.values() if any(ch.isdigit() for ch in m)]
