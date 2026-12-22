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
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from investapp.catalog import by_symbol, load_catalog
from investapp.models import AssetCandidate
from investapp.services.assistant import commands, holding_changes
from investapp.services.assistant.assets import find_assets, similar_assets
from investapp.services.assistant.changes import (
    ChangeSet,
    InvalidChange,
    Line,
    day_text,
)
from investapp.services.assistant.service import (
    AssistantService,
)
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
    held: Literal["replace", "add", "keep"] | None = None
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
    trades: list[tuple[str, float, float]] | None = None  # (day, shares, price) when the file has them all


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
    choices = [Option(value=t, label=t) for t in dict.fromkeys(titles) if t]
    if "quantity" not in columns:
        asks.append(Question(key="quantity_column", text="Which column has the number of shares?", options=choices))
    if not columns.keys() & {"isin", "symbol", "name"}:
        asks.append(Question(key="asset_column", text="Which column names the asset?", options=choices))
    if asks:
        raise _Asks(*asks)
    return titles, lines, columns


def _from_table(titles: list[str], lines: list[list[str]], columns: dict[str, int],
                answers: Answers) -> tuple[list[_Row], int]:
    """The rows, and how many lines had no asset or no quantity (cash, totals, footnotes)."""
    has_trades = "side" in columns and any(
        plain(line[columns["side"]]) in _BUY | _SELL for line in lines if len(line) > columns["side"])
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
    rows, empty = [], 0
    for line in lines:
        if not any(line):
            continue
        def cell(column: int | None, line: list[str] = line) -> str:
            return line[column] if column is not None and column < len(line) else ""
        row = _Row(symbol=cell(columns.get("symbol")), name=cell(columns.get("name")),
                   quantity=cell(columns.get("quantity")), price=cell(paid), cost=cell(columns.get("cost")),
                   currency=cell(columns.get("currency")) or in_title, date=cell(columns.get("date")),
                   side=cell(columns.get("side")))
        isin = _ISIN.search(cell(columns.get("isin")).upper()) or _ISIN.search(" ".join(line).upper())
        row.isin = isin.group() if isin else ""
        if row.key and re.search(r"\d", row.quantity):
            rows.append(row)
        else:
            empty += 1
    return rows, empty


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

def _positions(rows: list[_Row], answers: Answers) -> tuple[list[_Position], Counter]:
    """One position per asset. Buys average the price, sells lower the number of shares; the trades
    themselves are kept too when each has its day and price. Lines of any other type (dividends,
    fees) are counted, not used."""
    questions: list[Question] = []
    try:
        numbers = _Numbers((t for r in rows for t in (r.quantity, r.price, r.cost) if t), answers.decimal)
    except _Asks as ask:
        questions += ask.questions
    try:
        dates = _Dates((r.date for r in rows if r.date), answers.day_first)
    except _Asks as ask:
        questions += ask.questions
    if questions:
        raise _Asks(*questions)

    other: Counter = Counter()
    lines = []
    for row in rows:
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
    incomplete: set[str] = set()
    for day, quantity, row in lines:
        p = found.setdefault(row.key, _Position(row=row))
        price, cost = numbers.read(row.price), numbers.read(row.cost)
        if price is None and cost is not None:
            price = cost / quantity
        price = round(abs(price), 6) if price else None
        if day and price and row.side:
            p.trades = [*(p.trades or []), (day, quantity, price)]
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
    return list(found.values()), other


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
            rows, empty = _from_table(*header, answers)
            if empty:
                left_out.append(f"{_lines(empty)} without an asset or a number of shares")
        else:
            rows, unread = _from_lines(text)
            left_out += [f"“{line}”, which I could not read" for line in unread]
        if not rows:
            raise InvalidChange("I found no holdings in this. Each line needs an asset and a number of shares, "
                                "for example “10 VWCE at 110”.")
        positions, other = _positions(rows, answers)
        left_out += [f"{_lines(n)} {what}" for what, n in other.items()]
        if len(positions) > MAX_ASSETS:
            raise InvalidChange(f"This list has {len(positions)} assets. Please split it into parts of {MAX_ASSETS}.")

        open_ = []
        for p in positions:
            if p.problem:
                left_out.append(f"{p.row.label}, because {p.problem}")
            elif p.quantity > 0 and not p.oversold or self._continues(p):
                open_.append(p)
            elif p.oversold:
                left_out.append(f"{p.row.label}, because more shares are sold than bought in this list")
            else:
                left_out.append(f"{p.row.label}, which you have sold completely")
        matched, questions = self._match(open_, answers, left_out)
        changes, clash = self._changes(matched, answers, left_out)
        if clash and answers.held is None:
            questions.append(Question(
                key="held", text=f"You already have {_names(clash)} here. What should happen to the number of shares?",
                options=_options(replace="Use the list's number", add="Add the list's to mine", keep="Keep mine")))
        if questions:
            return ImportReply(questions=questions)
        reply = self._service.offer(
            "Import holdings", changes, "import",
            unchanged="There is nothing new in this list." if open_ else "Nothing in this list is still owned.")
        said = reply.text
        if changes:
            count = len(changes)
            trades = sum(len(c.trade.add) for c in changes)
            said = f"I read {count} holding{'s' if count != 1 else ''}{f' with {trades} trades' if trades > count else ''}. " \
                   "Please check the names and numbers."
            if any(r.side for r in rows):
                said += " Share splits are not taken into account."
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

    def _match(self, positions: list[_Position], answers: Answers,
               left_out: list[str]) -> tuple[list[tuple[_Position, AssetCandidate]], list[Question]]:
        followed = self._service.followed()
        pool = [*load_catalog(), *followed]
        by_isin: dict[str, dict[str, AssetCandidate]] = {}
        for a in pool:
            if a.isin:
                by_isin.setdefault(a.isin.upper(), {})[a.symbol] = a
        symbols = by_symbol(pool)
        mine = {a.symbol for a in followed}
        matched, questions = [], []
        for p in positions:
            key = p.row.key
            if key in answers.assets:
                symbol = answers.assets[key]
                if not symbol:
                    left_out.append(f"{p.row.label}, as you asked")
                elif symbol.upper() in symbols:
                    matched.append((p, symbols[symbol.upper()]))
                else:
                    raise InvalidChange(f"I don't know the asset {symbol}.")
                continue
            sure, options = _candidates(p, pool, by_isin, mine)
            if sure:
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
                left_out.append(f"{p.row.label}{isin}, which is not in InvestApp's lists")
        return matched, questions

    def _changes(self, matched: list[tuple[_Position, AssetCandidate]], answers: Answers,
                 left_out: list[str]) -> tuple[list, list[str]]:
        """The changes, and the holdings that are here already with other numbers. Holdings that the
        list does not mention stay as they are."""
        changes, clash = [], []
        seen: set[str] = set()
        for p, asset in matched:
            asset = self._service.as_followed(asset)
            if asset.symbol in seen:
                left_out.append(f"{p.row.label}, because {asset.symbol} is in the list twice")
                continue
            seen.add(asset.symbol)
            before = self._repo.get_asset_row(asset.symbol)
            listed = (p.quantity, p.price, p.currency or None, p.bought or None)
            held = before and before["holding"]
            fresh, others, alike = holding_changes.new_trades(asset.symbol, p.trades) if p.trades else ([], [], [])
            if p.trades and not fresh:
                continue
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
            try:
                changes.append(
                    holding_changes.record(asset, before, fresh, p.currency or None, others) if p.trades else
                    holding_changes.correct(asset, before, *listed)
                    if held and answers.held == "replace" else
                    holding_changes.buy(asset, before, *listed, source="import"))
            except InvalidChange as exc:
                left_out.append(f"{asset.symbol}. {exc}")
                continue
            if alike and not (held and answers.held == "replace"):
                days = ", ".join(day_text(d) for d in sorted(set(alike))[:3])
                changes[-1].lines.append(Line(
                    label="Please check", after=f"The same number of shares is already recorded on {days}, at another price"))
        return changes, clash


def _candidates(p: _Position, pool: list[AssetCandidate], by_isin: dict[str, dict[str, AssetCandidate]],
                mine: set[str]) -> tuple[AssetCandidate | None, list[AssetCandidate]]:
    """(the asset, []) when there is no doubt, otherwise (None, options to ask about)."""
    row = p.row
    ticker = row.symbol.upper()
    listed = list(by_isin.get(row.isin, {}).values()) if row.isin else []
    if listed:
        # One product, several exchanges: an own holding, the file's ticker or its currency decides.
        for fits in (lambda a: a.symbol in mine, lambda a: a.symbol.upper().split(".")[0] == ticker.split(".")[0],
                     lambda a: a.price_currency == p.currency):
            narrowed = [a for a in listed if fits(a)]
            if len(narrowed) == 1:
                return narrowed[0], []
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
