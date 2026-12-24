"""What a request about a holding means for the record of buys and sells.

Each function returns the change with the row that will follow from it, worked out by replaying the
record with the new entry, so that a contradiction is explained before anything is saved.
"""
import hashlib
import math
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from pydantic import ValidationError

from investapp.models import AssetCandidate, Transaction, TransactionInput
from investapp.services import bonds, share_splits
from investapp.services.assistant.changes import (
    Change,
    InvalidChange,
    Line,
    Trade,
    asset_change,
    day_text,
    new_row,
    number_text,
)
from investapp.services.transactions import TransactionError, TransactionService, position
from investapp.storage import AppRepository

_NEW_ID = 2**62  # sorts after every stored entry
_SAME_PRICE = 0.01  # how far two exports of one trade may differ
_SHOWN = 3  # trades listed one by one under a change
# Days between two records of one payment: a dividend is dated by its payment or its booking.
_SAME_PAYMENT = {"dividend": 4, "fee": 0}


@dataclass(frozen=True)
class FileTrade:
    """One buy or sale in a broker's file, with shares below zero for a sale."""
    day: str
    shares: float
    price: float
    fee: float = 0.0  # in the currency of the price

    @property
    def deal(self) -> tuple[str, float, float]:
        """What identifies it. Without the fee: files taken in before fees were read must match."""
        return self.day, self.shares, self.price


@dataclass(frozen=True)
class FilePayment:
    """A dividend as received, or a fee that stands on its own."""
    kind: str  # "dividend" | "fee"
    day: str
    amount: float
    currency: str


@dataclass(frozen=True)
class SplitQuestion:
    trade: FileTrade
    shares_today: float  # if the file shows the shares of that time


@dataclass
class NewTrades:
    fresh: list[tuple[str, FileTrade]]  # not recorded yet, each with its reference
    others: list[int]  # buys and sells recorded some other way that the file does not show
    alike: list[str]  # days on which a new trade looks like a recorded one except for its price
    fees: dict[int, float]  # fees that recorded trades of the same file still lack
    ask: SplitQuestion | None = None  # set when the file's shares could be from before or after a split
    unanswered: bool = False  # the record itself waits for an answer about a split


def _entries(symbol: str) -> list[Transaction]:
    return [t for t in TransactionService().list(symbol=symbol) if t.kind in ("buy", "sell", "split")]


def _entry(**values: Any) -> TransactionInput:
    try:
        return TransactionInput(**values)
    except ValidationError as exc:
        raise InvalidChange(exc.errors()[0]["msg"].removeprefix("Value error, ")) from exc


def _as_stored(new: TransactionInput, tx_id: int) -> Transaction:
    return Transaction.model_construct(**new.model_dump(), tx_id=tx_id, profile_id="", created_at="",
                                       fx_rate=None, fx_date=None, fx_pair=None)


def _change(asset: AssetCandidate, before: dict | None, entries: list[Transaction], trade: Trade) -> Change:
    try:
        p = position(entries)
    except TransactionError as exc:
        raise InvalidChange(str(exc)) from exc
    row = before or new_row(asset)
    holding = {
        "is_external": False, "asset_type": asset.asset_type, "regions": asset.regions,
        "sectors": asset.sectors, "themes": asset.themes, **(row["holding"] or {}),
        "quantity": p.quantity, "purchase_date": p.first_bought[:10] if p.first_bought else None,
    } if p.quantity else None
    after = {**row, "entry_price": p.average_price if p.quantity else p.last_sell_price,
             "price_currency": p.currency, "holding": holding}
    change = asset_change(asset.symbol, asset.name, before, after, trade)
    if before and before["holding"]:  # the total alone would not show the price and date recorded
        shown = trade.add if len(trade.add) <= _SHOWN else []
        change.lines += [Line(label="Recorded as", after=_entry_text(t)) for t in shown]
    if len(trade.add) > (_SHOWN if before and before["holding"] else 1):
        days = sorted(t.traded_at for t in trade.add if t.traded_at)
        change.lines.append(Line(label="Recorded as", after=f"{len(trade.add)} trades, {day_text(days[0])} to {day_text(days[-1])}"))
    old = [(t.quantity, t.quantity * times) for t in trade.add
           if t.kind == "buy" and (times := _counted_since(asset.symbol, t.traded_at)) != 1]
    if old:
        change.lines.append(Line(label="Share split since", after=f"{number_text(sum(o[0] for o in old))} bought then "
                                 f"count as {number_text(round(sum(o[1] for o in old), 8))} now"))
    return change


def _entry_text(t: TransactionInput) -> str:
    text = f"{'Bought' if t.kind == 'buy' else 'Sold'} {number_text(t.quantity)}"
    if t.price is not None:
        text += f" at {bonds.price_text(t.symbol, t.price, t.currency, t.asset_type)}"
    return f"{text}, {day_text(t.traded_at)}" if t.traded_at else text


def is_recorded(row: dict, quantity: float | None, price: float | None, currency: str | None,
                day: str | None) -> bool:
    """Whether the holding already has these values; None stands for not given."""
    return (quantity is None or math.isclose(quantity, row["holding"]["quantity"])) \
        and (price is None or (row["entry_price"] is not None and math.isclose(price, row["entry_price"], rel_tol=1e-6)
                               and currency in (None, row["price_currency"]))) \
        and day in (None, row["holding"]["purchase_date"])


def needs_a_date(symbol: str) -> bool:
    """Whether a buy without a date is taken as today's. An undated buy counts as the first of all,
    which is right only when nothing is recorded yet."""
    return bool(_entries(symbol))


def buy(asset: AssetCandidate, before: dict | None, quantity: float, price: float | None = None,
        currency: str | None = None, day: str | None = None, source: str = "assistant") -> Change:
    entries = _entries(asset.symbol)
    price = bonds.unit_price(asset.symbol, price, asset.asset_type)
    if price is None and before and before["holding"] and before["entry_price"] is not None:
        raise InvalidChange(
            f"What did you pay per share? Without it the return of {asset.symbol} can't be worked out any "
            f"more. For example: bought {quantity:g} {asset.symbol} at 50.")
    new = _entry(
        symbol=asset.symbol, kind="buy", quantity=quantity, price=price,
        traded_at=day or (date.today().isoformat() if entries else None),
        currency=currency or ((before or {}).get("price_currency") if entries else None) or asset.price_currency,
        source=source, name=asset.name, asset_id=asset.asset_id, asset_type=asset.asset_type,
        regions=asset.regions, sectors=asset.sectors, themes=asset.themes)
    return _change(asset, before, [*entries, _as_stored(new, _NEW_ID)], Trade(add=[new]))


def _reference(*what: Any) -> str:
    return "file:" + hashlib.sha256(repr(what).encode()).hexdigest()[:32]


def _counted_since(symbol: str, day: str | None) -> float:
    """What the record multiplies the shares of a trade on that day by, for the splits since."""
    return math.prod(t.quantity for t in _entries(symbol)
                     if t.kind == "split" and (day or "")[:10] < t.traded_at[:10])


def _in_todays_shares(symbol: str, day: str | None, quantity: float | None, price: float | None) -> dict[str, float]:
    """How to record numbers that count every split, as a list of positions shows them."""
    times = _counted_since(symbol, day)
    now = {"quantity": quantity and quantity / times, "price": None if price is None else price * times}
    return {k: round(v, 8) for k, v in now.items() if v is not None}


def new_trades(symbol: str, trades: list[FileTrade], shares_are: str | None = None) -> NewTrades:
    """What a broker's file adds to the record.

    Another export of the same broker can round the price or include the fee, and a trade may have
    been typed by hand, so day, side and shares decide, with a price that is close. Each entry
    stands for one trade only. A missing fee is filled in only where the file is surely the one the
    entry came from: elsewhere the price may hold the fee already.

    Brokers show trades from before a share split in the shares of that time ("then") or in today's
    ("today"). A trade that is recorded already tells which; otherwise `shares_are` does, or `ask`
    is set. New trades come back in the shares the record uses."""
    seen: Counter = Counter()
    left = [t for t in _entries(symbol) if t.kind != "split"]
    splits = share_splits.known(AppRepository(), symbol) if trades and left else []
    unknown = []
    fees = {}
    for trade in trades:
        seen[trade.deal] += 1  # two equal trades on one day are two trades
        ref = _reference(symbol, trade.deal, seen[trade.deal])
        same = next((t for t in left if t.import_ref == ref), None)
        if same:
            left.remove(same)
            if trade.fee and not same.fee:
                fees[same.tx_id] = trade.fee
        else:
            unknown.append((ref, trade))
    ways = {trade.day: _ways(splits, trade.day) for _, trade in unknown}
    shown = set()
    rest = []
    for ref, trade in unknown:
        for way, times in ways[trade.day].items():
            near = _near(left, _times(trade, times))
            if near and near[0][0] <= _SAME_PRICE:
                left = [t for t in left if t.tx_id != near[0][1]]
                if len(set(ways[trade.day].values())) > 1:
                    shown.add(way)
                break
        else:
            rest.append((ref, trade))
    if len(shown) == 1:  # a file shows all its trades in the same way
        shares_are = shown.pop()
    fresh, look_alikes = [], []
    ask, unanswered = None, False
    for ref, trade in rest:
        way = ways[trade.day]
        if "unanswered" in way:
            unanswered = True
        elif len(set(way.values())) > 1 and shares_are is None:
            ask = ask or SplitQuestion(trade, abs(trade.shares) * way["then"] / way["today"])
        else:
            trade = _times(trade, way[shares_are or "then"])
        fresh.append((ref, trade))
        if _near(left, trade):
            look_alikes.append(trade.day)
    others = [t.tx_id for t in left if not (t.import_ref or "").startswith("file:")]
    return NewTrades(fresh, others, look_alikes, fees, ask, unanswered)


def new_payments(symbol: str, payments: list[FilePayment]) -> tuple[list[tuple[str, FilePayment]], list[FilePayment]]:
    """(the dividends and fees that are not recorded yet, each with its reference; those held back,
    because one with another amount is recorded around the same day). Two entries for one dividend,
    before and after tax, are likelier than two dividends within days, so the second is never added
    by itself. Each entry stands for one payment only."""
    left = [t for t in TransactionService().list(symbol=symbol) if t.kind in _SAME_PAYMENT and t.traded_at]
    seen: Counter = Counter()
    unknown = []
    for p in payments:
        what = (p.kind, p.day, p.amount, p.currency)
        seen[what] += 1
        ref = _reference(symbol, *what, seen[what])
        same = next((t for t in left if t.import_ref == ref), None)
        if same:
            left.remove(same)
        else:
            unknown.append((ref, p))

    def take(p: FilePayment, same_amount: bool) -> bool:
        near = []
        for t in left:
            apart = abs((date.fromisoformat(t.traded_at[:10]) - date.fromisoformat(p.day)).days)
            close = t.currency in (None, p.currency) and math.isclose(t.amount, p.amount, rel_tol=_SAME_PRICE)
            if t.kind == p.kind and apart <= _SAME_PAYMENT[p.kind] and (close or not same_amount):
                near.append((apart, t.tx_id, t))
        if near:
            left.remove(min(near)[2])
        return bool(near)

    unknown = [(ref, p) for ref, p in unknown if not take(p, same_amount=True)]
    fresh, held_back = [], []
    for ref, p in unknown:
        if take(p, same_amount=False):
            held_back.append(p)
        else:
            fresh.append((ref, p))
    return fresh, held_back


def _ways(splits: list[share_splits.Known], day: str) -> dict[str, float]:
    """What a file's shares of that day are multiplied by to be like the record's."""
    since = [s for s in splits if day < s.day]
    real = math.prod(s.ratio for s in since)
    if any(s.counted is None for s in since):
        return {"then": 1.0, "today": 1 / real, "unanswered": real}
    counted = math.prod(s.counted for s in since)
    return {"then": real / counted, "today": 1 / counted}


def _times(trade: FileTrade, times: float) -> FileTrade:
    return trade if times == 1 else replace(
        trade, shares=round(trade.shares * times, 8), price=round(trade.price / times, 8))


def _near(entries: list[Transaction], trade: FileTrade) -> list[tuple[float, int]]:
    """(how far the price is off, id) of the entries with the same day, side and shares."""
    return sorted((_price_gap(t, trade), t.tx_id) for t in entries if _same_deal(t, trade))


def _same_deal(t: Transaction, trade: FileTrade) -> bool:
    return (t.traded_at or "")[:10] == trade.day and (t.kind == "buy") == (trade.shares > 0) \
        and math.isclose(t.quantity, abs(trade.shares), rel_tol=1e-6)


def _price_gap(t: Transaction, trade: FileTrade) -> float:
    return math.inf if not t.price else abs(t.price / trade.price - 1)


def _again(old: Transaction, **values: Any) -> TransactionInput:
    """A recorded entry with some values changed."""
    return _entry(**{k: v for k, v in old.model_dump().items() if k in TransactionInput.model_fields} | values)


def record(asset: AssetCandidate, before: dict | None, trades: list[tuple[str, FileTrade]], currency: str | None = None,
           instead_of: list[int] | None = None, fees: dict[int, float] | None = None) -> Change:
    """Take in the trades of a broker's file one by one, in the place of the entries `instead_of`,
    and the `fees` of trades that were recorded without them."""
    new = [_entry(
        symbol=asset.symbol, kind="buy" if t.shares > 0 else "sell", quantity=abs(t.shares), price=t.price,
        traded_at=t.day, fee=t.fee,
        currency=currency or (before or {}).get("price_currency") or asset.price_currency, source="import",
        import_ref=ref, name=asset.name, asset_id=asset.asset_id, asset_type=asset.asset_type,
        regions=asset.regions, sectors=asset.sectors, themes=asset.themes)
        for ref, t in trades]
    kept = {t.tx_id: t for t in _entries(asset.symbol) if t.tx_id not in (instead_of or [])}
    correct = {tx_id: _again(kept[tx_id], fee=fee) for tx_id, fee in (fees or {}).items()}
    kept |= {tx_id: _as_stored(t, tx_id) for tx_id, t in correct.items()}
    change = _change(asset, before, [*kept.values(), *(_as_stored(t, _NEW_ID + i) for i, t in enumerate(new))],
                     Trade(add=new, correct=correct, delete=instead_of or []))
    if paid := sum(t.fee for t in new):
        change.lines.append(Line(label="Fees in these trades", after=f"{number_text(round(paid, 2))} {new[0].currency or ''}".rstrip()))
    if correct:
        n = len(correct)
        change.lines.append(Line(label="Fees added", after=f"to {n} trade{'s' if n != 1 else ''} recorded without them"))
    return change


def add_payments(asset: AssetCandidate, before: dict | None, change: Change | None,
                 payments: list[tuple[str, FilePayment]]) -> Change:
    """Put dividends and fees in the record, together with the asset's other changes if it has any.
    They don't change what is owned."""
    new = [_entry(symbol=asset.symbol, kind=p.kind, traded_at=p.day, amount=p.amount,
                  currency=p.currency or (before or {}).get("price_currency") or asset.price_currency,
                  source="import", import_ref=ref) for ref, p in payments]
    alone = change is None
    if change is None:
        change = Change(kind="asset", target=asset.symbol, before=before, after=before or new_row(asset), trade=Trade())
    change.trade.add += new
    for kind in _SAME_PAYMENT:
        some = [t for t in new if t.kind == kind]
        if some:
            change.lines.append(Line(label=f"{asset.symbol}, {asset.name}" if alone else "Recorded as",
                                     after=_payments_text(kind, some)))
    return change


def _payments_text(kind: str, some: list[TransactionInput]) -> str:
    total: Counter = Counter()
    for t in some:
        total[t.currency or ""] += t.amount
    money = " and ".join(f"{number_text(round(v, 2))} {c}".strip() for c, v in total.items())
    days = sorted(t.traded_at for t in some)
    if len(some) == 1:
        return f"{kind.capitalize()} of {money}, {day_text(days[0])}"
    return f"{len(some)} {kind}s, {money} in all, {day_text(days[0])} to {day_text(days[-1])}"


def first_buy(symbol: str, change: Change | None) -> str | None:
    """The day of the first buy once the change is made, "" when it has no day; None without a buy."""
    trade = (change and change.trade) or Trade()
    kept = [t for t in _entries(symbol) if t.tx_id not in trade.delete]
    return min(((t.traded_at or "")[:10] for t in [*kept, *trade.add] if t.kind == "buy"), default=None)


def sell(asset: AssetCandidate, before: dict, quantity: float, price: float | None = None,
         currency: str | None = None, day: str | None = None) -> Change:
    price = bonds.unit_price(asset.symbol, price, asset.asset_type)
    new = _entry(symbol=asset.symbol, kind="sell", quantity=quantity, price=price,
                 traded_at=day or date.today().isoformat(),
                 currency=currency or before["price_currency"], source="assistant")
    return _change(asset, before, [*_entries(asset.symbol), _as_stored(new, _NEW_ID)], Trade(add=[new]))


def correct(asset: AssetCandidate, before: dict, quantity: float | None = None, price: float | None = None,
            currency: str | None = None, day: str | None = None) -> Change | None:
    """Change what was recorded; None when it says so already. Only possible while one entry holds
    the whole story: with several, no one can tell which of them is wrong."""
    price = bonds.unit_price(asset.symbol, price, asset.asset_type)
    if is_recorded(before, quantity, price, currency, day):
        return None
    record = _entries(asset.symbol)
    entries = [t for t in record if t.kind != "split"]
    if len(entries) != 1:
        raise InvalidChange(
            f"{asset.symbol} has several recorded buys and sells, so I can't tell which one to correct. "
            "Open it on the Portfolio page and change the wrong one, or tell me what you bought or sold.")
    old = entries[0]
    values: dict[str, Any] = {}
    # "I own 100" and the average price are meant in today's shares.
    values |= _in_todays_shares(asset.symbol, day or old.traded_at, quantity, price)
    if price is not None:
        values |= {"currency": currency or before["price_currency"], "fee": 0.0}
    if day is not None:
        values["traded_at"] = day
    new = _again(old, **values)
    splits = [t for t in record if t.kind == "split"]
    return _change(asset, before, [*splits, _as_stored(new, old.tx_id)], Trade(correct={old.tx_id: new}))


def add_position(asset: AssetCandidate, before: dict | None, quantity: float, price: float | None,
                 currency: str | None, day: str | None) -> Change:
    """A line of a list of positions: it counts every split, whenever the shares were bought."""
    now = _in_todays_shares(asset.symbol, day or date.today().isoformat(), quantity, price)
    return buy(asset, before, now["quantity"], now.get("price"), currency, day, source="import")


def remove(asset: AssetCandidate, before: dict) -> Change:
    """Take the asset out, with its record when it is owned. What was sold earlier stays recorded
    when it is only watched now."""
    return asset_change(asset.symbol, asset.name, before, None,
                        Trade(forget=True) if before["holding"] else None)
