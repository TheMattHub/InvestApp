"""The broker interface and its only implementation, a simulated broker.

A real broker would implement `Broker` with `is_live = True`, which the checkpoint refuses. The
contract that matters: `place` is safe to repeat for one order_id, never fills after `valid_until`,
raises BrokerRejected only when the order certainly did not go through, and `find` tells afterwards
what happened.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from investapp.services.trading.ledger import exclusive, now_iso
from investapp.storage import get_connection

_EPS = 1e-6


class BrokerRejected(RuntimeError):
    """The broker did not carry out the order."""


@dataclass(frozen=True)
class BrokerOrder:
    order_id: str
    account_id: str
    symbol: str
    side: str
    quantity: float
    price: float  # checked price, in the account's currency
    limit_price: float
    valid_until: datetime


@dataclass(frozen=True)
class Fill:
    order_id: str
    quantity: float
    price: float
    value: float
    fee: float


@dataclass
class Account:
    cash: float
    positions: dict[str, float] = field(default_factory=dict)


class Broker(Protocol):
    is_live: bool
    fractional: bool
    takes_orders: bool  # False for a read-only connection or an account known only from files
    allows_automation: bool  # some brokers offer an order API but forbid trading without a person

    def fee(self, value: float) -> float: ...
    def currency(self, account_id: str) -> str: ...
    def account(self, account_id: str) -> Account: ...
    def place(self, order: BrokerOrder) -> Fill: ...
    def find(self, order_id: str) -> Fill | None: ...


class SimulatedBroker:
    """Fills at once, slightly worse than the checked price, with a fee. Never lends or sells short."""

    is_live = False
    fractional = takes_orders = allows_automation = True
    _FEE_RATE, _MIN_FEE, _SLIPPAGE = 0.001, 1.0, 0.0005

    def fee(self, value: float) -> float:
        return round(max(self._MIN_FEE, value * self._FEE_RATE), 2)

    @staticmethod
    def open_account(conn: sqlite3.Connection, account_id: str, currency: str, cash: float,
                     positions: dict[str, float]) -> None:
        conn.execute("INSERT INTO sim_accounts (account_id, created_at, currency, cash) VALUES (?, ?, ?, ?)",
                     (account_id, now_iso(), currency, cash))
        conn.executemany("INSERT INTO sim_positions (account_id, symbol, quantity) VALUES (?, ?, ?)",
                         [(account_id, s, q) for s, q in positions.items() if q > 0])

    def currency(self, account_id: str) -> str:
        with get_connection() as conn:
            row = conn.execute("SELECT currency FROM sim_accounts WHERE account_id = ?", (account_id,)).fetchone()
        if row is None:
            raise LookupError("no such simulated account")
        return row["currency"]

    def account(self, account_id: str) -> Account:
        with get_connection() as conn:
            row = conn.execute("SELECT cash FROM sim_accounts WHERE account_id = ?", (account_id,)).fetchone()
            if row is None:
                raise LookupError("no such simulated account")
            positions = conn.execute(
                "SELECT symbol, quantity FROM sim_positions WHERE account_id = ? AND quantity > 0", (account_id,)
            ).fetchall()
        return Account(row["cash"], {p["symbol"]: p["quantity"] for p in positions})

    def find(self, order_id: str) -> Fill | None:
        with get_connection() as conn:
            return self._fill(conn, order_id)

    @staticmethod
    def _fill(conn, order_id: str) -> Fill | None:
        r = conn.execute("SELECT * FROM sim_fills WHERE order_id = ?", (order_id,)).fetchone()
        return Fill(order_id, r["quantity"], r["price"], r["value"], r["fee"]) if r else None

    def place(self, order: BrokerOrder) -> Fill:
        buy = order.side == "buy"
        with exclusive() as conn:
            if done := self._fill(conn, order.order_id):
                return done
            if datetime.now(UTC) > order.valid_until:
                raise BrokerRejected("The order arrived too late.")
            price = order.price * (1 + self._SLIPPAGE if buy else 1 - self._SLIPPAGE)
            if (price > order.limit_price) if buy else (price < order.limit_price):
                raise BrokerRejected("The price moved past the order's limit.")
            value = order.quantity * price
            fee = self.fee(value)
            cash = conn.execute("SELECT cash FROM sim_accounts WHERE account_id = ?", (order.account_id,)).fetchone()
            row = conn.execute("SELECT quantity FROM sim_positions WHERE account_id = ? AND symbol = ?",
                               (order.account_id, order.symbol)).fetchone()
            held = row["quantity"] if row else 0.0
            if cash is None:
                raise BrokerRejected("There is no such account.")
            new_cash = cash["cash"] - value - fee if buy else cash["cash"] + value - fee
            new_held = held + order.quantity if buy else held - order.quantity
            if new_cash < 0:
                raise BrokerRejected("There is not enough cash.")
            if new_held < -_EPS:
                raise BrokerRejected("There are not enough shares.")
            conn.execute("UPDATE sim_accounts SET cash = ? WHERE account_id = ?", (new_cash, order.account_id))
            conn.execute(
                "INSERT INTO sim_positions (account_id, symbol, quantity) VALUES (?, ?, ?) "
                "ON CONFLICT(account_id, symbol) DO UPDATE SET quantity = excluded.quantity",
                (order.account_id, order.symbol, new_held if new_held > _EPS else 0.0))
            conn.execute(
                "INSERT INTO sim_fills (order_id, account_id, filled_at, symbol, side, quantity, price, value, fee) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (order.order_id, order.account_id, now_iso(), order.symbol, order.side, order.quantity, price, value, fee))
            return Fill(order.order_id, order.quantity, price, value, fee)
