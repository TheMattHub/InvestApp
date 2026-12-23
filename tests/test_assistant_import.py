"""Holdings from a pasted list or a broker's file. The files below are invented."""
import pytest
from fastapi.testclient import TestClient
from test_assistant import ASSETS, _asset

from investapp.app import create_app
from investapp.models import TransactionInput
from investapp.services.assistant import holdings_import as module
from investapp.services.assistant import service as service_module
from investapp.services.assistant.changes import InvalidChange
from investapp.services.assistant.holdings_import import Answers, HoldingsImport
from investapp.services.trading import controls as trading_controls
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository, init_db

LISTED = [*ASSETS,
          _asset("EUNL.DE", "iShares Core MSCI World UCITS ETF", isin="IE00B4L5Y983"),
          _asset("IWDA.AS", "iShares Core MSCI World UCITS ETF", isin="IE00B4L5Y983"),
          _asset("IWDA.L", "iShares Core MSCI World UCITS ETF", isin="IE00B4L5Y983", currency="USD")]


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "import.db"))
    for m in (service_module, module):
        monkeypatch.setattr(m, "load_catalog", lambda: LISTED)
    init_db()
    return AppRepository()


def _read(repo, text, **answers):
    return HoldingsImport(repo).run(text, Answers(**answers))


def _rows(reply):
    assert reply.change_set, reply
    return {c.target: (c.after["holding"]["quantity"], c.after["entry_price"], c.after["price_currency"],
                       c.after["holding"]["purchase_date"]) for c in reply.change_set.changes}


def _keys(reply):
    return [q.key for q in reply.questions]


@pytest.mark.parametrize("text", [
    "10 VWCE at 110\n200 Enel at 6.5",
    "- I own 10 VWCE at €110\n- 200 shares of ENEL.MI @ 6.5 EUR",
    "VWCE; 10; 110\nENEL.MI; 200; 6,5",
    "VWCE,10,110\nENEL.MI,200,6.5",
    "VWCE 10 110\nEnel 200 6.5",
    "VWCE\t10\t110\nENEL.MI\t200\t6.5",
    "Ticker,Shares,Average price\nVWCE,10,110\nENEL.MI,200,6.5",
    "IE00BK5BQT80; 10; 110 €\nENEL.MI; 200; 6,50 €",
])
def test_simple_lists_are_read(repo, text) -> None:
    assert _rows(_read(repo, text)) == {
        "VWCE.DE": (10, 110, "EUR", None), "ENEL.MI": (200, 6.5, "EUR", None)}


def test_a_positions_file_with_a_preamble_totals_and_italian_numbers(repo) -> None:
    text = ("Conto;XX00\nData;22/12/2026\n\n"
            "Titolo;ISIN;Quantità;Prezzo medio di carico (EUR);Prezzo di mercato;Divisa\n"
            "VANGUARD FTSE ALL-WORLD;IE00BK5BQT80;1.250,5;98,12;140,00;EUR\n"
            "Liquidità;;;;;EUR\nTotale;;;;175.070,00;\n")
    reply = _read(repo, text)
    assert _rows(reply) == {"VWCE.DE": (1250.5, 98.12, "EUR", None)}
    assert reply.left_out == ["2 lines without an asset or a number of shares"]


def test_trades_are_netted_newest_first_and_other_lines_are_named(repo) -> None:
    text = ("Action,Time,ISIN,Ticker,Name,No. of shares,Price / share,Currency (Price / share)\n"
            "Interest,2024-06-01 10:00,IE00BK5BQT80,VWCE,Vanguard,10,0.5,EUR\n"
            "Market sell,2024-05-01 10:00,IE00BK5BQT80,VWCE,Vanguard,5,130,EUR\n"
            "Market buy,2024-03-02 10:00,IE00BK5BQT80,VWCE,Vanguard,10,120,EUR\n"
            "Market buy,2024-01-15 10:00,IE00BK5BQT80,VWCE,Vanguard,10,100,EUR\n"
            "Market sell,2024-02-01 10:00,,ENEL,Enel,5,6.1,EUR\n"
            "Market buy,2024-01-01 10:00,,ENEL,Enel,5,6.0,EUR\n")
    reply = _read(repo, text)
    assert _rows(reply) == {"VWCE.DE": (15, 110, "EUR", "2024-01-15")}
    assert reply.left_out == ["1 line of type “Interest”", "Enel, which you have sold completely"]
    assert "splits" in reply.text


HEAD = "Type,Date,Ticker,Quantity,Price\n"
FIRST = HEAD + "Buy,2024-01-15,VWCE,10,100\nBuy,2024-03-02,VWCE,10,120\n"


def _apply(repo, text, **answers):
    log = service_module.AssistantService(repo).log
    return log.apply(_read(repo, text, **answers).change_set.set_id)


def _recorded(symbol="VWCE.DE"):
    return [(t.kind, t.traded_at, t.quantity, t.price) for t in TransactionService().list(symbol=symbol)[::-1]]


def test_each_trade_is_recorded_and_a_longer_file_adds_only_what_is_new(repo) -> None:
    reply = _read(repo, FIRST)
    assert "1 holding with 2 trades" in reply.text
    assert "2 trades, 15 Jan 2024 to 2 Mar 2024" in [x.after for x in reply.change_set.changes[0].lines]
    _apply(repo, FIRST)
    assert _recorded() == [("buy", "2024-01-15", 10, 100), ("buy", "2024-03-02", 10, 120)]
    assert _read(repo, FIRST).text == "There is nothing new in this list."
    longer = FIRST + "Buy,2024-03-02,VWCE,10,120\nSell,2024-05-01,VWCE,5,130\n"  # one more, equal to the last
    assert _rows(_read(repo, longer))["VWCE.DE"][0] == 25
    found = _apply(repo, longer)
    assert len(_recorded()) == 4
    service_module.AssistantService(repo).log.undo(found.set_id)
    assert len(_recorded()) == 2


def test_a_file_with_only_later_sales_continues_the_record(repo) -> None:
    _apply(repo, FIRST)
    sale = HEAD + "Sell,2024-05-01,VWCE,5,130\n"
    assert _rows(_read(repo, sale))["VWCE.DE"][0] == 15
    _apply(repo, HEAD + "Sell,2024-05-01,VWCE,20,130\n")
    assert repo.get_asset_row("VWCE.DE")["holding"] is None and len(_recorded()) == 3
    assert "more shares are sold" in _read(repo, HEAD + "Sell,2024-06-01,ENEL,5,6\n").left_out[0]


def test_trades_and_a_holding_typed_before(repo) -> None:
    _apply(repo, "20 VWCE at 111")
    assert _keys(_read(repo, FIRST)) == ["held"]
    assert _rows(_read(repo, FIRST, held="add"))["VWCE.DE"][0] == 40
    assert _read(repo, FIRST, held="keep").change_set is None
    _apply(repo, FIRST, held="replace")
    assert _rows(_read(repo, "1 Enel at 6"))  # the record is still sound
    assert [t[2:] for t in _recorded()] == [(10, 100), (10, 120)]


def test_one_total_becomes_its_trades_but_typed_trades_stay(repo) -> None:
    _apply(repo, "Ticker,Quantity,Average price,Purchase date\nVWCE,20,110,2024-01-15\n")
    _apply(repo, FIRST)  # the same total, so no question
    assert len(_recorded()) == 2
    service = TransactionService()
    service.apply(delete=[t.tx_id for t in service.list(symbol="VWCE.DE")], add=[
        TransactionInput(symbol="VWCE.DE", kind="buy", quantity=10, price=p, traded_at=d, currency="EUR", note="mine")
        for d, p in (("2024-01-15", 100), ("2024-03-02", 120))])
    assert _read(repo, FIRST).text == "There is nothing new in this list."


def test_another_export_of_the_same_trades_adds_nothing(repo) -> None:
    _apply(repo, HEAD + "Buy,2025-01-10,ENEL,10,6.10\nBuy,2025-01-10,ENEL,10,6.10\n")
    for price in ("6.1004", "6.1049"):
        same = HEAD + f"Buy,2025-01-10,ENEL,10,{price}\n" * 2
        assert _read(repo, same).text == "There is nothing new in this list."
    cost = "Type,Date,Ticker,Quantity,Cost basis\n" + "Buy,2025-01-10,ENEL,10,61.05\n" * 2
    assert _read(repo, cost).text == "There is nothing new in this list."
    third = HEAD + "Buy,2025-01-10,ENEL,10,6.1004\n" * 3  # each entry stands for one trade
    assert _rows(_read(repo, third))["ENEL.MI"][0] == 30


def test_a_look_alike_at_another_price_is_pointed_out(repo) -> None:
    _apply(repo, HEAD + "Buy,2025-01-10,ENEL,10,6.10\n")
    (change,) = _read(repo, HEAD + "Buy,2025-01-10,ENEL,10,6.30\n").change_set.changes
    assert any(x.label == "Please check" and "10 Jan 2025" in x.after for x in change.lines)


def test_trades_typed_by_hand_and_sold_are_not_recorded_twice(repo) -> None:
    TransactionService().apply(add=[
        TransactionInput(symbol="ENEL.MI", kind=k, quantity=10, price=p, traded_at=d, currency="EUR")
        for k, d, p in (("buy", "2024-01-10", 6), ("sell", "2024-02-10T09:30:00+00:00", 6.5))])
    text = HEAD + "Buy,2024-01-10,ENEL,10,6\nSell,2024-02-10,ENEL,10,6.5\nBuy,2024-03-10,ENEL,4,6.2\n"
    assert _rows(_read(repo, text))["ENEL.MI"][:2] == (4, 6.2)
    _apply(repo, text)
    assert [t[0] for t in _recorded("ENEL.MI")] == ["buy", "sell", "buy"]


FULL = ("date;type;isin;shares;price;amount;fee;tax;currency\n"
        "2024-01-15;Buy;IE00BK5BQT80;10;100,00;-1.000,00;-1,00;;EUR\n"
        "2024-03-02;Buy;IE00BK5BQT80;10;120,00;-1.200,00;-1,00;;EUR\n"
        "2024-05-01;Sell;IE00BK5BQT80;5;130,00;650,00;-1,00;;EUR\n"
        "2024-06-03;Dividend;IE00BK5BQT80;15;0,50;7,50;;1,50;EUR\n"
        "2024-06-30;Fee;IE00BK5BQT80;;;-2,00;;;EUR\n"
        "2024-06-30;Custody fee;;;;-3,00;;;EUR\n")


def _all(symbol="VWCE.DE"):
    return [(t.kind, t.traded_at, t.amount or t.price, t.fee, t.currency)
            for t in TransactionService().list(symbol=symbol)[::-1]]


def test_fees_and_dividends_are_recorded_once_and_undone(repo) -> None:
    reply = _read(repo, FULL)
    assert "1 holding with 3 trades, 1 dividend and 1 fee" in reply.text
    assert reply.left_out == ["1 line with a fee or dividend of no particular asset"]
    lines = [x.after for x in reply.change_set.changes[0].lines]
    assert "Dividend of 6 EUR, 3 Jun 2024" in lines and "Fee of 2 EUR, 30 Jun 2024" in lines and "3 EUR" in lines
    found = _apply(repo, FULL)
    assert _all() == [
        ("buy", "2024-01-15", 100, 1, "EUR"), ("buy", "2024-03-02", 120, 1, "EUR"), ("sell", "2024-05-01", 130, 1, "EUR"),
        ("dividend", "2024-06-03", 6, 0, "EUR"), ("fee", "2024-06-30", 2, 0, "EUR")]
    assert repo.get_asset_row("VWCE.DE")["entry_price"] == pytest.approx(110.1)
    assert _read(repo, FULL).text == "There is nothing new in this list."
    longer = _read(repo, FULL + "2024-09-03;Dividend;IE00BK5BQT80;15;0,60;9,00;;1,80;EUR\n")
    assert "1 holding with 1 dividend." in longer.text
    service_module.AssistantService(repo).log.undo(found.set_id)
    assert _all() == []


def test_a_file_taken_in_before_fees_were_read_gets_only_its_fees(repo) -> None:
    trades = "".join(line + "\n" for line in FULL.splitlines()[:4])
    _apply(repo, trades.replace("-1,00", ""))
    assert [t[3] for t in _all()] == [0, 0, 0]
    (change,) = _read(repo, trades).change_set.changes
    assert not change.trade.add and len(change.trade.correct) == 3
    assert "to 3 trades recorded without them" in [x.after for x in change.lines]
    found = _apply(repo, trades)
    assert [t[3] for t in _all()] == [1, 1, 1] and _read(repo, trades).change_set is None
    service_module.AssistantService(repo).log.undo(found.set_id)
    assert [t[3] for t in _all()] == [0, 0, 0]


def test_a_trade_typed_by_hand_keeps_its_price_and_gets_no_second_fee(repo) -> None:
    TransactionService().apply(add=[TransactionInput(
        symbol="VWCE.DE", kind="buy", quantity=10, price=100.1, traded_at="2024-01-15", currency="EUR")])
    assert _read(repo, "".join(line + "\n" for line in FULL.splitlines()[:2])).change_set is None


PAID = "Date,Type,Ticker,Amount,Currency\n"


@pytest.mark.parametrize(("day", "amount", "known", "held_back"), [
    ("2024-06-03", 6.0, True, False), ("2024-06-05", 6.04, True, False),  # booked later, rounded
    ("2024-06-05", 7.5, False, True),  # before tax
    ("2024-07-03", 6.0, False, False)])  # next month's
def test_a_dividend_typed_by_hand_is_not_recorded_twice(repo, day, amount, known, held_back) -> None:
    _apply(repo, FIRST)
    TransactionService().apply(add=[
        TransactionInput(symbol="VWCE.DE", kind="dividend", amount=amount, traded_at=day, currency="EUR")])
    reply = _read(repo, PAID + "2024-06-03,Dividend,VWCE,6.00,EUR\n")
    assert (reply.change_set is None) == (known or held_back)
    assert any("another amount" in x for x in reply.left_out) == held_back


def test_two_equal_dividends_on_one_day_are_two(repo) -> None:
    _apply(repo, FIRST)
    text = PAID + "2024-06-03,Dividend,VWCE,6.00,EUR\n" * 2
    _apply(repo, PAID + "2024-06-03,Dividend,VWCE,6.00,EUR\n")
    _apply(repo, text)
    assert [t[0] for t in _all()].count("dividend") == 2 and _read(repo, text).change_set is None


def test_dividends_need_a_recorded_buy_from_before(repo) -> None:
    _apply(repo, FIRST)
    reply = _read(repo, PAID + "2023-06-03,Dividend,VWCE,6.00,EUR\n2024-06-03,Dividend,ENEL,5.00,EUR\n")
    assert reply.change_set is None
    assert any("from before 15 Jan 2024" in x for x in reply.left_out)
    assert any(x.startswith("ENEL, a dividend or fee of something") for x in reply.left_out)


def test_a_dividend_after_everything_was_sold(repo) -> None:
    full = HEAD + "Buy,2024-01-15,VWCE,10,100\nSell,2024-05-01,VWCE,10,130\n"
    _apply(repo, HEAD + "Buy,2024-01-15,VWCE,10,100\n")
    _apply(repo, full)
    before = repo.get_asset_row("VWCE.DE")
    text = full + "Dividend,2024-05-10,VWCE,10,0.5\n"
    assert "1 asset with 1 dividend" in _read(repo, text).text
    _apply(repo, text)
    assert _all()[-1] == ("dividend", "2024-05-10", 5, 0, "EUR") and repo.get_asset_row("VWCE.DE") == before
    assert _read(repo, text).change_set is None


def test_whether_tax_is_already_off_is_worked_out_or_asked(repo) -> None:
    _apply(repo, FIRST)
    head = "Date,Type,Ticker,Quantity,Price,Total,Tax,Currency\n"
    for each, total in (("0.50", "10.00"), ("0.50", "8.00")):  # 20 shares: before tax, after tax
        (change,) = _read(repo, f"{head}2024-06-03,Dividend,VWCE,20,{each},{total},2.00,EUR\n").change_set.changes
        assert change.trade.add[0].amount == 8
    unclear = f"{head}2024-06-03,Dividend,VWCE,,,10.00,2.00,EUR\n"
    assert _keys(_read(repo, unclear)) == ["tax_is_off"]
    for answer, amount in (("yes", 10), ("no", 8)):
        assert _read(repo, unclear, tax_is_off=answer).change_set.changes[0].trade.add[0].amount == amount
    net = unclear.replace("Total", "Net amount")
    assert _read(repo, net).change_set.changes[0].trade.add[0].amount == 10


def test_fees_and_amounts_in_another_currency(repo) -> None:
    text = ("Action,Time,Ticker,No. of shares,Price / share,Currency (Price / share),Total,Currency (Total),"
            "Withholding tax,Currency (Withholding tax),Currency conversion fee,Currency (Currency conversion fee)\n"
            "Market buy,2024-01-15 10:00,IWDA.L,10,100.00,USD,920.15,EUR,,,0.15,EUR\n"
            "Dividend (Ordinary),2024-06-03 10:00,IWDA.L,10,0.50,USD,3.90,EUR,0.75,USD,,\n")
    assert _keys(_read(repo, text)) == ["tax_is_off"]
    assert "tax is in another currency" in _read(repo, text, tax_is_off="no").left_out[0]
    _apply(repo, text, tax_is_off="yes")
    assert _all("IWDA.L") == [("buy", "2024-01-15", 100, 0, "USD"), ("fee", "2024-01-15", 0.15, 0, "EUR"),
                              ("dividend", "2024-06-03", 3.9, 0, "EUR")]
    assert _read(repo, text, tax_is_off="yes").change_set is None


def test_a_price_in_pence_with_a_fee_in_pounds(repo) -> None:
    text = "Date,Type,Ticker,Quantity,Price,Commission,Currency\n2024-01-15,Buy,IWDA.L,10,500,5.00,GBX\n"
    (entry,) = _read(repo, text).change_set.changes[0].trade.add
    assert (entry.price, entry.fee, entry.currency) == (500, 500, "GBX")


def test_what_the_broker_gave_back(repo) -> None:
    text = FULL + "2024-06-10;Dividend;IE00BK5BQT80;15;0,50;-7,50;;1,50;EUR\n2024-07-01;Fee;IE00BK5BQT80;;;2,00;;;EUR\n"
    reply = _read(repo, text)
    assert {t.kind for t in reply.change_set.changes[0].trade.add} == {"buy", "sell"}
    assert sum("given back" in x for x in reply.left_out) == 2


@pytest.mark.parametrize("status", [
    "Cancelled", "Canceled", "Rejected", "Expired", "Pending", "Annullato", "Rifiutato", "Scaduto", "In attesa",
    "Storniert", "Abgelehnt", "Abgelaufen", "Ausstehend", "Annulé", "Rejeté", "Expiré", "En attente",
    "Cancelada", "Rechazado", "Caducada", "Pendiente"])
def test_an_order_that_did_not_go_through_is_no_trade(repo, status) -> None:
    text = ("date;status;type;isin;shares;price\n2024-01-15;Executed;Buy;IE00BK5BQT80;10;100,00\n"
            f"2024-01-16;{status};Buy;IE00BK5BQT80;10;100,00\n")
    reply = _read(repo, text)
    assert _rows(reply)["VWCE.DE"][0] == 10 and reply.left_out == [f"1 line with the status “{status}”"]
    with pytest.raises(InvalidChange, match=status):
        _read(repo, text.replace("Executed", status))


US = "Date,Action,Symbol,Quantity,Price,Fees & Comm,Amount\n01/15/2024,Buy,IWDA.L,10,$100.00,$4.95,-$1004.95\n"


def test_fee_columns_are_read_or_named(repo) -> None:
    assert _read(repo, US).change_set.changes[0].trade.add[0].fee == 4.95
    odd = _read(repo, US.replace("Fees & Comm", "Exchange Fee Zone B"))
    assert odd.change_set.changes[0].trade.add[0].fee == 0
    assert odd.left_out == ["The column “Exchange Fee Zone B”, which looks like a fee but which I can't read"]
    assert _read(repo, US.replace("Fees & Comm", "Exchange Fee Zone B").replace("$4.95", "")).left_out == []


def test_a_tax_with_a_line_of_its_own_is_taken_off_the_dividend(repo) -> None:
    text = US + "06/20/2024,Cash Dividend,IWDA.L,,,,$10.00\n06/20/2024,NRA Tax Adj,IWDA.L,,,,-$1.50\n"
    reply = _read(repo, text)
    assert [t.amount for t in reply.change_set.changes[0].trade.add if t.kind == "dividend"] == [8.5]
    assert reply.left_out == []
    _apply(repo, text)
    assert _read(repo, text).change_set is None
    late = _read(repo, US + "07/20/2024,NRA Tax Adj,IWDA.L,,,,-$1.50\n")
    assert late.change_set is None and "a tax of 1.5 USD on 20 Jul 2024" in late.left_out[0]
    refund = _read(repo, US + "07/21/2024,Withholding Tax,IWDA.L,,,,-$1.00\n07/20/2024,NRA Tax Adj,IWDA.L,,,,$1.50\n")
    assert any("given back" in x for x in refund.left_out)


def test_trades_without_a_day_become_one_position(repo) -> None:
    _apply(repo, "Type,Ticker,Quantity,Price\nBuy,VWCE,10,100\nBuy,VWCE,10,120\n")
    assert _recorded() == [("buy", None, 20, 110)]


def test_selling_more_than_was_bought_leaves_the_asset_out(repo) -> None:
    reply = _read(repo, "Type,Date,Ticker,Quantity,Price\nBuy,2024-01-01,VWCE,1,100\nSell,2024-02-01,VWCE,3,100\n"
                        "Buy,2024-01-01,ENEL,1,6.1\n")
    assert list(_rows(reply)) == ["ENEL.MI"]
    assert "more shares are sold than bought" in reply.left_out[0]


def test_a_number_and_a_date_with_two_readings_are_asked(repo) -> None:
    text = "Ticker;Quantity;Average price;Purchase date\nVWCE;1.250;98;03/04/2024\n"
    reply = _read(repo, text)
    assert _keys(reply) == ["decimal", "day_first"] and reply.change_set is None
    assert [(o.value, o.label) for o in reply.questions[0].options] == [(",", "1250"), (".", "1.25")]
    assert [o.label for o in reply.questions[1].options] == ["3 April", "4 March"]
    assert _rows(_read(repo, text, decimal=",", day_first="yes")) == {"VWCE.DE": (1250, 98, "EUR", "2024-04-03")}
    assert _rows(_read(repo, text, decimal=".", day_first="no")) == {"VWCE.DE": (1.25, 98, "EUR", "2024-03-04")}


def test_todays_price_is_never_taken_as_the_price_paid(repo) -> None:
    text = "Ticker,Quantity,Price\nVWCE,10,140\n"
    assert _keys(_read(repo, text)) == ["price_is_paid"]
    assert _rows(_read(repo, text, price_is_paid="no"))["VWCE.DE"][1] is None
    assert _rows(_read(repo, text, price_is_paid="yes"))["VWCE.DE"][1] == 140


def test_total_cost_becomes_a_price_and_an_asset_type_is_no_trade(repo) -> None:
    text = "Type,Ticker,Quantity,Price,Cost basis\nETF,VWCE,10,140,1100\n"
    assert _rows(_read(repo, text))["VWCE.DE"][:2] == (10, 110)


def test_unknown_columns_are_asked_by_title(repo) -> None:
    text = "Ticker,Currency,How many\nVWCE,EUR,10\n"
    reply = _read(repo, text)
    assert _keys(reply) == ["quantity_column"]
    assert _rows(_read(repo, text, quantity_column="How many"))["VWCE.DE"][0] == 10


def test_one_product_on_several_exchanges(repo) -> None:
    usd = "ISIN,Shares,Currency\nIE00B4L5Y983,3,USD\n"
    assert list(_rows(_read(repo, usd))) == ["IWDA.L"]
    ticker = "ISIN,Ticker,Shares\nIE00B4L5Y983,EUNL,3\n"
    assert list(_rows(_read(repo, ticker))) == ["EUNL.DE"]
    eur = "ISIN,Shares,Currency\nIE00B4L5Y983,3,EUR\n"
    question = _read(repo, eur).questions[0]
    assert question.key == "assets" and [o.value for o in question.options] == ["EUNL.DE", "IWDA.AS", "IWDA.L", ""]
    assert list(_rows(_read(repo, eur, assets={question.item: "IWDA.AS"}))) == ["IWDA.AS"]
    left = _read(repo, eur + "IE00BK5BQT80,1,EUR\n", assets={question.item: ""})
    assert list(_rows(left)) == ["VWCE.DE"] and left.left_out == ["IE00B4L5Y983, as you asked"]


def test_a_misspelt_name_or_a_ticker_with_another_name_is_a_question(repo) -> None:
    assert [o.value for o in _read(repo, "5 Enell at 6.1").questions[0].options][0] == "ENEL.MI"
    reply = _read(repo, "Name,Ticker,Shares\nBanana Republic Mining,ENEL,5\n")
    assert _keys(reply) == ["assets"]
    unknown = _read(repo, "Name,ISIN,Shares\nZzyzx Fund,LU0000000009,5\nEnel,,5\n")
    assert unknown.left_out == ["Zzyzx Fund (LU0000000009), which is not in InvestApp's lists"]


def test_holdings_that_are_here_already(repo) -> None:
    log = service_module.AssistantService(repo).log
    log.apply(_read(repo, "10 VWCE at 100\n5 Enel at 6.1").change_set.set_id)
    text = "10 VWCE at 120\n5 Enel at 6.1"
    reply = _read(repo, text)
    assert _keys(reply) == ["held"] and "VWCE.DE" in reply.questions[0].text and "ENEL" not in reply.questions[0].text
    assert _rows(_read(repo, text, held="replace")) == {"VWCE.DE": (10, 120, "EUR", None)}
    assert _rows(_read(repo, text, held="add")) == {"VWCE.DE": (20, 110, "EUR", None)}
    assert _read(repo, text, held="keep").change_set is None
    assert _read(repo, "10 VWCE at 100").text == "There is nothing new in this list."
    assert "no purchase price" in _read(repo, "12 VWCE", held="add").left_out[0]
    log.apply(_read(repo, text, held="add").change_set.set_id)
    several = _read(repo, text, held="replace")
    assert several.change_set is None and "several recorded" in several.left_out[0]


def test_an_import_is_shown_first_even_in_full_mode_and_undone_as_one(repo) -> None:
    service = service_module.AssistantService(repo)
    trading_controls.change({"level": 3}, None)
    found = _read(repo, "10 VWCE at 100\n5 Enel\n2 Apple Inc.\n1 IWDA.L").change_set
    assert found.status == "proposed" and not repo.get_watchlist()
    service.log.apply(found.set_id)
    assert len(repo.get_watchlist()) == 4
    service.log.undo(found.set_id)
    assert not repo.get_watchlist()


def test_unreadable_input_is_explained(repo) -> None:
    for text in ("hello there", "PK\x03\x04xlsx", "Ticker,Shares\n,\n"):
        with pytest.raises(InvalidChange):
            _read(repo, text)
    reply = _read(repo, "10 VWCE at 100\nsome words only")
    assert reply.left_out == ["“some words only”, which I could not read"]


def test_a_stray_quote_does_not_swallow_the_file(repo) -> None:
    rows = "\n".join(f"X{i},TV holder {i},1,1" for i in range(200))
    text = 'Ticker,Name,Shares,Average price\nENEL,"5.5 TV with an unclosed quote,5,6.1\nVWCE,Vanguard FTSE All-World UCITS ETF,10,110\n'
    assert _rows(_read(repo, text, assets={"ENEL": "ENEL.MI"}))["VWCE.DE"][:2] == (10, 110)
    long = text + rows + "\n" + "Y,filler,1,1\n" * 12_000  # past the csv module's field limit
    assert _read(repo, long, assets={"ENEL": "ENEL.MI"}).left_out


def test_a_wrong_paste_is_refused_quickly(repo) -> None:
    import time
    start = time.monotonic()
    reply = _read(repo, "10 VWCE at 110\n" + "word 1 " * 280_000)
    assert _rows(reply)["VWCE.DE"][0] == 10 and len(reply.left_out) == 1
    with pytest.raises(InvalidChange, match="lines"):
        _read(repo, "a b 1 2 x\n" * 100_000)
    assert time.monotonic() - start < 2


def test_api(repo) -> None:
    client = TestClient(create_app())
    ok = client.post("/api/assistant/import", json={"text": "10 VWCE at 100"}).json()
    assert ok["change_set"]["title"] == "Import holdings"
    assert client.post("/api/assistant/import", json={"text": "nothing"}).status_code == 422
    assert client.post("/api/assistant/message", json={"text": "import my holdings"}).json()["start_import"]
