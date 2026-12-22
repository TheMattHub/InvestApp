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
            "Dividend,2024-06-01 10:00,IE00BK5BQT80,VWCE,Vanguard,10,0.5,EUR\n"
            "Market sell,2024-05-01 10:00,IE00BK5BQT80,VWCE,Vanguard,5,130,EUR\n"
            "Market buy,2024-03-02 10:00,IE00BK5BQT80,VWCE,Vanguard,10,120,EUR\n"
            "Market buy,2024-01-15 10:00,IE00BK5BQT80,VWCE,Vanguard,10,100,EUR\n"
            "Market sell,2024-02-01 10:00,,ENEL,Enel,5,6.1,EUR\n"
            "Market buy,2024-01-01 10:00,,ENEL,Enel,5,6.0,EUR\n")
    reply = _read(repo, text)
    assert _rows(reply) == {"VWCE.DE": (15, 110, "EUR", "2024-01-15")}
    assert reply.left_out == ["1 line of type “Dividend”", "Enel, which you have sold completely"]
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
