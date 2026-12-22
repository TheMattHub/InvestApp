"""What a request about a holding means for the record of buys and sells.

Each function returns the change with the row that will follow from it, worked out by replaying the
record with the new entry, so that a contradiction is explained before anything is saved.
"""
import hashlib
import math
from collections import Counter
from datetime import date
from typing import Any

from pydantic import ValidationError

from investapp.models import AssetCandidate, Transaction, TransactionInput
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

_NEW_ID = 2**62  # sorts after every stored entry
_SAME_PRICE = 0.01  # how far two exports of one trade may differ
_SHOWN = 3  # trades listed one by one under a change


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
    return change


def _entry_text(t: TransactionInput) -> str:
    text = f"{'Bought' if t.kind == 'buy' else 'Sold'} {number_text(t.quantity)}"
    if t.price is not None:
        text += f" at {number_text(t.price)} {t.currency or ''}".rstrip()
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


def new_trades(symbol: str, trades: list[tuple[str, float, float]]) -> tuple[list[tuple[str, tuple]], list[int], list[str]]:
    """(the trades of a broker's file that are not recorded yet, each with its reference; the ids of
    buys and sells recorded some other way that the file does not show; the days on which a new
    trade looks like a recorded one except for its price).

    A trade is (day, shares, price per share), with shares below zero for a sale. Another export of the
    same broker can round the price or include the fee, and a trade may have been typed by hand, so
    day, side and shares decide, with a price that is close. Each entry stands for one trade only."""
    seen: Counter = Counter()
    left = [t for t in _entries(symbol) if t.kind != "split"]
    unknown = []
    for trade in trades:
        seen[trade] += 1  # two equal trades on one day are two trades
        ref = "file:" + hashlib.sha256(repr((symbol, trade, seen[trade])).encode()).hexdigest()[:32]
        same = next((t for t in left if t.import_ref == ref), None)
        if same:
            left.remove(same)
        else:
            unknown.append((ref, trade))
    fresh, look_alikes = [], []
    for ref, trade in unknown:
        near = sorted((_price_gap(t, trade), t.tx_id) for t in left if _same_deal(t, trade))
        if near and near[0][0] <= _SAME_PRICE:
            left = [t for t in left if t.tx_id != near[0][1]]
            continue
        fresh.append((ref, trade))
        if near:
            look_alikes.append(trade[0])
    return fresh, [t.tx_id for t in left if not (t.import_ref or "").startswith("file:")], look_alikes


def _same_deal(t: Transaction, trade: tuple[str, float, float]) -> bool:
    day, shares, _ = trade
    return (t.traded_at or "")[:10] == day and (t.kind == "buy") == (shares > 0) \
        and math.isclose(t.quantity, abs(shares), rel_tol=1e-6)


def _price_gap(t: Transaction, trade: tuple[str, float, float]) -> float:
    return math.inf if not t.price else abs(t.price / trade[2] - 1)


def record(asset: AssetCandidate, before: dict | None, trades: list[tuple[str, tuple]], currency: str | None = None,
           instead_of: list[int] | None = None) -> Change:
    """Take in the trades of a broker's file one by one, in the place of the entries `instead_of`."""
    new = [_entry(
        symbol=asset.symbol, kind="buy" if shares > 0 else "sell", quantity=abs(shares), price=price, traded_at=day,
        currency=currency or (before or {}).get("price_currency") or asset.price_currency, source="import",
        import_ref=ref, name=asset.name, asset_id=asset.asset_id, asset_type=asset.asset_type,
        regions=asset.regions, sectors=asset.sectors, themes=asset.themes)
        for ref, (day, shares, price) in trades]
    kept = [t for t in _entries(asset.symbol) if t.tx_id not in (instead_of or [])]
    return _change(asset, before, [*kept, *(_as_stored(t, _NEW_ID + i) for i, t in enumerate(new))],
                   Trade(add=new, delete=instead_of or []))


def sell(asset: AssetCandidate, before: dict, quantity: float, price: float | None = None,
         currency: str | None = None, day: str | None = None) -> Change:
    new = _entry(symbol=asset.symbol, kind="sell", quantity=quantity, price=price,
                 traded_at=day or date.today().isoformat(),
                 currency=currency or before["price_currency"], source="assistant")
    return _change(asset, before, [*_entries(asset.symbol), _as_stored(new, _NEW_ID)], Trade(add=[new]))


def correct(asset: AssetCandidate, before: dict, quantity: float | None = None, price: float | None = None,
            currency: str | None = None, day: str | None = None) -> Change | None:
    """Change what was recorded; None when it says so already. Only possible while one entry holds
    the whole story: with several, no one can tell which of them is wrong."""
    if is_recorded(before, quantity, price, currency, day):
        return None
    entries = _entries(asset.symbol)
    if len(entries) != 1:
        raise InvalidChange(
            f"{asset.symbol} has several recorded buys, sells or splits, so I can't tell which one to correct. "
            "Open it on the Portfolio page and change the wrong one, or tell me what you bought or sold.")
    old = entries[0]
    values = {k: v for k, v in old.model_dump().items() if k in TransactionInput.model_fields}
    if quantity is not None:
        values["quantity"] = quantity
    if price is not None:
        values |= {"price": price, "currency": currency or before["price_currency"], "fee": 0.0}
    if day is not None:
        values["traded_at"] = day
    new = _entry(**values)
    return _change(asset, before, [_as_stored(new, old.tx_id)], Trade(correct={old.tx_id: new}))


def remove(asset: AssetCandidate, before: dict) -> Change:
    """Take the asset out, with its record when it is owned. What was sold earlier stays recorded
    when it is only watched now."""
    return asset_change(asset.symbol, asset.name, before, None,
                        Trade(forget=True) if before["holding"] else None)
