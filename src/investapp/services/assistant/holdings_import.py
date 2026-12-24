"""Take in what a person owns from a pasted list or a broker's CSV file. No AI sees any of it.

The person sends the text; the reply is either questions (is 1.250 a thousand or one and a quarter,
which of two listings) or the finished list of changes. Every answer comes back together with the
same text, so nothing is kept in between and nothing is guessed on the way.
"""
import csv
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from investapp.catalog import by_symbol, load_catalog
from investapp.models import AssetCandidate
from investapp.services import bonds, listings, share_splits
from investapp.services.assistant import commands, holding_changes
from investapp.services.assistant.assets import find_assets, similar_assets
from investapp.services.assistant.changes import (
    Change,
    ChangeSet,
    InvalidChange,
    Line,
    day_text,
    number_text,
)
from investapp.services.assistant.holding_changes import FilePayment, FileTrade
from investapp.services.assistant.service import (
    AssistantService,
)
from investapp.services.fx import MINOR_UNIT_CURRENCIES, normalize_money
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository

MAX_TEXT = 2_000_000
MAX_ASSETS = 300
MAX_LINE, MAX_LINES = 300, 5000  # of a list without column titles
_HEADER_WITHIN = 40  # broker files often start with the account's details

# Column titles in English, Italian, German, French and Spanish, as plain() leaves them.
_TITLES: dict[str, str] = {
    "isin": "isin|isin code|codice isin|code isin|codigo isin|symbol isin|isin wkn",
    "symbol": "symbol|ticker|ticker symbol|simbolo|symbole|kurzel",
    "name": "name|product|instrument|security|security name|asset|asset name|holding|description|company|fund"
            "|titolo|strumento|descrizione|nome|prodotto|wertpapier|bezeichnung|titel|produkt|instrument name"
            "|libelle|produit|nom|producto|nombre|investment",
    "quantity": "quantity|qty|shares|units|no of shares|number of shares|no of units|quantita|numero quote|numero di quote|q ta|qta"
                "|anzahl|stuck|stucke|menge|nominale|quantite|nombre de parts|cantidad|titulos|participaciones",
    "paid": "average price|avg price|avg cost|average cost|average cost per share|average buy price|entry price"
            "|purchase price|buy price|cost price|cost per share|unit cost|break even price|bep|open price"
            "|prezzo medio|prezzo medio di carico|prezzo di carico|prezzo carico|p medio carico|pmc|prezzo di acquisto"
            "|einstandskurs|kaufkurs|kaufpreis|durchschnittspreis|einstandspreis|pru|prix de revient"
            "|prix de revient unitaire|prix d achat|precio medio|precio de compra",
    "price": "price|price share|unit price|price per share|share price|trade price|execution price|t price|prezzo|prezzo unitario"
             "|prezzo eseguito|kurs|preis|ausfuhrungskurs|cours|prix|precio|cotizacion",
    "cost": "cost basis|total cost|book cost|book value|purchase value|invested|amount invested|costo totale"
            "|controvalore di carico|valore di carico|einstandswert|kaufwert|prix de revient total|coste total",
    "currency": "currency|ccy|instrument currency|price currency|valuta|divisa|wahrung|devise|moneda",
    "date": "date|trade date|purchase date|buy date|open date|transaction date|execution date|time|date time|datetime"
            "|data|data operazione|data acquisto|data eseguito|datum|kaufdatum|handelstag|buchungstag|fecha"
            "|fecha de compra|date d achat|date d operation",
    "side": "type|side|action|buy sell|transaction type|order type|transaction|operation|activity|tipo|operazione"
            "|segno|tipo operazione|typ|art|transaktion|sens|operacion|direction",
}
COLUMN_OF = {title: column for column, titles in _TITLES.items() for title in titles.split("|")}
_BUY = frozenset("buy|b|bought|purchase|savings plan|savings plan execution|market buy|limit buy|acquisto|compra|a|kauf"
                 "|sparplan|sparplanausfuhrung|achat|suscripcion|sottoscrizione|sottoscrizioni".split("|"))
_SELL = frozenset("sell|s|sold|sale|market sell|limit sell|stop sell|vendita|v|verkauf|vente|venta|rimborso".split("|"))
# Money and status columns, read only in a file of trades. They say nothing about whether a line holds titles.
_MONEY_TITLES: dict[str, str] = {
    "net": "net amount|net total|net value|net proceeds|net dividend|netto|nettobetrag|importo netto|totale netto"
           "|dividendo netto|montant net|importe neto|total neto",
    "gross": "gross amount|gross total|gross value|gross|gross dividend|brutto|bruttobetrag|importo lordo|lordo"
             "|dividendo lordo|montant brut|importe bruto",
    "amount": "amount|total|total amount|value|total value|cash amount|importo|totale|controvalore|betrag|gesamtbetrag|wert"
              "|summe|montant|montant total|importe|importe total|valor",
    "all_fees": "total fees|total fee|total commission|totale commissioni|gesamtgebuhren|frais totaux|comisiones totales",
    "fee": "fee|fees|commission|commissions|comm|comm fee|fees comm|fees and comm|fees commission|fees commissions"
           "|fees and commissions|commission fees|commissions and fees|commissioni e spese|spese e commissioni|trading fee|trading fees|transaction fee|transaction fees"
           "|transaction cost|transaction costs|transaction and or third party fees|currency conversion fee|fx fee"
           "|broker fee|brokerage|charges|commissione|commissioni|spese|costi di transazione|gebuhr|gebuhren|provision"
           "|provisionen|transaktionskosten|fremdkosten|frais|frais de courtage|frais de transaction|courtage"
           "|comision|comisiones|gastos",
    "tax": "tax|taxes|tax amount|withholding tax|withheld tax|tassa|tasse|imposta|imposte|ritenuta|ritenuta fiscale|ritenute"
           "|steuer|steuern|quellensteuer|impot|impots|taxe|taxes|retenue a la source|retencion|impuesto|impuestos",
    "status": "status|order status|state|orderstatus|auftragsstatus|stato|stato ordine|statut|etat|statut de l ordre|estado"
              "|estado de la orden",
}
_MONEY_OF = {title: column for column, titles in _MONEY_TITLES.items() for title in titles.split("|")}
_DIVIDEND = frozenset(
    "dividend|dividends|cash dividend|ordinary dividend|qualified dividend|dividend payment|dividend received|distribution"
    "|distributions|coupon|coupon payment|dividendo|dividendi|accredito dividendi|stacco dividendo|cedola|cedole|provento"
    "|proventi|distribuzione|dividende|dividenden|ausschuttung|dividendenzahlung|kupon|dividendes|versement de dividendes"
    "|dividendos|pago de dividendos|cupon".split("|"))
_FEE = frozenset(
    "fee|fees|commission|transaction fee|custody fee|platform fee|service fee|adr fee|charge|charges|commissione|commissioni"
    "|spese|gebuhr|gebuhren|depotgebuhr|provision|frais|frais de courtage|droits de garde|comision|comisiones".split("|"))
# Word beginnings of a status that means nothing was bought or sold, or not yet.
_NOT_DONE = re.compile(
    r"\b(?:cancel|reject|expire|pending|fail|declin|open|queued|working|annul|revoc|rifiut|respint|scadut|(?:in )?attesa"
    r"|in sospeso|storn|abgelehnt|abgelaufen|abgebrochen|ausstehend|offen|gelosch|gestrichen|rejet|refus|en attente"
    r"|anulad|rechazad|caducad|vencid|pendiente)")
_TAX = re.compile(r"\b(?:tax|taxes|withholding|ritenut[ae]|impost[ae]|tass[ae]|impots?|taxes?|retenue|retencion(?:es)?|impuestos?)\b"
                  r"|steuer(?:n|abzug)?\b")
_LIKE_FEE = re.compile(r"\b(?:fees?|comm|commission|charges?|brokerage|levy|stamp duty|spese|frais|comision|gastos|bollo)"
                       r"|gebuhr|provision")
_CURRENCIES = frozenset(c for c in commands.CURRENCIES.values()) | {
    "GBX", "PLN", "CZK", "HUF", "CAD", "AUD", "NZD", "SGD", "ZAR", "ILS", "TRY", "BRL", "MXN", "INR", "KRW", "CNY"}
_ISIN = re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}\d\b")
_NUMBER = r"\d(?:[\d.,'\u00a0]*\d)?"


class Answers(BaseModel):
    """What the person said so far. Keys are the ones the questions carried."""
    decimal: Literal[",", "."] | None = None
    day_first: Literal["yes", "no"] | None = None
    quantity_column: str | None = Field(default=None, max_length=200)
    asset_column: str | None = Field(default=None, max_length=200)
    price_is_paid: Literal["yes", "no"] | None = None
    tax_is_off: Literal["yes", "no"] | None = None
    held: Literal["replace", "add", "keep"] | None = None
    shares_are: Literal["then", "today"] | None = None  # of trades from before a share split
    assets: dict[str, str] = Field(default_factory=dict)  # asset as written -> symbol, "" to leave it out


class Option(BaseModel):
    value: str
    label: str


class Question(BaseModel):
    key: str  # a field of Answers, or "assets"
    item: str = ""  # with "assets": which one
    text: str
    help: str = ""
    options: list[Option]


class ImportReply(BaseModel):
    text: str = ""
    questions: list[Question] = Field(default_factory=list)
    change_set: ChangeSet | None = None
    left_out: list[str] = Field(default_factory=list)


@dataclass
class _Row:
    """One line as written: numbers and dates are still text."""
    isin: str = ""
    symbol: str = ""
    name: str = ""
    quantity: str = ""
    price: str = ""
    cost: str = ""
    currency: str = ""
    date: str = ""
    side: str = ""
    amount: str = ""
    amount_currency: str = ""
    amount_is: str = ""  # "net" | "gross" | "amount", which leaves open whether tax is off
    amount_title: str = ""
    fees: list[tuple[str, str]] = field(default_factory=list)  # (number, currency)
    taxes: list[tuple[str, str]] = field(default_factory=list)

    @property
    def pays(self) -> str:
        """"dividend", "fee" or "tax" for a line that is no trade but money in or out."""
        side = plain(self.side)
        if side in _BUY | _SELL:
            return ""
        return "dividend" if side in _DIVIDEND else "fee" if side in _FEE else "tax" if _TAX.search(side) else ""

    @property
    def label(self) -> str:
        return self.name or self.symbol or self.isin

    @property
    def key(self) -> str:
        return self.isin or (self.symbol or self.name).upper()


@dataclass
class _Position:
    row: _Row
    quantity: float = 0.0
    price: float | None = None
    currency: str = ""
    bought: str | None = None
    problem: str = ""
    oversold: bool = False  # more sold than bought in this file, which may continue an earlier one
    trades: list[FileTrade] | None = None  # when the file has the day and price of each
    netted: bool = False  # from trades of which some lack that
    first_day: str = ""
    payments: list[FilePayment] = field(default_factory=list)
    only_paid: bool = False  # dividends and fees, no trade


class _Asks(Exception):
    def __init__(self, *questions: Question) -> None:
        self.questions = list(questions)


def plain(title: str) -> str:
    text = unicodedata.normalize("NFKD", re.sub(r"\(.*?\)|\[.*?\]", " ", title))
    words = re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c)).lower())
    if len(words) > 1 and words[-1].upper() in _CURRENCIES:
        words = words[:-1]
        if len(words) > 1 and words[-1] == "in":
            words = words[:-1]
    return " ".join(words)


def _options(**labels: str) -> list[Option]:
    return [Option(value=v, label=t) for v, t in labels.items()]


# --- Reading the text ------------------------------------------------------------------------

def _tables(text: str) -> Iterable[list[list[str]]]:
    for delimiter in "\t;,|":
        if delimiter in text:
            try:
                table = list(csv.reader(text.splitlines(keepends=True), delimiter=delimiter, skipinitialspace=True))
                stray_quote = any("\n" in cell for row in table for cell in row)
            except csv.Error:
                stray_quote = True
            if stray_quote:  # one quote that never closes would swallow the lines after it
                table = [[c.strip().strip('"') for c in line.split(delimiter)] for line in text.splitlines()]
            yield [[c.strip() for c in row] for row in table]


def _find_header(text: str, answers: Answers) -> tuple[list[str], list[list[str]], dict[str, int]] | None:
    """The titles, the lines below them and which column is which; None for a list without titles."""
    best: tuple[int, list[str], list[list[str]], dict[str, int]] | None = None
    for table in _tables(text):
        for i, titles in enumerate(table[:_HEADER_WITHIN]):
            columns: dict[str, int] = {}
            for j, title in enumerate(titles):
                column = COLUMN_OF.get(plain(title))
                if column:
                    columns.setdefault(column, j)
            for column, chosen in (("quantity", answers.quantity_column), ("name", answers.asset_column)):
                if chosen in titles:
                    columns[column] = titles.index(chosen)
            if len(columns) >= 2 and (best is None or len(columns) > best[0]):
                best = (len(columns), titles, table[i + 1:], columns)
    if best is None:
        return None
    _, titles, lines, columns = best
    asks = []
    if "quantity" not in columns and columns.keys() >= {"side", "date"} and _find_money(titles):
        # A file of dividends alone has no shares to ask about.
        types = {plain(line[columns["side"]]) for line in lines if len(line) > columns["side"]}
        if types & _DIVIDEND and not types & (_BUY | _SELL):
            columns["quantity"] = len(titles)
    choices = [Option(value=t, label=t) for t in dict.fromkeys(titles) if t]
    if "quantity" not in columns:
        asks.append(Question(key="quantity_column", text="Which column has the number of shares?", options=choices))
    if not columns.keys() & {"isin", "symbol", "name"}:
        asks.append(Question(key="asset_column", text="Which column names the asset?", options=choices))
    if asks:
        raise _Asks(*asks)
    return titles, lines, columns


def _find_money(titles: list[str]) -> dict[str, list[int]]:
    """The columns with amounts, fees and taxes, best first."""
    found: dict[str, list[int]] = {}
    for j, title in enumerate(titles):
        if kind := _MONEY_OF.get(plain(title)):
            found.setdefault(kind, []).append(j)
    if "all_fees" in found:
        found["fee"] = found.pop("all_fees")[:1]
    return found


def _money_currency(titles: list[str], line: list[str], column: int) -> str:
    """The currency of one amount: in its title, in a column "Currency (title)", beside the number or
    in an untitled column after it. "" when nothing says so."""
    in_title = next((c for c in re.findall(r"[A-Z]{3}", titles[column]) if c in _CURRENCIES), "")
    if in_title:
        return in_title
    own = re.sub(r"\W+", " ", f"currency {titles[column]}").strip().lower()
    beside = next((j for j, t in enumerate(titles) if re.sub(r"\W+", " ", t).strip().lower() == own), None)
    if beside is None and column + 1 < len(titles) and not titles[column + 1]:
        beside = column + 1
    written = line[beside] if beside is not None and beside < len(line) else line[column]
    return _currency(_Row(currency=written))


def _from_table(titles: list[str], lines: list[list[str]], columns: dict[str, int],
                answers: Answers) -> tuple[list[_Row], list[str]]:
    """The rows, and what was left out: orders that never went through, lines with no asset or no
    quantity (cash, totals, footnotes) and columns that look like a fee."""
    has_trades = "side" in columns and any(
        plain(line[columns["side"]]) in _BUY | _SELL | _DIVIDEND | _FEE for line in lines if len(line) > columns["side"])
    if not has_trades:
        columns = {k: v for k, v in columns.items() if k != "side"}  # "Type: ETF" says nothing about trades
    paid = columns.get("paid")
    if paid is None and "price" in columns and "cost" not in columns:
        # In a list of trades the price is what was paid. In a list of positions it can be today's.
        if has_trades or answers.price_is_paid == "yes":
            paid = columns["price"]
        elif answers.price_is_paid is None:
            raise _Asks(Question(
                key="price_is_paid", text=f"Is “{titles[columns['price']]}” the price you paid?",
                help="Many brokers list today's price instead.",
                options=_options(yes="Yes, what I paid", no="No, today's price")))
    in_title = ""
    for column in (paid, columns.get("cost")):
        found = re.findall(r"[A-Z]{3}", titles[column]) if column is not None else []
        in_title = in_title or next((c for c in found if c in _CURRENCIES), "")
    money = _find_money(titles) if has_trades else {}
    amount_is = next((kind for kind in ("net", "gross", "amount") if kind in money), "")
    status = money.get("status", [None])[0]
    unread_fees = [j for j, t in enumerate(titles) if has_trades and _LIKE_FEE.search(plain(t))
                   and plain(t) not in COLUMN_OF.keys() | _MONEY_OF.keys()]
    rows, empty = [], 0
    not_done: Counter = Counter()
    lost_fees: dict[str, None] = {}
    for line in lines:
        if not any(line):
            continue
        def cell(column: int | None, line: list[str] = line) -> str:
            return line[column] if column is not None and column < len(line) else ""
        if _NOT_DONE.search(plain(cell(status))):
            not_done[cell(status)] += 1
            continue
        lost_fees |= {titles[j]: None for j in unread_fees if re.search(r"[1-9]", cell(j))}
        row = _Row(symbol=cell(columns.get("symbol")), name=cell(columns.get("name")),
                   quantity=cell(columns.get("quantity")), price=cell(paid), cost=cell(columns.get("cost")),
                   currency=cell(columns.get("currency")) or in_title, date=cell(columns.get("date")),
                   side=cell(columns.get("side")))
        def amounts(kind: str, line: list[str] = line) -> list[tuple[str, str]]:
            return [(line[j], _money_currency(titles, line, j)) for j in money.get(kind, ())
                    if j != columns["quantity"] and j < len(line) and re.search(r"[1-9]", line[j])]
        row.fees, row.taxes = amounts("fee"), amounts("tax")
        if found := amounts(amount_is):
            (row.amount, row.amount_currency), row.amount_is = found[0], amount_is
            row.amount_title = titles[money[amount_is][0]]
        isin = _ISIN.search(cell(columns.get("isin")).upper()) or _ISIN.search(" ".join(line).upper())
        row.isin = isin.group() if isin else ""
        if row.pays or row.key and re.search(r"\d", row.quantity):
            rows.append(row)
        else:
            empty += 1
    notes = [f"{_lines(n)} with the status “{text}”" for text, n in not_done.items()]
    if empty:
        notes.append(f"{_lines(empty)} without an asset or a number of shares")
    return rows, [*notes, *(f"The column “{t}”, which looks like a fee but which I can't read" for t in lost_fees)]


def _from_lines(text: str) -> tuple[list[_Row], list[str]]:
    """A list without column titles: "10 VWCE at 110" or "VWCE; 10; 110", one asset a line."""
    rows, unread = [], []
    money = rf"(?P<{{0}}>{commands.CURRENCY})?"
    sentence = re.compile(
        rf"(?:i (?:own|have|hold|bought) |buy )?(?P<q>{_NUMBER}) (?:shares?|units?|x)?\s*(?:of )?(?P<name>\D.*?)"
        rf"(?:\s*(?:\bat\b|@)\s*{money.format('a')}\s*(?P<p>{_NUMBER})\s*{money.format('b')})?"
        r"(?:,?\s*(?:(?:bought|on|in|since)\s+)*(?P<d>\d{4}-\d\d?-\d\d?|\d\d?[./-]\d\d?[./-]\d{4}))?", re.IGNORECASE)
    trailing = re.compile(rf"(?P<name>.*?[^\W\d].*?):?\s+(?P<q>{_NUMBER})(?:\s+(?:at |@ ?)?{money.format('a')}\s*"
                          rf"(?P<p>{_NUMBER})\s*{money.format('b')})?", re.IGNORECASE)
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        raise InvalidChange(f"This list has more than {MAX_LINES:,} lines and no column titles I know. Check the file.")
    for line in lines:
        line = line if len(line) <= 4 * MAX_LINE else line[: 4 * MAX_LINE]
        line = re.sub(r"\s+", " ", re.sub(r"\t", ";", line)).strip(" -*•;")
        if not line:
            continue
        if len(line) > MAX_LINE:  # not a holding, and slow to search
            unread.append(f"{line[:80]}…")
            continue
        tight = line.count(",") > 1 and not re.search(r"[;|]|,\s", line)  # VWCE,10,110
        cells = [c.strip() for c in re.split(r"," if tight else r";|\||,\s|,(?=\D)|(?<=\D),", line) if c.strip()]
        words = [c for c in cells if not re.fullmatch(rf"{commands.CURRENCY}?\s*{_NUMBER}\s*{commands.CURRENCY}?", c, re.IGNORECASE)]
        numbers = [c for c in cells if c not in words]
        money_words = [w.upper() for w in words if w.upper() in _CURRENCIES]
        words = [w for w in words if w.upper() not in _CURRENCIES]
        m = sentence.fullmatch(line) or trailing.fullmatch(line)
        if len(words) == 1 and 1 <= len(numbers) <= 2:
            row = _Row(name=words[0], quantity=numbers[0], price=numbers[1] if len(numbers) > 1 else "",
                       currency=money_words[0] if money_words else "")
        elif m:
            g = m.groupdict()
            sign = g["a"] or g["b"] or ""
            row = _Row(name=g["name"].strip(" ,"), quantity=g["q"], price=g["p"] or "",
                       currency=commands.CURRENCIES.get(sign.lower(), ""), date=g.get("d") or "")
        else:
            unread.append(line[:80])
            continue
        if _ISIN.fullmatch(row.name.upper()):
            row.isin = row.name.upper()
        rows.append(row)
    return rows, unread


# --- Numbers and dates -----------------------------------------------------------------------

class _Numbers:
    """Reads a file's numbers with one decimal sign, worked out from the numbers that show it."""

    def __init__(self, tokens: Iterable[str], answer: str | None) -> None:
        self._decimal = answer
        if answer:
            return
        votes, unclear = set(), ""
        for token in tokens:
            raw = self._bare(token)
            marks = re.findall(r"[.,]", raw)
            if not marks:
                continue
            if len(set(marks)) == 2:
                votes.add(marks[-1])
            elif len(marks) > 1:
                votes.add("," if marks[0] == "." else ".")
            elif re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", raw):
                unclear = unclear or raw
            else:
                votes.add(marks[0])
        if len(votes) == 1:
            self._decimal = votes.pop()
        elif votes or unclear:
            example = unclear or "1.250"
            mark = "." if "." in example else ","
            whole, part = re.sub(r"\D", "", example), example.replace(",", ".").rstrip("0").rstrip(".")
            other = "," if mark == "." else "."
            raise _Asks(Question(key="decimal", text=f"How much is {example} in this list?",
                                 options=[Option(value=other, label=whole), Option(value=mark, label=part)]))

    @staticmethod
    def _bare(token: str) -> str:
        return re.sub(r"[^\d.,]", "", token).strip(".,")

    def read(self, token: str) -> float | None:
        raw = self._bare(token)
        if not raw:
            return None
        decimal = self._decimal or "."
        raw = raw.replace("," if decimal == "." else ".", "").replace(decimal, ".")
        try:
            value = float(raw)
        except ValueError:
            return None
        negative = re.match(r"\s*[^\d\s]*\s*[-\u2212(]", token) or re.search(r"\d\s*[-\u2212]\s*$", token)
        return -value if negative else value


_DAY_MONTH = re.compile(r"(\d{1,2})([./-])(\d{1,2})[./-](\d{4}|\d{2})(?!\d)")


class _Dates:
    def __init__(self, tokens: Iterable[str], answer: str | None) -> None:
        self._day_first = answer != "no"
        if answer:
            return
        unclear, found = "", set()
        for token in tokens:
            m = _DAY_MONTH.match(token)
            if m is None or m[2] == ".":
                continue
            a, b = int(m[1]), int(m[3])
            if a > 12 or b > 12:
                found.add(a > 12)
            elif a != b:
                unclear = unclear or m.group()
        if len(found) == 1:
            self._day_first = found.pop()
        elif unclear:
            a, b = (int(x) for x in re.split(r"[/-]", unclear)[:2])
            raise _Asks(Question(key="day_first", text=f"Which day is {unclear}?", options=_options(
                yes=f"{a} {date(2000, b, 1):%B}", no=f"{b} {date(2000, a, 1):%B}")))

    def read(self, token: str) -> str | None:
        token = token.strip()
        iso = re.match(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})(?!\d)", token)
        if iso:
            y, m, d = (int(x) for x in iso.groups())
        elif parts := _DAY_MONTH.match(token):
            a, b, y = int(parts[1]), int(parts[3]), int(parts[4])
            y += 2000 if y < 100 else 0
            d, m = (a, b) if self._day_first or parts[2] == "." else (b, a)
        elif named := re.match(r"(\d{1,2})[ -]([A-Za-z]{3})[a-z]*\.?[ -](\d{4})", token):
            d, m, y = int(named[1]), commands.MONTHS.get(named[2].lower(), 0), int(named[3])
        else:
            return None
        try:
            found = date(y, m, d)
        except ValueError:
            return None
        return found.isoformat() if found <= date.today() else None


# --- From lines to positions -----------------------------------------------------------------

def _positions(rows: list[_Row], answers: Answers) -> tuple[list[_Position], Counter, list[str]]:
    """One position per asset. Buys average the price, sells lower the number of shares; the trades
    themselves are kept too when each has its day and price. Dividends and fees go with their asset;
    lines of any other type are counted, not used."""
    questions: list[Question] = []
    try:
        numbers = _Numbers((t for r in rows for t in (
            r.quantity, r.price, r.cost, r.amount if r.pays else "", *(f for f, _ in r.fees),
            *(x for x, _ in r.taxes if r.pays)) if t), answers.decimal)
    except _Asks as ask:
        questions += ask.questions
    try:
        dates = _Dates((r.date for r in rows if r.date), answers.day_first)
    except _Asks as ask:
        questions += ask.questions
    if questions:
        raise _Asks(*questions)

    other: Counter = Counter()
    paid, notes = _payments(rows, numbers, dates, answers, other)
    lines = []
    for row in rows:
        if row.pays:
            continue
        quantity = numbers.read(row.quantity)
        if not quantity:
            other["with no shares"] += 1
            continue
        side = plain(row.side)
        if side in _SELL:
            quantity = -abs(quantity)
        elif side in _BUY:
            quantity = abs(quantity)
        elif side:
            other[f"of type “{row.side}”"] += 1
            continue
        lines.append((dates.read(row.date), quantity, row))
    days = [d for d, _, _ in lines]
    if all(days):
        # Files often start with the newest line; within a day, keep the order things happened in.
        if days and days[0] > days[-1]:
            lines.reverse()
        lines.sort(key=lambda x: x[0])

    found: dict[str, _Position] = {}
    kept_fees: list[tuple[str, FilePayment]] = []
    incomplete: set[str] = set()
    for day, quantity, row in lines:
        p = found.setdefault(row.key, _Position(row=row, first_day=day or ""))
        price, cost = numbers.read(row.price), numbers.read(row.cost)
        if price is None and cost is not None:
            price = cost / quantity
        price = round(abs(price), 6) if price else None
        if day and price and row.side:
            # A price worked out from the total cost usually holds the fee already.
            fee, elsewhere = _fees(row.fees, numbers, _currency(row)) if row.price else (0.0, {})
            p.trades = [*(p.trades or []), FileTrade(day, quantity, price, fee)]
            kept_fees += [(row.key, FilePayment("fee", day, amount, currency)) for currency, amount in elsewhere.items()]
        else:
            incomplete.add(row.key)
        currency = _currency(row)
        if p.currency and currency and currency != p.currency:
            p.problem = "it is listed in two currencies"
        p.currency = p.currency or currency
        if quantity < 0:
            p.quantity = round(p.quantity + quantity, 8)
            if p.quantity < 0:
                p.oversold = True
            continue
        if p.quantity <= 0:
            p.price, p.bought = price, day
        elif price is None or p.price is None:
            p.price = None
        else:
            p.price = round((p.quantity * p.price + quantity * price) / (p.quantity + quantity), 6)
        p.quantity = round(p.quantity + quantity, 8)
    for key in incomplete:
        found[key].trades = None
        found[key].netted = bool(found[key].row.side)
    for row, payment in paid:
        found.setdefault(row.key, _Position(row=row, only_paid=True)).payments.append(payment)
    for key, payment in kept_fees:
        if found[key].trades:
            found[key].payments.append(payment)
    return list(found.values()), other, notes


def _fees(fees: list[tuple[str, str]], numbers: _Numbers, currency: str) -> tuple[float, dict[str, float]]:
    """A trade's fees in the currency of its price, and what was charged in other currencies: the
    record has one currency per trade, so that part stands on its own."""
    here, elsewhere = 0.0, Counter()
    for written, theirs in fees:
        amount = abs(numbers.read(written) or 0.0)
        theirs = theirs or _major(currency)
        same = _convert(amount, theirs, currency)
        if same is None:
            elsewhere[theirs] += amount
        else:
            here += same
    return round(here, 4), {c: round(a, 4) for c, a in elsewhere.items() if a}


def _major(currency: str) -> str:
    """Prices may be in pence, but a broker writes amounts in pounds."""
    return MINOR_UNIT_CURRENCIES.get(currency, currency)


def _convert(amount: float, currency: str, into: str) -> float | None:
    """Between a currency and its hundredths only; None for two different currencies."""
    value, major = normalize_money(amount, currency)
    unit, wanted = normalize_money(1.0, into)
    return value / unit if major == wanted else None


def _payments(rows: list[_Row], numbers: _Numbers, dates: _Dates, answers: Answers,
              other: Counter) -> tuple[list[tuple[_Row, FilePayment]], list[str]]:
    """The dividends as received and the fees that have a line of their own, and notes on what the
    broker took back and on taxes. Lines that can't be used are counted in `other`."""
    # Where money paid out has a minus, a fee without one was given back.
    signed = any((numbers.read(r.amount) or 0) < 0 for r in rows if r.pays in ("fee", "tax") or plain(r.side) in _BUY)
    found: list[tuple[_Row, FilePayment]] = []
    back: list[tuple[_Row, FilePayment]] = []
    taxes: list[tuple[_Row, FilePayment]] = []
    for row in rows:
        if not row.pays:
            continue
        if not row.key:
            what = "tax" if row.pays == "tax" else "fee or dividend"
            other[f"with a {what} of no particular asset"] += 1
            continue
        if not (day := dates.read(row.date)):
            other["with a dividend, fee or tax but no date I can read"] += 1
            continue
        amount = numbers.read(row.amount) or 0.0
        currency = row.amount_currency or _major(_currency(row))
        returned = amount < 0 if row.pays == "dividend" else amount > 0 and signed
        amount = abs(amount)
        if row.pays != "dividend":
            if not amount:
                charged, elsewhere = _fees(row.fees if row.pays == "fee" else row.taxes, numbers, currency)
                if len(elsewhere) == 1 and not charged:
                    (currency, charged), = elsewhere.items()
                amount = charged
        else:
            amount = _received(row, amount, currency, numbers, answers, day)
            if amount is None:
                other["with a dividend whose tax is in another currency"] += 1
                continue
        amount = round(amount, 4)
        if amount <= 0:
            other[f"of type “{row.side}” without an amount"] += 1
            continue
        (back if returned else taxes if row.pays == "tax" else found).append((row, FilePayment(row.pays, day, amount, currency)))
    for row, payment in back:
        # It cancels an earlier line of this file, if there is one.
        same = next((x for x in found if x[0].key == row.key and replace(x[1], day="") == replace(payment, day="")), None)
        if same:
            found.remove(same)
    unmatched = []
    for row, tax in taxes:
        # Some brokers write the tax on a dividend in a line of its own, which means that the
        # dividend's line is before tax.
        at = next((i for i, (r, p) in enumerate(found) if p.kind == "dividend" and r.key == row.key
                   and (p.day, p.currency) == (tax.day, tax.currency) and p.amount > tax.amount
                   and not r.taxes and r.amount_is != "net"), None)
        if at is None:
            unmatched.append(f"{row.label}, a tax of {number_text(tax.amount)} {tax.currency}".rstrip()
                             + f" on {day_text(tax.day)}, which I could not take off a dividend of that day")
        else:
            r, p = found[at]
            found[at] = r, replace(p, amount=round(p.amount - tax.amount, 4))
    return found, [*unmatched, *(
        f"{row.label}, a {p.kind} of {number_text(p.amount)} {p.currency}".rstrip()
        + f" given back on {day_text(p.day)}. If you had recorded it before, delete it there" for row, p in back)]


def _received(row: _Row, amount: float, currency: str, numbers: _Numbers, answers: Answers, day: str) -> float | None:
    """What a dividend brought in, after tax and fees. None when the tax can't be taken off."""
    shares, each = numbers.read(row.quantity), numbers.read(row.price)
    priced_in = _currency(row)
    by_share = _convert(abs(shares * each), priced_in, currency) if shares and each else None
    if by_share and amount and priced_in != currency and abs(amount / (by_share * 100) - 1) < 0.005:
        amount /= 100  # the amount is in pence, like the price
    is_net = row.amount_is == "net" and bool(amount)
    if not amount:
        amount = by_share or 0.0
        if not amount:
            return 0.0
    elif is_net:
        return amount
    tax: float | None = 0.0
    for written, theirs in row.taxes:
        same = _convert(abs(numbers.read(written) or 0.0), theirs or currency, currency)
        tax = None if tax is None or same is None else tax + same
    if row.taxes and row.amount and row.amount_is == "amount":
        # "Amount" can be before or after tax. Shares and the dividend per share settle it.
        slack = max(0.011, 0.002 * amount)
        before = by_share is not None and abs(by_share - amount) <= slack
        after = by_share is not None and tax is not None and abs(by_share - tax - amount) <= slack
        if before == after:
            if answers.tax_is_off is None:
                raise _Asks(Question(
                    key="tax_is_off", text=f"Is the tax already taken off the dividends under “{row.amount_title}”?",
                    help=f"For example {row.label}, {day_text(day)}: {row.amount}, with a tax of {row.taxes[0][0]}.",
                    options=_options(yes="Yes, it is what I received", no="No, it is before tax")))
            after = answers.tax_is_off == "yes"
        if after:
            tax = 0.0
    if tax is None:
        return None
    fees = _fees(row.fees, numbers, currency)[0]
    return amount - tax - fees


def _currency(row: _Row) -> str:
    text = row.currency.strip()
    if text in ("GBp", "GBX", "ZAc", "ILA"):
        return text
    if text.upper() in _CURRENCIES:
        return text.upper()
    sign = re.search(commands.CURRENCY, f"{row.currency} {row.price} {row.cost}", re.IGNORECASE)
    return commands.CURRENCIES[sign.group().lower()] if sign else ""


# --- The import ------------------------------------------------------------------------------

class HoldingsImport:
    def __init__(self, repo: AppRepository) -> None:
        self._repo = repo
        # A list is a lot of changes at once, so it is always shown first, in either mode.
        self._service = AssistantService(repo, always_ask=True)

    def run(self, text: str, answers: Answers) -> ImportReply:
        try:
            return self._run(text, answers)
        except _Asks as ask:
            return ImportReply(questions=ask.questions)

    def _run(self, text: str, answers: Answers) -> ImportReply:
        text = text.lstrip("\ufeff")
        if text.startswith("PK\x03\x04") or "\x00" in text[:1000]:
            raise InvalidChange("This is not a text file. In Excel or your broker's site, save it as CSV first.")
        header = _find_header(text, answers)
        left_out: list[str] = []
        if header:
            rows, left_out = _from_table(*header, answers)
        else:
            rows, unread = _from_lines(text)
            left_out += [f"“{line}”, which I could not read" for line in unread]
        if not rows:
            if left_out and header:
                raise InvalidChange(f"There is nothing to import in this list. Left out: {'; '.join(left_out)}.")
            raise InvalidChange("I found no holdings in this. Each line needs an asset and a number of shares, "
                                "for example “10 VWCE at 110”.")
        positions, other, notes = _positions(rows, answers)
        left_out += [*(f"{_lines(n)} {what}" for what, n in other.items()), *notes]
        if len(positions) > MAX_ASSETS:
            raise InvalidChange(f"This list has {len(positions)} assets. Please split it into parts of {MAX_ASSETS}.")

        open_: list[_Position] = []
        paid: list[_Position] = []  # their buys are not in this file, or not used
        for p in positions:
            if p.only_paid:
                paid.append(p)
            elif p.problem:
                left_out.append(f"{p.row.label}, because {p.problem}")
            elif p.quantity > 0 and not p.oversold or self._continues(p):
                open_.append(p)
            elif p.oversold:
                left_out.append(f"{p.row.label}, because more shares are sold than bought in this list. "
                                "A share split in between can be the reason")
            else:
                left_out.append(f"{p.row.label}, which you have sold completely")
        followed = self._service.followed()
        matched, questions = self._match(
            open_, [*load_catalog(), *_from_wide_list(open_), *followed], followed, answers, left_out, "which is not in InvestApp's lists")
        # Dividends and fees need an asset with a buy, recorded before or in this file.
        used = {id(p) for p in open_}
        recorded = {t.symbol.upper() for t in TransactionService().list() if t.kind == "buy"}
        bought = [*(a for a in followed if a.symbol.upper() in recorded), *(a for _, a in matched)]
        bought = list({a.symbol: a for a in bought}.values())
        payers, more = self._match(paid, bought, bought, answers, left_out,
                                   "a dividend or fee of something you have no recorded buy of")
        questions += more
        named = [p for p in positions if p.payments and not p.only_paid and id(p) not in used]
        payers += self._match(named, bought, bought, Answers(), [], "")[0]  # already in left_out
        changes, clash, split = self._changes(matched, answers, left_out)
        if split:
            questions.append(split)
        self._add_payments([*matched, *payers], changes, clash, left_out)
        if clash and answers.held is None:
            questions.append(Question(
                key="held", text=f"You already have {_names(clash)} here. What should happen to the number of shares?",
                options=_options(replace="Use the list's number", add="Add the list's to mine", keep="Keep mine")))
        if questions:
            return ImportReply(questions=questions)
        reply = self._service.offer(
            "Import holdings", changes, "import",
            unchanged="There is nothing new in this list." if open_ or payers else "Nothing in this list is still owned.")
        said = reply.text
        if changes:
            kinds = Counter("trade" if t.kind in ("buy", "sell") else t.kind for c in changes for t in c.trade.add)
            count = len(changes)
            parts = [f"{n} {kind}{'s' if n != 1 else ''}" for kind in ("trade", "dividend", "fee")
                     if (n := kinds[kind]) and (kind != "trade" or n > count)]
            what = "asset" if any(not c.after["holding"] for c in changes) else "holding"
            said = f"I read {count} {what}{'s' if count != 1 else ''}{' with ' if parts else ''}" \
                   f"{' and '.join(x for x in (', '.join(parts[:-1]), *parts[-1:]) if x)}. " \
                   "Please check the names and numbers."
            if any(r.side for r in rows):
                said += " Share splits since then are asked about on the Portfolio page."
            if any(r.taxes and not r.pays for r in rows):
                said += " Taxes on sales are not recorded."
            if any(c.after["holding"] and c.after["entry_price"] is None for c in changes):
                said += " Without a purchase price, a holding's return can't be shown."
        return ImportReply(text=said, change_set=reply.change_set, left_out=left_out)

    def _continues(self, p: _Position) -> bool:
        """Whether these sales can belong to something that is owned here already."""
        if not p.trades:
            return False
        mine = [a for a in self._service.followed() if (row := self._repo.get_asset_row(a.symbol)) and row["holding"]]
        by_isin: dict[str, dict[str, AssetCandidate]] = {}
        for a in mine:
            if a.isin:
                by_isin.setdefault(a.isin.upper(), {})[a.symbol] = a
        return _candidates(p, mine, by_isin, {a.symbol for a in mine})[0] is not None

    def _match(self, positions: list[_Position], pool: list[AssetCandidate], followed: list[AssetCandidate],
               answers: Answers, left_out: list[str],
               unknown: str) -> tuple[list[tuple[_Position, AssetCandidate]], list[Question]]:
        """Which asset of the pool each one is, what to ask, and in left_out what is `unknown`."""
        by_isin: dict[str, dict[str, AssetCandidate]] = {}
        for a in pool:
            if a.isin:
                by_isin.setdefault(a.isin.upper(), {})[a.symbol] = a
        symbols = by_symbol(pool)
        mine = {a.symbol for a in followed}
        stored = self._repo.get_profile()
        home = listings.home_exchange(stored[0].country) if stored else None
        matched, questions = [], []
        for p in positions:
            key = p.row.key
            if key in answers.assets:
                symbol = answers.assets[key]
                if not symbol:
                    left_out.append(f"{p.row.label}, as you asked")
                elif symbol.upper() in symbols:
                    listings.adopt(self._repo, symbol)
                    matched.append((p, symbols[symbol.upper()]))
                else:
                    raise InvalidChange(f"I don't know the asset {symbol}.")
                continue
            sure, options = _candidates(p, pool, by_isin, mine, home)
            if sure:
                listings.adopt(self._repo, sure.symbol)
                matched.append((p, sure))
            elif options:
                questions.append(Question(
                    key="assets", item=key, text=f"Which asset is {p.row.label}?",
                    help=" ".join(x for x in (f"ISIN {p.row.isin}." if p.row.isin and p.row.isin != p.row.label else "",
                                              "This is only a guess by name." if p.row.isin else "") if x),
                    options=[*(Option(value=a.symbol, label=f"{a.symbol}, {a.name}"
                                      + (f" ({a.price_currency})" if a.price_currency else "")) for a in options),
                             Option(value="", label="Leave it out")]))
            else:
                isin = f" ({p.row.isin})" if p.row.isin and p.row.isin != p.row.label else ""
                left_out.append(f"{p.row.label}{isin}, {unknown}")
        return matched, questions

    def _changes(self, matched: list[tuple[_Position, AssetCandidate]], answers: Answers,
                 left_out: list[str]) -> tuple[list, list[str], Question | None]:
        """The changes, the holdings that are here already with other numbers, and what to ask about a
        share split. Holdings that the list does not mention stay as they are."""
        changes, clash, split = [], [], None
        seen: set[str] = set()
        for p, asset in matched:
            asset = self._service.as_followed(asset)
            if asset.symbol in seen:
                left_out.append(f"{p.row.label}, because {asset.symbol} is in the list twice")
                continue
            seen.add(asset.symbol)
            before = self._repo.get_asset_row(asset.symbol)
            p.price = bonds.unit_price(asset.symbol, p.price, asset.asset_type)
            if p.trades:
                p.trades = [replace(t, price=bonds.unit_price(asset.symbol, t.price, asset.asset_type)) for t in p.trades]
            listed = (p.quantity, p.price, p.currency or None, p.bought or None)
            held = before and before["holding"]
            new = holding_changes.new_trades(asset.symbol, p.trades or [], answers.shares_are)
            others = new.others
            for tx_id in [i for i in new.fees if p.currency not in ("", (before or {}).get("price_currency"))]:
                del new.fees[tx_id]  # recorded in another currency since
            if p.trades and not new.fresh:
                if not new.fees:
                    continue
                others = []
            if p.trades and held and others and answers.held != "add":
                if holding_changes.is_recorded(before, *listed):
                    if len(others) > 1:
                        continue  # typed trade by trade already, perhaps with fees and notes
                else:
                    clash.append(asset.symbol)
                    if answers.held != "replace":
                        continue
            elif p.trades:
                others = []  # nothing to replace: the file starts the record or continues it
            elif held:
                if holding_changes.is_recorded(before, *listed):
                    continue
                clash.append(asset.symbol)
                if answers.held in (None, "keep"):
                    continue
                if answers.held == "add" and p.price is None and before["entry_price"] is not None:
                    left_out.append(f"{asset.symbol}, because the list has no purchase price to add to yours")
                    continue
            since = [s for s in share_splits.known(self._repo, asset.symbol) if (p.first_day or "") < s.day]
            if p.netted and since:
                left_out.append(f"{asset.symbol}, because it had a share split and some of its trades in this file "
                                "lack a day or a price")
                continue
            if new.unanswered or p.bought and not p.trades and answers.held == "add" \
                    and any(s.counted is None for s in since):
                left_out.append(f"{asset.symbol}, because it had a share split. Answer the question about it on the "
                                "Portfolio page first")
                continue
            if new.ask:
                split = split or _split_question(asset.symbol, new.ask)
                continue
            try:
                changes.append(
                    holding_changes.record(asset, before, new.fresh, p.currency or None, others, new.fees) if p.trades else
                    holding_changes.correct(asset, before, *listed)
                    if held and answers.held == "replace" else
                    holding_changes.add_position(asset, before, *listed))
            except InvalidChange as exc:
                left_out.append(f"{asset.symbol}. {exc}")
                continue
            if new.alike and not (held and answers.held == "replace"):
                days = ", ".join(day_text(d) for d in sorted(set(new.alike))[:3])
                changes[-1].lines.append(Line(
                    label="Please check", after=f"The same number of shares is already recorded on {days}, at another price"))
        return changes, clash, split

    def _add_payments(self, matched: list[tuple[_Position, AssetCandidate]], changes: list[Change],
                      clash: list[str], left_out: list[str]) -> None:
        """Add the dividends and fees to the changes of their assets."""
        by_asset: dict[str, tuple[AssetCandidate, list[FilePayment]]] = {}
        for p, asset in matched:
            asset = self._service.as_followed(asset)
            if p.payments:
                by_asset.setdefault(asset.symbol, (asset, []))[1].extend(p.payments)
        change_of = {c.target: c for c in changes}
        for symbol, (asset, payments) in by_asset.items():
            before, change = self._repo.get_asset_row(symbol), change_of.get(symbol)
            since = holding_changes.first_buy(symbol, change)
            if since is None:
                if symbol not in clash:
                    left_out.append(f"{_kinds(payments)} of {symbol}, because no buy of it is recorded")
                continue
            early = [p for p in payments if p.day < since]
            if early:
                left_out.append(f"{_kinds(early)} of {symbol} from before {day_text(since)}, its first recorded buy")
            fresh, held_back = holding_changes.new_payments(symbol, [p for p in payments if p.day >= since])
            if held_back:
                days = ", ".join(day_text(d) for d in sorted({p.day for p in held_back})[:3])
                left_out.append(f"{_kinds(held_back)} of {symbol} ({days}), because another amount is recorded around "
                                "the same day. If both are right, add it on the Portfolio page")
            if fresh:
                done = holding_changes.add_payments(asset, before, change, fresh)
                if change is None:
                    changes.append(done)


def _split_question(symbol: str, ask: holding_changes.SplitQuestion) -> Question:
    t = ask.trade
    return Question(
        key="shares_are",
        text=f"The file has {'a buy' if t.shares > 0 else 'a sale'} of {number_text(abs(t.shares))} {symbol} on "
             f"{day_text(t.day)}, before a share split. How many shares is that today?",
        help="Some brokers show old trades in today's shares, others in the shares of that time. "
             "Your answer counts for the whole file.",
        options=_options(today=f"{number_text(abs(t.shares))}, the split is already in it",
                         then=f"{number_text(round(ask.shares_today, 8))}, the split came later"))


def _kinds(payments: list[FilePayment]) -> str:
    count = Counter(p.kind for p in payments)
    return " and ".join(f"{n} {kind}{'s' if n != 1 else ''}" for kind, n in count.items())


def _from_wide_list(positions: list[_Position]) -> list[AssetCandidate]:
    """What the app's own lists may lack: every listing of the file's ISINs, else its tickers and names."""
    found: list[dict] = []
    for p in positions:
        hits = listings.by_isin(p.row.isin) if p.row.isin else []
        if not hits and not p.row.isin:
            hits = listings.search(p.row.symbol or p.row.name, limit=20)
        found += hits
    return [listings.candidate(h) for h in found]


def _candidates(p: _Position, pool: list[AssetCandidate], by_isin: dict[str, dict[str, AssetCandidate]],
                mine: set[str], home: str | None = None) -> tuple[AssetCandidate | None, list[AssetCandidate]]:
    """(the asset, []) when there is no doubt, otherwise (None, options to ask about). `home` is the
    exchange the person usually buys on."""
    row = p.row
    ticker = row.symbol.upper()
    listed = list(by_isin.get(row.isin, {}).values()) if row.isin else []
    if listed:
        # One product, several exchanges: an own holding, the file's ticker, its currency or the
        # person's own exchange decides, in that order. Each step chooses among what the last one left.
        left = listed
        for fits in (lambda a: a.symbol in mine, lambda a: a.symbol.upper().split(".")[0] == ticker.split(".")[0],
                     lambda a: a.price_currency == p.currency, lambda a: listings.suffix(a.symbol) == home,
                     lambda a: a.data_source == "catalog"):
            left = [a for a in left if fits(a)] or left
            if len(left) == 1:
                return left[0], []
        return (listed[0], []) if len(listed) == 1 else (None, sorted(listed, key=lambda a: a.symbol))

    found = find_assets(row.symbol, pool) if ticker else []
    found = [a for a in found if not (row.isin and a.isin and a.isin.upper() != row.isin)]
    if len(found) == 1 and not row.isin and (not row.name or _alike(row.name, found[0].name)):
        return found[0], []
    if found:
        return None, found
    by_name = find_assets(row.name, pool) if row.name and row.name.upper() != row.isin else []
    if len(by_name) == 1 and not row.isin:
        # One match only, and it starts with the same word (or is the ticker): take it, and show it.
        a, written = by_name[0], row.name.upper()
        if a.symbol.upper().split(".")[0] == written.split(".")[0] or _alike(row.name, a.name):
            return a, []
    if by_name:
        return None, by_name
    return None, similar_assets(row.name, pool) if row.name and row.name.upper() != row.isin else []


def _alike(a: str, b: str) -> bool:
    """The first word that says something is the same: enough to back up a ticker."""
    def first(text: str) -> str:
        return next((w for w in re.findall(r"\w+", text.lower()) if w != "the"), "")
    return bool(first(a)) and first(a) == first(b)


def _lines(n: int) -> str:
    return f"{n} line{'s' if n != 1 else ''}"


def _names(symbols: list[str]) -> str:
    return ", ".join(symbols[:3]) + (f" and {len(symbols) - 3} more" if len(symbols) > 3 else "")
