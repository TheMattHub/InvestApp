"""Dividends and share splits in practice portfolios.

Each becomes one entry of kind `payout` in the trading log, with the shares held when the exchange
opened that day, so replaying the log gives the same portfolio. An entry may come days late, when the
computer was off: what was held is worked out from the times of the trades, not of the entries.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

_EPS = 1e-6
_SAME = {"split": 10, "dividend": 3}  # days Yahoo may later move the date of one it gave before


@dataclass(frozen=True)
class Payout:
    symbol: str
    kind: Literal["split", "dividend"]
    at: datetime  # opening of the first session with the new shares, or without the dividend
    day: str
    amount: float  # new shares for each old one, or money per share
    currency: str = ""


def happened_at(event: dict[str, Any]) -> datetime:
    """When it counts: a trade at the time of its price, since a price from before the opening is still
    one for the old shares."""
    data = event["data"]
    return datetime.fromisoformat(data["at"] if event["kind"] == "payout" else data.get("priced_at") or event["created_at"])


def timeline(events: list[dict[str, Any]], account_id: str) -> list[dict[str, Any]]:
    """The account's trades and payouts in the order in which they count."""
    mine = [e for e in events if e["kind"] in ("filled", "payout") and e["data"]["account_id"] == account_id]
    return sorted(mine, key=lambda e: (happened_at(e), e["kind"] == "filled"))


def is_known(events: list[dict[str, Any]], account_id: str, p: Payout) -> bool:
    day = date.fromisoformat(p.day)
    return any(
        e["kind"] == "payout" and e["data"]["account_id"] == account_id and e["data"]["symbol"] == p.symbol
        and e["data"]["payout"] == p.kind and abs((date.fromisoformat(e["data"]["day"]) - day).days) <= _SAME[p.kind]
        for e in events)


def held_at(events: list[dict[str, Any]], account_id: str, symbol: str, at: datetime,
            start: float) -> tuple[float, float]:
    """(shares held just before that moment, how many of them automation bought with its budget)."""
    quantity, pocket = start, 0.0
    for e in timeline(events, account_id):
        d = e["data"]
        if happened_at(e) >= at:
            break
        if d["symbol"] != symbol:
            continue
        if e["kind"] == "filled":
            sign = 1 if d["side"] == "buy" else -1
            quantity += sign * d["quantity"]
            pocket += sign * d["pocket_quantity"]
        elif d["payout"] == "split":
            quantity *= d["ratio"]
            pocket *= d["ratio"]
    quantity = max(0.0, quantity)
    return quantity, min(max(0.0, pocket), quantity)


def entry(account_id: str, p: Payout, quantity: float, pocket: float, rate: float) -> dict[str, Any] | None:
    """What goes in the log, in the account's currency; None when nothing was held."""
    if quantity <= _EPS:
        return None
    split = p.kind == "split"
    return {"account_id": account_id, "symbol": p.symbol, "payout": p.kind, "day": p.day, "at": p.at.isoformat(),
            "quantity": quantity, "pocket_quantity": pocket, "ratio": p.amount if split else 1.0,
            "per_share": 0.0 if split else p.amount * rate}


def book(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """Change the simulated broker's own record, as a broker does by itself."""
    conn.execute("UPDATE sim_positions SET quantity = MAX(0, quantity + ?) WHERE account_id = ? AND symbol = ?",
                 (data["quantity"] * (data["ratio"] - 1), data["account_id"], data["symbol"]))
    conn.execute("UPDATE sim_accounts SET cash = cash + ? WHERE account_id = ?",
                 (data["quantity"] * data["per_share"], data["account_id"]))
