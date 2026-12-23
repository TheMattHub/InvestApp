"""Everything the assistant and other AI code may use for trading.

It can ask for a trade, look at the answer, and pause trading. It cannot approve an order or change
the level, a limit or a lock, and nothing here ever will: see the design document. Answers never
contain amounts, because a cloud AI may read them.
"""

from typing import Any

from investapp.services.trading import experiment, practice
from investapp.services.trading.engine import TradingEngine
from investapp.services.trading.ledger import LedgerBroken

__all__ = ["automation_level", "due_reviews", "pause_trading", "portfolio_overview", "portfolios", "record_forecast",
           "request_trade", "save_review", "trade_status", "trading_status"]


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
    percent_of_cash: float | None = None,
    portfolio: str | None = None,
    ask_first: bool = False,
) -> dict[str, Any]:
    """Ask for a trade. Give exactly one size; `amount` is in the portfolio's currency.

    `portfolio` is an id from `portfolios()`; it may be left out when there is only one.
    `ask_first` makes the user confirm it at every level: for a request that was spoken, or made after reading
    text from outside. `symbol` is one exact catalog symbol. Repeating a request_id returns the first answer instead of
    trading twice. Returns {order_id, status, code, message}; status is refused, waiting (for the
    user), filled, failed or sending.
    """
    sizes = {"amount": amount, "quantity": quantity, "percent_of_position": percent_of_position,
             "percent_of_budget": percent_of_budget, "percent_of_cash": percent_of_cash}
    given = {k: v for k, v in sizes.items() if v is not None}
    return TradingEngine().request(request_id, symbol, side, reason, given, portfolio, ask_first)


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
    return {"level": c.level, "ready": bool(c.accounts) and not c.paused and c.level >= 2,
            "paused": c.paused, "account": "simulated" if c.accounts else "none"}


def portfolios() -> list[dict[str, str]]:
    """The portfolios the user lets the assistant trade in: id, name, goal, and who runs it."""
    try:
        return practice.names_for_ai(TradingEngine().controls().accounts)
    except (LedgerBroken, ValueError):
        return []


def portfolio_overview(portfolio: str) -> dict[str, Any] | None:
    """What one of those portfolios holds and how it does, in percentages only. The weights of a copy
    of the user's real holdings are personal: check `copy_of_real_holdings` before sending them on."""
    try:
        return practice.for_ai(TradingEngine(), portfolio)
    except (LedgerBroken, ValueError):
        return None


def record_forecast(portfolio: str, odds: dict[str, dict[str, Any]]) -> bool:
    """Write down, for every company of an experiment, the chance (1 to 99) that it does better than the
    average of the list: {symbol: {"chance", "reason"}}. It cannot be changed afterwards. False when no
    forecast is due or a company is missing; `forecast_until` in the overview tells when one is due."""
    try:
        if portfolio not in TradingEngine().controls().accounts:
            return False
        return experiment.record_forecast(portfolio, odds)
    except (LedgerBroken, ValueError):
        return False


def due_reviews() -> list[str]:
    """Portfolios that the user wants reviewed regularly and whose time has come."""
    try:
        return practice.due_for_review(TradingEngine())
    except (LedgerBroken, ValueError):
        return []


def save_review(portfolio: str, status: str, comment: str, detail: str, cost_usd: float,
                trades: list[dict[str, Any]], scheduled: bool) -> None:
    """Keep what the AI said about a portfolio, for the user to read."""
    practice.save_review(portfolio, status, comment, detail, cost_usd, trades, scheduled)


def pause_trading(reason: str) -> None:
    """Stop all trading at once. Only the user can start it again."""
    try:
        TradingEngine().pause("assistant", reason)
    except (LedgerBroken, ValueError):
        pass  # a damaged log has stopped trading already
