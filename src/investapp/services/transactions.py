"""Buys, sells, dividends, fees and share splits: the record of what is owned.

``TransactionService.apply`` is the only way to change it. One call adds, corrects, deletes and
restores any number of entries, all or none, then works out each touched holding again (quantity,
average cost, purchase-date exchange rate) and stores it where the rest of the app reads it.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from investapp.catalog import canonical_symbol
from investapp.models import Transaction, TransactionChange, TransactionInput
from investapp.services import bonds
from investapp.services.fx import normalize_currency, normalize_money
from investapp.storage import DEFAULT_PROFILE_ID, OPENING_BUYS_SQL, get_connection

_DUST = 1e-9  # units left over from float arithmetic after selling everything


class TransactionError(ValueError):
    """The change makes no sense (such as selling more than is owned); nothing was saved."""


@dataclass
class Position:
    quantity: float = 0.0
    average_price: float | None = None  # with buying fees; None when a buy has no price
    currency: str | None = None
    first_bought: str | None = None
    fx_rate: float | None = None  # cost-weighted over the buys; None when one has no rate
    fx_date: str | None = None
    fx_pair: str | None = None
    last_sell_price: float | None = None


def _order(t: Transaction) -> tuple[str, bool, int]:
    # Undated opening buys come first, and a day's buys before its sells. Entries with a time keep
    # their order; a sale known only by its day comes after them. A split happens before the market
    # opens, so that day's trades are in new shares.
    when, is_sell = t.traded_at or "", t.kind == "sell"
    if t.kind == "split":
        return when[:10], False, -1
    return (f"{when}T99" if is_sell and len(when) == 10 else when, is_sell, t.tx_id)


def position(transactions: Iterable[Transaction]) -> Position:
    """Replay one asset's entries at average cost. Raises TransactionError when they contradict."""
    p = Position()
    cost: float | None = 0.0
    cost_base: float | None = 0.0
    for t in sorted(transactions, key=_order):
        if t.kind == "split":  # the same money in more or fewer units
            p.quantity *= t.quantity
            continue
        if t.kind not in ("buy", "sell"):
            continue
        price, currency = normalize_money(t.price, t.currency)
        fee, _ = normalize_money(t.fee, t.currency)
        if t.kind == "buy" and p.quantity <= _DUST:
            # A new start: earlier, fully sold units no longer count.
            p, cost, cost_base = Position(first_bought=t.traded_at, fx_date=t.fx_date,
                                          fx_pair=t.fx_pair), 0.0, 0.0
        currency = normalize_currency(currency) or p.currency
        if p.currency and currency != p.currency:
            raise TransactionError(
                f"{t.symbol} is recorded in {p.currency}. Enter this one in {p.currency} too.")
        p.currency = currency
        if t.kind == "buy":
            p.quantity += t.quantity
            paid = None if price is None else price * t.quantity + (fee or 0.0)
            cost = None if cost is None or paid is None else cost + paid
            same_pair = t.fx_rate and t.fx_pair == p.fx_pair
            cost_base = (cost_base + paid * t.fx_rate
                         if cost_base is not None and paid is not None and same_pair else None)
        else:
            if t.quantity > p.quantity + _DUST:
                when = f" on {t.traded_at[:10]}" if t.traded_at else ""
                raise TransactionError(
                    f"You had {p.quantity:g} {t.symbol}{when}, so you can't sell {t.quantity:g}.")
            left = max(p.quantity - t.quantity, 0.0)
            share = left / p.quantity
            cost = None if cost is None else cost * share
            cost_base = None if cost_base is None else cost_base * share
            p.quantity = left if left > _DUST else 0.0
            p.last_sell_price = price
    if p.quantity and cost is not None:
        p.average_price = cost / p.quantity
        if cost and cost_base:
            p.fx_rate = cost_base / cost
    if p.fx_rate is None:
        p.fx_date = p.fx_pair = None
    return p


_COLUMNS = (
    "profile_id", "symbol", "kind", "traded_at", "quantity", "price", "fee", "amount", "currency",
    "fx_rate", "fx_date", "fx_pair", "note", "source", "import_ref", "name", "asset_id",
    "is_external", "asset_type", "regions_json", "sectors_json", "themes_json", "created_at",
)
_LISTS = ("regions", "sectors", "themes")
_LISTED = ("symbol", "asset_id", "name", "entry_price", "price_currency", "notes", "added_at")


def _from_row(row: Mapping[str, Any]) -> Transaction:
    data = dict(row)
    for key in _LISTS:
        data[key] = json.loads(data.pop(f"{key}_json"))
    # Stored values were checked on the way in; an old holding may hold what is refused today.
    return Transaction.model_construct(**{**data, "is_external": bool(data["is_external"])})


def _values(t: Transaction) -> list[Any]:
    data = t.model_dump()
    for key in _LISTS:
        data[f"{key}_json"] = json.dumps(data[key])
    data["is_external"] = int(data["is_external"])
    return [data[c] for c in _COLUMNS]


def _insert(conn: Any, t: Transaction, tx_id: int | None = None) -> int:
    """Add an entry, or put it in place of the one with this id."""
    marks = ", ".join("?" * (len(_COLUMNS) + 1))
    conn.execute("DELETE FROM transactions WHERE tx_id = ?", (tx_id,))
    try:
        return int(conn.execute(
            f"INSERT INTO transactions (tx_id, {', '.join(_COLUMNS)}) VALUES ({marks})",
            [tx_id, *_values(t)],
        ).lastrowid)
    except sqlite3.IntegrityError as exc:
        raise TransactionError(f"This {t.symbol} entry is already recorded.") from exc


def _load(conn: Any, profile_id: str, *, symbol: str | None = None,
          tx_id: int | None = None) -> list[Transaction]:
    sql, params = "SELECT * FROM transactions WHERE profile_id = ?", [profile_id]
    if symbol is not None:
        sql, params = sql + " AND symbol = ?", [*params, symbol]
    if tx_id is not None:
        sql, params = sql + " AND tx_id = ?", [*params, tx_id]
    return sorted((_from_row(r) for r in conn.execute(sql, params).fetchall()), key=_order)


def split_ref(symbol: str, t: TransactionInput) -> str:
    return f"split:{symbol}:{(t.traded_at or '')[:10]}"


def _resolve_symbol(conn: Any, profile_id: str, typed: str) -> str:
    """The spelling this portfolio already uses for the asset, else the catalog's."""
    listed = canonical_symbol(typed)
    for symbol in (typed, typed.upper(), listed, listed.removesuffix(".US")):
        if conn.execute(
            "SELECT 1 FROM watchlist_entries WHERE profile_id = ? AND symbol = ? UNION "
            "SELECT 1 FROM transactions WHERE profile_id = ? AND symbol = ?",
            (profile_id, symbol, profile_id, symbol),
        ).fetchone():
            return symbol
    return listed


def _store_position(conn: Any, profile_id: str, symbol: str) -> None:
    """Write the position where the rest of the app reads it. An asset no longer owned stays on
    the watchlist, with the sale price as the reference."""
    transactions = _load(conn, profile_id, symbol=symbol)
    p = position(transactions)
    entry = conn.execute(
        "SELECT entry_id FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
        (profile_id, symbol),
    ).fetchone()
    if not p.quantity:
        if entry is None:
            return
        if conn.execute(
            "DELETE FROM holding_metadata WHERE entry_id = ?", (entry["entry_id"],)).rowcount:
            conn.execute(
                "UPDATE watchlist_entries SET entry_price = ?, price_currency = ? WHERE entry_id = ?",
                (p.last_sell_price, p.currency, entry["entry_id"]))
        return
    buys = [t for t in transactions if t.kind == "buy"]
    # What the asset is comes from the latest buy that says so.
    facts = next((t for t in reversed(buys) if t.asset_type or t.regions or t.sectors), buys[-1])
    if entry is None:
        name = next((t.name for t in reversed(buys) if t.name), symbol)
        asset_id = next((t.asset_id for t in reversed(buys) if t.asset_id), "")
        entry_id = conn.execute(
            "INSERT INTO watchlist_entries (profile_id, symbol, asset_id, name, added_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (profile_id, symbol, asset_id, name, datetime.now(UTC).replace(microsecond=0).isoformat()),
        ).lastrowid
    else:
        entry_id = entry["entry_id"]
    conn.execute(
        "UPDATE watchlist_entries SET entry_price = ?, price_currency = ? WHERE entry_id = ?",
        (p.average_price, p.currency, entry_id))
    conn.execute(
        """
        INSERT OR REPLACE INTO holding_metadata
            (entry_id, quantity, purchase_date, is_external, asset_type, regions_json, sectors_json,
             themes_json, entry_fx_rate, entry_fx_date, entry_fx_pair)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (entry_id, p.quantity, p.first_bought[:10] if p.first_bought else None,
         int(facts.is_external), facts.asset_type, json.dumps(facts.regions),
         json.dumps(facts.sectors), json.dumps(facts.themes), p.fx_rate, p.fx_date, p.fx_pair))


class TransactionService:
    def list(self, profile_id: str = DEFAULT_PROFILE_ID, symbol: str | None = None) -> list[Transaction]:
        """Newest first."""
        with get_connection() as conn:
            return _load(conn, profile_id, symbol=symbol)[::-1]

    def apply(
        self,
        *,
        add: Iterable[TransactionInput] = (),
        correct: Mapping[int, TransactionInput] | None = None,
        delete: Iterable[int] = (),
        restore: Iterable[Transaction] = (),
        unlist: Iterable[str] = (),
        relist: Iterable[Mapping[str, Any]] = (),
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> TransactionChange:
        """Save everything or nothing. ``restore`` puts entries back exactly as they were, ids
        included. An added entry whose import_ref is already known is skipped and listed. ``unlist``
        names assets to take off the watchlist as well, if nothing of them is owned afterwards; ``relist``
        puts such rows back.

        Raises TransactionError when an entry is missing or the result makes no sense. No network:
        call ``routers.transactions.after_save`` for prices and exchange rates."""
        add, correct = list(add), dict(correct or {})
        for t in [*add, *correct.values()]:
            if t.kind in ("buy", "sell") and bonds.is_wrong(t.symbol, t.price, t.asset_type):
                raise TransactionError(
                    f"{t.symbol} is a bond: its price is stored per 1 of nominal value, such as 1.0108 for 101.08%.")
        change = TransactionChange()
        now = datetime.now(UTC).replace(microsecond=0).isoformat()
        touched: dict[str, None] = {}
        before: dict[int, Transaction] = {}
        after: dict[int, None] = {}

        def remember(conn: Any, tx_id: int) -> Transaction:
            found = _load(conn, profile_id, tx_id=tx_id)
            if not found:
                raise TransactionError("That entry no longer exists.")
            before.setdefault(tx_id, found[0])
            touched[found[0].symbol] = None
            return found[0]

        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(OPENING_BUYS_SQL)
            for tx_id in delete:
                remember(conn, tx_id)
                conn.execute("DELETE FROM transactions WHERE tx_id = ?", (tx_id,))
            for t in restore:
                existing = _load(conn, profile_id, tx_id=t.tx_id)
                if existing:
                    remember(conn, t.tx_id)
                elif t.profile_id != profile_id:
                    raise TransactionError("That entry belongs to another profile.")
                _insert(conn, t, t.tx_id)
                touched[t.symbol] = after[t.tx_id] = None
            for tx_id, new in correct.items():
                old = remember(conn, tx_id)
                data = new.model_dump()
                data["symbol"] = old.symbol  # another asset is a delete and an add
                if old.kind == "split" or new.kind == "split":
                    if old.kind != new.kind:
                        raise TransactionError("A split can't become another kind of entry.")
                    new = new.model_copy(update={"import_ref": split_ref(old.symbol, new)})
                    data["import_ref"] = new.import_ref
                for key in ("source", "import_ref", "name", "asset_id", "is_external",
                            "asset_type", *_LISTS):
                    if key not in new.model_fields_set:
                        data[key] = getattr(old, key)
                same_rate = (new.traded_at, new.currency) == (old.traded_at, old.currency)
                _insert(conn, Transaction.model_construct(
                    **data, tx_id=tx_id, profile_id=profile_id, created_at=old.created_at,
                    fx_rate=old.fx_rate if same_rate else None,
                    fx_date=old.fx_date if same_rate else None,
                    fx_pair=old.fx_pair if same_rate else None), tx_id)
                after[tx_id] = None
            for i, new in enumerate(add):
                symbol = _resolve_symbol(conn, profile_id, new.symbol)
                if new.kind == "split":  # whoever records it, a split counts once
                    new = new.model_copy(update={"import_ref": split_ref(symbol, new)})
                if new.import_ref and conn.execute(
                    "SELECT 1 FROM transactions WHERE profile_id = ? AND import_ref = ?",
                    (profile_id, new.import_ref),
                ).fetchone():
                    change.skipped.append(i)
                    continue
                data = new.model_dump() | {"symbol": symbol}
                tx_id = _insert(conn, Transaction.model_construct(
                    **data, tx_id=0, profile_id=profile_id, created_at=now,
                    fx_rate=None, fx_date=None, fx_pair=None))
                change.created_ids.append(tx_id)
                touched[data["symbol"]] = after[tx_id] = None
            for row in relist:
                conn.execute(
                    f"INSERT OR IGNORE INTO watchlist_entries (profile_id, {', '.join(_LISTED)}) "
                    f"VALUES (?, {', '.join('?' * len(_LISTED))})",
                    [profile_id, *(row[c] for c in _LISTED)])
            listed = {r["symbol"]: r for r in conn.execute(
                f"SELECT {', '.join(_LISTED)} FROM watchlist_entries WHERE profile_id = ?",
                (profile_id,)).fetchall()}
            for symbol in touched:
                _store_position(conn, profile_id, symbol)
            for symbol in unlist:
                if conn.execute(
                    "DELETE FROM watchlist_entries WHERE profile_id = ? AND symbol = ? AND entry_id "
                    "NOT IN (SELECT entry_id FROM holding_metadata)", (profile_id, symbol),
                ).rowcount and symbol in listed:
                    change.removed_entries.append(listed[symbol])
            change.new_entries = [r["symbol"] for r in conn.execute(
                "SELECT symbol FROM watchlist_entries WHERE profile_id = ?", (profile_id,)).fetchall()
                if r["symbol"] not in listed]
            change.before = list(before.values())
            change.after = [t for tx_id in after for t in _load(conn, profile_id, tx_id=tx_id)]
        change.symbols = list(touched)
        return change

    def remove_holding(self, symbol: str, profile_id: str = DEFAULT_PROFILE_ID) -> TransactionChange:
        """Forget that the asset was ever owned (not a sale)."""
        with get_connection() as conn:
            conn.execute(OPENING_BUYS_SQL)
        return self.apply(delete=[t.tx_id for t in self.list(profile_id, symbol)], unlist=[symbol],
                          profile_id=profile_id)

    def undo(self, change: TransactionChange, profile_id: str = DEFAULT_PROFILE_ID) -> TransactionChange:
        """Reverse one call. Raises TransactionError when later entries depend on it."""
        old = {t.tx_id for t in change.before}
        return self.apply(delete=[t.tx_id for t in change.after if t.tx_id not in old],
                          restore=change.before, unlist=change.new_entries,
                          relist=change.removed_entries, profile_id=profile_id)

    def buys_without_rate(
        self, profile_id: str, symbol: str, pair: str
    ) -> list[tuple[int, str | None]]:
        """(tx_id, when) of each buy that has no exchange rate for this pair."""
        with get_connection() as conn:
            return [(t.tx_id, t.traded_at) for t in _load(conn, profile_id, symbol=symbol)
                    if t.kind == "buy" and not (t.fx_rate and t.fx_pair == pair)]

    def save_rates(self, profile_id: str, symbol: str,
                   rates: Mapping[int, tuple[float, str]], pair: str) -> None:
        """Store purchase-date rates ({tx_id: (rate, day)}) and refresh the holding's."""
        with get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for tx_id, (rate, day) in rates.items():
                conn.execute(
                    "UPDATE transactions SET fx_rate = ?, fx_date = ?, fx_pair = ? WHERE tx_id = ?",
                    (rate, day, pair, tx_id))
            _store_position(conn, profile_id, symbol)
