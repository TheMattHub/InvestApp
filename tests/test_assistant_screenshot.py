"""Rows out of the words that the browser read in a screenshot. Every screen here is invented."""
import pytest
from fastapi.testclient import TestClient
from test_assistant import ASSETS

from investapp.app import create_app
from investapp.services.assistant import screenshot
from investapp.services.assistant.screenshot import Word, read
from investapp.storage import init_db


@pytest.fixture(autouse=True)
def _catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "shot.db"))
    monkeypatch.setattr(screenshot, "load_catalog", lambda: ASSETS)
    init_db()


def _words(*cells, sure=95.0) -> list[Word]:
    """Cells as (x, y, text), or (x, y, text, height); a letter is half as wide as it is high."""
    out = []
    for x, y, text, *height in cells:
        h = height[0] if height else 20
        for part in text.split():
            out.append(Word(text=part, sure=sure, x0=x, y0=y, x1=x + len(part) * h / 2, y1=y + h))
            x = out[-1].x1 + h / 4
    return out


def _got(words):
    return [(r.name, r.isin, r.quantity, r.price, r.currency) for r in read(words).rows]


def test_a_table_is_read_by_its_titles_and_look_alike_letters_in_an_isin_are_repaired() -> None:
    titles = [(10, 50, "Titolo"), (400, 50, "ISIN"), (600, 50, "QuantitA"), (750, 50, "Prezzo medio"),
              (950, 50, "Prezzo"), (1100, 50, "Controvalore")]
    rows = [(10, 100, "Vanguard FTSE All-World"), (400, 100, "IEOOBKSBQT80"), (600, 100, "40"), (750, 100, "101,50"),
            (950, 100, "128,34 EUR"), (1100, 100, "5.133,60 EUR"), (10, 122, "UCITS ETF"),
            (10, 160, "Zzyzx Corp."), (400, 160, "US0000000001"), (600, 160, "1.250"), (950, 160, "2,10 USD")]
    reading = read(_words(*titles, *rows))
    assert _got(_words(*titles, *rows)) == [
        ("Vanguard FTSE All-World UCITS ETF", "IE00BK5BQT80", "40", "101.50", "EUR"),
        ("Zzyzx Corp.", "US0000000001", "1250", "", "USD")]  # today's price is not taken as the price paid
    assert reading.decimal == "." and [r.check for r in reading.rows] == [[], ["isin"]]


@pytest.mark.parametrize("line", ["40 shares · Avg. price 101.50 €", "40 azioni · Prezzo medio 101.50 €",
                                  "x 40 · Avg cost €101.50", "Qty: 40 Average price 101.50 EUR"])
def test_an_apps_list_is_read_by_its_share_counts(line) -> None:
    got = _got(_words((10, 10, "Portfolio"), (10, 40, "7,329.40 €", 40),
                      (60, 100, "Vanguard FTSE All-World"), (600, 100, "5,133.60 €"), (60, 126, line), (600, 126, "+26.44 %"),
                      (60, 180, "Enel"), (600, 180, "€1,442.00"), (60, 206, "x 200"), (600, 206, "-3.10 %")))
    assert got == [("Vanguard FTSE All-World", "", "40", "101.50", "EUR"), ("Enel", "", "200", "", "")]


def test_the_page_of_one_asset() -> None:
    got = _got(_words((10, 10, "Enel", 40), (10, 60, "1.442,00 €", 40), (10, 200, "La tua posizione"),
                      (10, 240, "Azioni"), (600, 240, "200"), (10, 280, "Prezzo medio"), (600, 280, "6,105 €"),
                      (10, 320, "ISIN"), (600, 320, "ITO003128367")))
    assert got == [("Enel", "ITO003128367", "200", "6.105", "EUR")]


@pytest.mark.parametrize(("label", "price"), [("Buy in", "150.10"), ("Ø Einstand", "150.10"), ("Average volume", ""),
                                               ("Buying power", ""), ("Dividends paid", "")])
def test_the_price_paid_goes_by_many_names_on_the_page_of_one_asset(label, price) -> None:
    ((_, _, quantity, paid, _),) = _got(_words((10, 10, "Enel", 40), (10, 240, "Shares"), (600, 240, "200"), (10, 280, label),
                                              (600, 280, "€150.10"), (10, 320, "ISIN"), (600, 320, "IT0003128367")))
    assert (quantity, paid) == ("200", price)


@pytest.mark.parametrize(("below", "name"), [
    ([(10, 160, "Totale"), (900, 160, "136.357,00 €")], "Vanguard FTSE All-World"),
    ([(10, 160, "Totale portafoglio")], "Vanguard FTSE All-World"),
    ([(10, 122, "Value Factor UCITS ETF")], "Vanguard FTSE All-World Value Factor UCITS ETF")])
def test_a_total_below_a_table_is_not_part_of_the_last_name(below, name) -> None:
    got = _got(_words((10, 50, "Titolo"), (600, 50, "Quantità"), (900, 50, "Valore"),
                      (10, 100, "Vanguard FTSE All-World"), (600, 100, "40"), (900, 100, "5.133,60 €"), *below))
    assert [r[0] for r in got] == [name]


def test_without_share_counts_the_names_wait_for_them() -> None:
    got = _got(_words((10, 10, "Portfolio"), (600, 10, "€ 7,329.40"), (10, 100, "MSCI World"), (600, 100, "€ 5,288.22"),
                      (10, 150, "Total"), (600, 150, "€ 5,288.22")))
    assert got == [("MSCI World", "", "", "", "")]


def test_doubts_are_marked_and_a_repeated_row_counts_once() -> None:
    cells = (10, 100, "Enel"), (600, 100, "€ 1.00"), (10, 126, "x 200")
    again = (10, 300, "Enel"), (600, 300, "€ 1.00"), (10, 326, "x 200")
    rows = read(_words(*cells, *again, sure=40)).rows
    assert len(rows) == 1 and set(rows[0].check) == {"name", "quantity"}


def test_an_unclear_decimal_sign_stays_as_written() -> None:
    reading = read(_words((10, 100, "Enel"), (10, 126, "x 1.250")))
    assert reading.decimal is None and reading.rows[0].quantity == "1.250"


def test_nothing_useful_gives_no_rows() -> None:
    assert read([]).rows == [] and _got(_words((10, 10, "Good morning"), (10, 50, "10:45"))) == []


def test_api() -> None:
    client = TestClient(create_app())
    words = [w.model_dump() for w in _words((10, 100, "Enel"), (10, 126, "x 200"))]
    assert client.post("/api/assistant/screenshot", json={"words": words}).json()["rows"][0]["quantity"] == "200"
    assert client.post("/api/assistant/screenshot", json={"words": words * 2000}).status_code == 422
    for name in ("tesseract.min.js", "worker.min.js", "core.wasm.js", "eng.traineddata.gz"):
        assert client.get(f"/static/ocr/{name}").status_code == 200
