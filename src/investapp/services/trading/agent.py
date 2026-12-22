"""Everything the assistant and other AI code may use for trading.

It can ask for a trade, look at the answer, and pause trading. It cannot approve an order or change
the level, a limit or a lock, and nothing here ever will: see the design document. Answers never
contain amounts, because a cloud AI may read them.
"""

from typing import Any

from investapp.services.trading.engine import TradingEngine
from investapp.services.trading.ledger import LedgerBroken

__all__ = ["automation_level", "pause_trading", "request_trade", "trade_status", "trading_status"]


def request_trade(
    request_id: str,
    symbol: str,
    side: str,
    reason: str,
    *,
    amount: float | None = None,
    quantity: float | None = None,
    percent_of_position: float | None = None,
    percent_of_budget: float | None = None,
) -> dict[str, Any]:
    """Ask for a trade. Give exactly one size; `amount` is in the trading account's currency.

    `symbol` is one exact catalog symbol. Repeating a request_id returns the first answer instead of
    trading twice. Returns {order_id, status, code, message}; status is refused, waiting (for the
    user), filled, failed or sending.
    """
    sizes = {"amount": amount, "quantity": quantity, "percent_of_position": percent_of_position,
             "percent_of_budget": percent_of_budget}
    given = {k: v for k, v in sizes.items() if v is not None}
    return TradingEngine().request(request_id, symbol, side, reason, given)


def trade_status(order_id: str) -> dict[str, Any] | None:
    """Status of an earlier request, or None when there is no such order."""
    try:
        return TradingEngine().order(order_id)
    except LookupError:
        return None


def automation_level() -> int:
    """1 advice only, 2 ask first, 3 records at once, 4 small trades automatic, 5 full automatic.
    1 when the level cannot be read."""
    try:
        return TradingEngine().controls().level
    except (LedgerBroken, ValueError):
        return 1


def trading_status() -> dict[str, Any]:
    """What the assistant may know about trading right now, without amounts."""
    try:
        c = TradingEngine().controls()
    except (LedgerBroken, ValueError):
        return {"level": 1, "ready": False, "paused": True, "account": "none"}
    return {"level": c.level, "ready": bool(c.account_id) and not c.paused and c.level >= 2,
            "paused": c.paused, "account": "simulated" if c.account_id else "none"}


def pause_trading(reason: str) -> None:
    """Stop all trading at once. Only the user can start it again."""
    try:
        TradingEngine().pause("assistant", reason)
    except (LedgerBroken, ValueError):
        pass  # a damaged log has stopped trading already
