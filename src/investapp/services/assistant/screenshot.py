"""Holdings out of a screenshot of a broker's page or app.

The browser reads the picture on the person's own device and sends only the words with their
places; the picture itself goes nowhere. The rows found here are a draft: the person checks them
next to the picture, and then they take the same way as a pasted list (`holdings_import`).
A price is taken only when the screen calls it the average or purchase price.
"""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import get_close_matches

from pydantic import BaseModel, Field

from investapp.catalog import load_catalog
from investapp.services.assistant import commands
from investapp.services.assistant.holdings_import import COLUMN_OF, plain

MAX_WORDS = 4000
_UNSURE = 70  # the reader's confidence, out of 100

_NUM = r"\d(?:[\d.,']*\d)?"
_UNIT = (r"(?:shares?|units?|pcs|pieces|azioni|azione|quote|quota|titoli|pz|stk|stück|anteile|aktien|actions?|parts?"
         r"|titres|acciones|participaciones)")
_QUANTITY = re.compile(
    rf"(?<![\w.,])(?:[x×]\s?(?P<a>{_NUM})(?![\w%])|(?P<b>{_NUM})\s?(?:{_UNIT}\b|[x×](?=\s|$))"
    rf"|(?:qty|quantity|quantità|quantita|menge|anzahl|shares|units|azioni|quote|cantidad|quantité)[.:]?\s(?P<c>{_NUM})(?![\w%]))",
    re.IGNORECASE)
_PAID_WORDS = (r"(?:\bavg|\baverage|ø|\bmedio|\bcarico|\bpmc|\bbuy[- ]?in\b|\bentry|\bpaid|\bkaufkurs|\beinstand\w*|\bmoyen|\bpru"
               r"|\brevient)")
_PAID = re.compile(
    rf"{_PAID_WORDS}"
    rf"[^\d€$£]{{0,20}}?(?P<before>{commands.CURRENCY}\s?)?(?P<price>{_NUM})(?:\s?(?P<after>{commands.CURRENCY})(?!\w))?",
    re.IGNORECASE)
_AMOUNT = re.compile(rf"[-+−]?\s?{commands.CURRENCY}?\s?[-+−]?{_NUM}\s?(?:{commands.CURRENCY}|%)?", re.IGNORECASE)
_NOT_A_NAME = re.compile(
    r"\b(?:avg|average|price|total|totale|gesamt|value|valore|balance|saldo|cash|liquidit\w*|portfolio|portafoglio|depot"
    r"|investments?|investimenti|today|oggi|prezzo|medio|preis|kurs|return|rendimento|profit|gain|loss|buy|sell|search)\b",
    re.IGNORECASE)
# Labels with one of those words that are not a price per share: "Average volume", "Dividends paid".
_NOT_PAID = re.compile(r"vol|dividend|fee|total|value|yield|date|return|cost basis", re.IGNORECASE)
_ISIN = re.compile(r"\b[A-Z1|]{2}[A-Z0-9]{9}[0-9OISB]\b")
_OWNED = {"azioni", "quote", "titoli", "aktien", "anteile", "parts", "actions", "acciones", "you own", "position"}
_LOOKALIKES = str.maketrans("OQDILSBZG", "000115826")


class Word(BaseModel):
    text: str = Field(max_length=200)
    sure: float = 100  # 0 to 100
    x0: float
    y0: float
    x1: float
    y1: float


class Row(BaseModel):
    """One holding as read, still as text."""
    name: str = ""
    isin: str = ""
    quantity: str = ""
    price: str = ""  # paid per share
    currency: str = ""
    check: list[str] = Field(default_factory=list)  # fields the reader was not sure of


class Reading(BaseModel):
    rows: list[Row]
    decimal: str | None = None  # "." when the numbers were rewritten with a decimal point


@dataclass
class _Cell:
    """Words that stand together."""
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1

    @property
    def unsure(self) -> bool:
        return any(w.sure < _UNSURE for w in self.words)


@dataclass
class _Line:
    cells: list[_Cell] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(c.text for c in self.cells)


def read(words: Iterable[Word]) -> Reading:
    words = list(words)
    rows = _rows(words)
    decimal = _decimal_sign(words)
    if decimal:
        for row in rows:
            row.quantity, row.price = (_plain_number(v, decimal) for v in (row.quantity, row.price))
    return Reading(rows=rows, decimal="." if decimal else None)


def _decimal_sign(words: list[Word]) -> str | None:
    """"," or ".", when the amounts anywhere on the screen agree about it."""
    votes = [m[1] for w in words if (m := re.search(r"\d([.,])\d\d(?!\d)", w.text))]
    votes += [max(w.text.rfind("."), w.text.rfind(",")) == w.text.rfind(",") and "," or "."
              for w in words if re.search(r"\d\.\d{3},\d|\d,\d{3}\.\d", w.text)]
    return next((s for s in ".," if votes and votes.count(s) >= 0.8 * len(votes)), None)


def _plain_number(text: str, decimal: str) -> str:
    other = "," if decimal == "." else "."
    return text.replace(other, "").replace("'", "").replace(decimal, ".")


def _rows(words: list[Word]) -> list[Row]:
    lines = _lines([w for w in words if w.text.strip() and w.x1 > w.x0 and w.y1 > w.y0])
    rows = _table(lines) or _one_asset(lines) or _cards(lines) or _names_only(lines)
    known = {_key(a.isin): a.isin for a in load_catalog() if a.isin}
    seen, out = set(), []
    for row in rows:
        if row.isin:
            sure = known.get(_key(row.isin))
            row.isin = sure or row.isin
            if sure is None:
                row.check.append("isin")
        mark = (row.name.lower(), row.isin, row.quantity)
        if mark not in seen:
            seen.add(mark)
            out.append(row)
    return out


def _key(isin: str) -> str:
    """The ISIN with letters and digits that look alike made equal."""
    return isin.upper().replace("|", "I").translate(_LOOKALIKES)


# --- Words to lines and cells ----------------------------------------------------------------

def _lines(words: list[Word]) -> list[_Line]:
    rows: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w.y0 + w.y1):
        middle = (w.y0 + w.y1) / 2
        if rows:
            last = rows[-1][-1]
            if abs(middle - (last.y0 + last.y1) / 2) < 0.45 * max(w.y1 - w.y0, last.y1 - last.y0):
                rows[-1].append(w)
                continue
        rows.append([w])
    return [_split(sorted(row, key=lambda w: w.x0)) for row in rows]


def _split(words: list[Word]) -> _Line:
    heights = sorted(w.y1 - w.y0 for w in words)
    gap = 1.1 * heights[len(heights) // 2]
    line = _Line([_Cell([words[0]])])
    for w in words[1:]:
        if w.x0 - line.cells[-1].x1 > gap:
            line.cells.append(_Cell([w]))
        else:
            line.cells[-1].words.append(w)
    return line


def _column(text: str) -> str | None:
    title = plain(text)
    if title in COLUMN_OF:
        return COLUMN_OF[title]
    close = get_close_matches(title, COLUMN_OF, n=1, cutoff=0.86) if len(title) > 4 else []
    return COLUMN_OF[close[0]] if close else None


def _money(text: str) -> tuple[str, str]:
    """("101,50", "EUR") from "101,50 €"."""
    number = re.search(_NUM, text)
    sign = re.search(commands.CURRENCY, text, re.IGNORECASE)
    return number.group() if number else "", _currency(sign.group() if sign else "")


def _currency(sign: str) -> str:
    return commands.CURRENCIES.get(sign.strip().lower(), "")


def _is_name(cell: _Cell) -> bool:
    text = cell.text
    return bool(re.search(r"[^\W\d_]{3}|\b[A-Z]{2,5}\b", text)) and not _AMOUNT.fullmatch(text) \
        and not _NOT_A_NAME.search(text) and _column(text) is None


# --- Kinds of screen -------------------------------------------------------------------------

def _table(lines: list[_Line]) -> list[Row]:
    """A page with column titles."""
    for i, line in enumerate(lines):
        titles = [(c, column) for c in line.cells if (column := _column(c.text))]
        found = {column for _, column in titles}
        if "quantity" not in found or not found & {"name", "isin", "symbol"}:
            continue
        rows = []
        for below in lines[i + 1:]:
            got: dict[str, list[_Cell]] = {}
            for cell in below.cells:
                title = min(line.cells, key=lambda t: _distance(t, cell))
                column = next((name for t, name in titles if t is title), None)
                if column:
                    got.setdefault(column, []).append(cell)
            name = " ".join(c.text for c in got.get("name", got.get("symbol", [])))
            if "quantity" not in got:
                # A total with its amount under a title not used here also has only a name.
                total = _NOT_A_NAME.search(name) and (len(below.cells) > 1 or not _NOT_A_NAME.sub("", name).strip(" .:"))
                if name and rows and set(got) == {"name"} and not total:
                    rows[-1].name += f" {name}"  # the name runs over two lines
                continue
            row = Row(name=name, quantity=_money(got["quantity"][0].text)[0],
                      isin="".join(c.text for c in got.get("isin", [])).replace(" ", "").upper())
            if "paid" in got:
                row.price, row.currency = _money(" ".join(c.text for c in got["paid"]))
            row.currency = row.currency or next((
                cur for column in ("currency", "price") if column in got
                and (cur := _money(got[column][0].text)[1])), "")
            row.check = [f for f, column in (("name", "name"), ("quantity", "quantity"), ("price", "paid"))
                         if any(c.unsure for c in got.get(column, []))]
            if row.quantity and (row.name or row.isin):
                rows.append(row)
        if rows:
            return rows
    return []


def _paid_label(text: str) -> str | None:
    paid = re.search(_PAID_WORDS, text, re.IGNORECASE) and not re.search(r"\d", text) and not _NOT_PAID.search(text)
    return "paid" if paid else None


def _distance(title: _Cell, cell: _Cell) -> tuple[float, float]:
    apart = max(title.x0 - cell.x1, cell.x0 - title.x1, 0)
    return apart, min(abs(title.x0 - cell.x0), abs(title.x1 - cell.x1))


def _one_asset(lines: list[_Line]) -> list[Row]:
    """The page of a single asset: labels with their value beside or below them."""
    row, first = Row(), None
    for i, line in enumerate(lines):
        for j, cell in enumerate(line.cells):
            column = "quantity" if plain(cell.text) in _OWNED else _column(cell.text) or _paid_label(cell.text)
            if column not in ("quantity", "paid", "isin"):
                continue
            beside = line.cells[j + 1] if j + 1 < len(line.cells) else None
            below = min(lines[i + 1].cells, key=lambda c: _distance(cell, c)) if i + 1 < len(lines) else None
            value = next((c for c in (beside, below) if c and _column(c.text) is None and re.search(r"\d", c.text)), None)
            if value is None:
                continue
            first = i if first is None else first
            if column == "isin":
                row.isin = value.text.replace(" ", "").upper()
            elif column == "quantity" and not row.quantity:
                row.quantity = _money(value.text)[0]
                row.check += ["quantity"] if value.unsure else []
            elif column == "paid" and not row.price:
                row.price, row.currency = _money(value.text)
                row.check += ["price"] if value.unsure else []
    if first is None or not row.quantity or not (row.price or row.isin):
        return []
    names = [c for line in lines[:first] for c in line.cells if _is_name(c)]
    if names:
        title = max(names, key=lambda c: max(w.y1 - w.y0 for w in c.words))
        row.name = title.text
        row.check += ["name"] if title.unsure else []
    return [row] if row.name or row.isin else []


def _cards(lines: list[_Line]) -> list[Row]:
    """An app's list: a name, with "x 12" or "12 shares" beside or below it."""
    blocks: list[tuple[int, int, Row]] = []  # line of the name, line of the quantity
    free = 0  # first line that no earlier block has used
    for i, line in enumerate(lines):
        for cell in line.cells:
            m = _QUANTITY.search(cell.text)
            if m is None:
                continue
            row = Row(quantity=m["a"] or m["b"] or m["c"], check=["quantity"] if cell.unsure else [])
            own = _PAID.sub(" ", _QUANTITY.sub(" ", cell.text)).strip(" ·,;:-")
            start = i
            if _is_name(_Cell([cell.words[0].model_copy(update={"text": own})])):
                row.name = own
            else:
                for k in range(i, max(free, i - 3) - 1, -1):
                    names = [c for c in lines[k].cells if c is not cell and _is_name(c) and not _QUANTITY.search(c.text)]
                    if names:
                        name = min(names, key=lambda c: abs(c.x0 - cell.x0))
                        row.name, start = name.text, k
                        row.check += ["name"] if name.unsure else []
                        break
            if row.name:
                blocks.append((start, i, row))
                free = i + 1
            break
    for n, (start, at, row) in enumerate(blocks):
        end = min(blocks[n + 1][0] if n + 1 < len(blocks) else len(lines), at + 3)
        text = "\n".join(line.text for line in lines[start:max(end, at + 1)])
        if isin := _ISIN.search(text):
            row.isin = isin.group()
        if paid := _PAID.search(text):
            row.price = paid["price"]
            row.currency = _currency(paid["before"] or paid["after"] or "")
    return [row for _, _, row in blocks]


def _names_only(lines: list[_Line]) -> list[Row]:
    """A list with names and values but no number of shares: the person fills that in."""
    rows = []
    for line in lines:
        name = line.cells[0]
        if _is_name(name) and any(_AMOUNT.fullmatch(c.text) and _money(c.text)[1] for c in line.cells[1:]):
            rows.append(Row(name=name.text, check=["name"] if name.unsure else []))
    return rows
