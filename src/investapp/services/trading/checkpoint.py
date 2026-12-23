"""The rules every order passes. Pure: no network, no database, no clock of its own.

`check` ends in exactly one of three ways: refuse, ask the user, or send. Sending is reached only by
passing every rule, so a new or unexpected case ends in a refusal or a question.
"""

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Side = Literal["buy", "sell"]
SIZE_KINDS = ("amount", "quantity", "percent_of_position", "percent_of_budget", "percent_of_cash")
LOCKABLE_TYPES = ("stock", "etf", "bond", "fund")
_TRADABLE_TYPES = {"stock", "etf"}  # needs a listing; a mutual fund has none

MAX_QUOTE_AGE = timedelta(minutes=30)  # free European quotes run about 15 minutes late
MAX_REVIEW_QUOTE_AGE = timedelta(days=5)  # over a weekend and holidays, for requests that wait
ASK_PRICE_GAP = 0.10
MAX_PRICE_GAP = 0.50
LIMIT_MARGIN = 0.005
REPEAT_WINDOW = timedelta(minutes=10)
REVERSE_WINDOW = timedelta(hours=24)
MAX_WAITING = 10
UNCLEAR_AFTER = timedelta(minutes=2)
_EPS = 1e-6

# "Ultrashort bond" and "Short duration" funds are ordinary, so "short" alone does not count.
_LEVERAGED = re.compile(
    r"(?<![\w.])-?[2-9](\.\d)?x\b|\bx[2-9]\b|\bleveraged?\b|\binverse\b|\bultrapro\b|\bdaily (short|long)\b"
    r"|\b(short|bear|bull)\b.*\bdaily\b|\bdaily\b.*\b(short|bear|bull)\b|\bultra(short)? (s&p|qqq|dow|russell)",
    re.IGNORECASE,
)


class Lock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["asset", "type"]
    key: str = Field(min_length=1, max_length=60)
    name: str = ""
    isin: str = ""


class Controls(BaseModel):
    """What the user allows the AI. Money is in `currency`. The limits hold for each account separately."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    level: int = Field(default=2, ge=1, le=5)
    paused: bool = False
    pause_reason: str = ""
    accounts: list[str] = Field(default_factory=list)  # where the AI may trade
    currency: str = ""
    budget: float = Field(default=0, ge=0)
    small_trade: float = Field(default=0, ge=0)  # level 4
    max_trade: float = Field(default=0, ge=0)  # level 5
    max_asset: float = Field(default=0, ge=0)
    max_day_value: float = Field(default=0, ge=0)
    max_day_trades: int = Field(default=0, ge=0)
    max_day_loss: float = Field(default=0, ge=0)
    max_total_loss: float = Field(default=0, ge=0)
    locked_cash: float = Field(default=0, ge=0)
    locks: list[Lock] = Field(default_factory=list)


@dataclass(frozen=True)
class Asset:
    symbol: str
    name: str
    isin: str
    types: frozenset[str]
    currency: str
    listed: bool  # in the active list and confirmed by a real quote
    dead: bool = False  # found to have no quotes
    not_sold: bool = False  # the user's brokers may not sell it to them


@dataclass(frozen=True)
class Price:
    price: float
    currency: str
    quoted_at: datetime


@dataclass
class Pocket:
    """Shares that automation bought with the budget."""

    quantity: float = 0.0
    cost: float = 0.0


@dataclass
class Book:
    """What automation has done so far in one account, replayed from the log."""

    pockets: dict[str, Pocket] = field(default_factory=dict)
    realised: float = 0.0
    day_trades: int = 0
    day_value: float = 0.0
    last: dict[tuple[str, str], datetime] = field(default_factory=dict)
    day_start: float | None = None  # result at the start of today's loss count
    loss_from: float = 0.0  # result at which the total loss count starts

    @property
    def tied_up(self) -> float:
        return sum(p.cost for p in self.pockets.values())

    def budget_left(self, budget: float) -> float:
        return budget - self.tied_up + min(0.0, self.realised)

    def result(self, values: dict[str, float]) -> float | None:
        """Profit or loss so far; None while a price is missing. `values`: worth of one share."""
        if any(symbol not in values for symbol in self.pockets):
            return None
        return self.realised + sum(
            p.quantity * values[s] - p.cost for s, p in self.pockets.items()
        )


def build_book(events: list[dict[str, Any]], account_id: str, now: datetime) -> Book:
    book = Book()
    today = now.date().isoformat()
    for event in events:
        data = event["data"]
        if data.get("account_id") != account_id:
            continue
        if event["kind"] == "day":
            if event["created_at"][:10] == today:
                book.day_start = data["result"]
            if data.get("restart"):
                book.loss_from = data["result"]
        if event["kind"] == "payout" and data["pocket_quantity"] > 0:
            book.realised += data["pocket_quantity"] * data["per_share"]
            if data["ratio"] != 1:
                pocket = book.pockets.setdefault(data["symbol"], Pocket())
                pocket.quantity = max(0.0, pocket.quantity + data["pocket_quantity"] * (data["ratio"] - 1))
        if event["kind"] != "filled":
            continue
        symbol, side = data["symbol"], data["side"]
        book.last[(symbol, side)] = datetime.fromisoformat(event["created_at"])
        if data["automatic"] and event["created_at"][:10] == today:
            book.day_trades += 1
            book.day_value += data["value"]
        moved = data["pocket_quantity"]
        if moved <= 0:
            continue
        pocket = book.pockets.setdefault(symbol, Pocket())
        part = moved / data["quantity"]
        if side == "buy":
            pocket.quantity += moved
            pocket.cost += (data["value"] + data["fee"]) * part
        else:
            cost = pocket.cost * min(1.0, moved / pocket.quantity) if pocket.quantity else 0.0
            book.realised += (data["value"] - data["fee"]) * part - cost
            pocket.quantity -= moved
            pocket.cost -= cost
            if pocket.quantity <= _EPS:
                del book.pockets[symbol]
    return book


@dataclass(frozen=True)
class OpenOrder:
    symbol: str
    side: str
    status: str
    automatic: bool
    quantity: float
    value: float
    fee: float
    pocket_quantity: float
    updated_at: datetime


@dataclass
class Inputs:
    now: datetime
    account_id: str  # empty when the AI has no account to trade in
    controls: Controls
    book: Book
    broker_is_live: bool
    fractional: bool
    side: str
    size_kind: str
    size: float
    asset: Asset | None
    price: Price | None
    last_close: float | None
    rate: float | None  # price currency -> controls.currency
    cash: float
    held: float
    result: float | None  # automation's profit or loss, None when unknown
    fee_for: Any  # value -> fee
    open_orders: list[OpenOrder] = field(default_factory=list)
    approved: bool = False
    takes_orders: bool = True
    allows_automation: bool = True
    ask_first: bool = False  # the caller wants the user's yes, whatever the level
    outside_list: bool = False  # the portfolio trades a fixed list of companies and this is not one
    ended: bool = False  # an experiment whose last day has come


@dataclass
class Decision:
    outcome: Literal["refuse", "ask", "send"]
    code: str
    asks: list[str] = field(default_factory=list)
    quantity: float = 0.0
    value: float = 0.0
    fee: float = 0.0
    pocket_quantity: float = 0.0

    @property
    def message(self) -> str:
        if self.outcome == "ask":
            return "Waiting for the user: " + "; ".join(MESSAGES[c].rstrip(".") for c in self.asks) + "."
        return MESSAGES[self.code]


# Read by the AI, so never with an amount in it.
MESSAGES = {
    "ok": "Passed every rule.",
    "advice_only": "The user allows advice only, so no trade can be requested.",
    "paused": "Trading is paused. Only the user can resume it.",
    "loss_cap": "A loss cap was reached, so trading is now paused. Only the user can resume it.",
    "not_set_up": "The user has not given the assistant a portfolio to trade in yet.",
    "which_portfolio": "There are several portfolios. Say which one.",
    "no_such_portfolio": "The user has not given the assistant this portfolio.",
    "log_broken": "The trading log failed its check, so trading is stopped.",
    "live_not_allowed": "Only pretend money may be traded.",
    "no_orders": "This account can only be read, not traded.",
    "order_unclear": "An earlier order has no clear result yet, so no new order can go out.",
    "check_failed": "The order could not be checked, so it was refused.",
    "bad_request": "The request is not valid.",
    "request_id_reused": "This request id was already used for a different order.",
    "too_many_requests": "Too many requests in the last hour.",
    "too_many_waiting": "Too many requests are already waiting for the user.",
    "unknown_asset": "No tradable asset has exactly this symbol.",
    "asset_not_allowed": "This kind of asset cannot be traded here.",
    "leveraged": "Leveraged and inverse products cannot be traded here.",
    "locked": "The user has locked this asset.",
    "not_sold": "The user's brokers may not sell this asset to them.",
    "no_price": "There is no usable price right now.",
    "old_price": "The price is too old. The market is probably closed.",
    "odd_price": "The price does not fit the last known close, so it is not trusted.",
    "no_rate": "There is no current exchange rate for this asset.",
    "too_small": "The order is too small.",
    "not_on_list": "This portfolio trades only the companies on its list.",
    "ended": "This experiment has ended.",
    "not_enough_shares": "The account does not hold that many free shares.",
    "not_enough_cash": "There is not enough free cash.",
    "repeat": "The same trade was made or requested a few minutes ago.",
    # Reasons to ask the user.
    "asked_to_ask": "this request needs a yes at every level.",
    "level_asks": "every trade is confirmed at this level.",
    "broker_asks": "this broker does not allow trades without a person.",
    "market_closed": "the market is probably closed.",
    "price_jump": "the price moved a lot since the last close.",
    "no_reference": "there is no recent close to compare the price with.",
    "own_shares": "these shares were not bought by automatic trading.",
    "large": "the trade is larger than the size that may run by itself.",
    "over_budget": "the trade does not fit in the trading budget.",
    "asset_limit": "too much of the budget would be in one asset.",
    "day_limit": "today's limit for automatic trades is reached.",
    "reversal": "it reverses a trade made within the last day.",
    "result_unknown": "the current result of automatic trading cannot be calculated.",
}


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def is_locked(asset: Asset, locks: list[Lock]) -> bool:
    for lock in locks:
        if lock.kind == "type":
            if lock.key in asset.types:
                return True
        elif (
            _key(lock.key) == _key(asset.symbol)
            or (lock.isin and lock.isin == asset.isin)
            or (lock.name and _key(lock.name) == _key(asset.name))
        ):
            return True
    return False


def loss_reached(controls: Controls, book: Book, result: float | None) -> bool:
    if result is None:
        return False
    total = book.loss_from - result
    today = (book.day_start if book.day_start is not None else result) - result
    return (
        (controls.max_total_loss > 0 and total >= controls.max_total_loss - _EPS)
        or (controls.max_day_loss > 0 and today >= controls.max_day_loss - _EPS)
    )


def _refuse(code: str) -> Decision:
    return Decision("refuse", code)


def _valid_request(i: Inputs) -> bool:
    return (
        i.side in ("buy", "sell") and i.size_kind in SIZE_KINDS and math.isfinite(i.size) and i.size > 0
        and not (i.size_kind.startswith("percent") and i.size > 100)
    )


def _price(i: Inputs) -> tuple[str, list[str]]:
    """(why the price cannot be used, or empty; what is doubtful about it)."""
    asks: list[str] = []
    if i.price is None or not math.isfinite(i.price.price) or i.price.price <= 0:
        return "no_price", asks
    if i.asset.currency and i.price.currency != i.asset.currency:
        return "odd_price", asks  # a pence/pound or dollar/euro mix-up is a large error
    age = i.now - i.price.quoted_at
    if age < -timedelta(minutes=5) or age > MAX_REVIEW_QUOTE_AGE:
        return "old_price", asks
    if age > MAX_QUOTE_AGE:
        asks.append("market_closed")
    if i.last_close is None or i.last_close <= 0:
        asks.append("no_reference")
    else:
        gap = abs(i.price.price / i.last_close - 1)
        if gap > MAX_PRICE_GAP:
            return "odd_price", asks
        if gap > ASK_PRICE_GAP:
            asks.append("price_jump")
    if i.rate is None or not math.isfinite(i.rate) or i.rate <= 0:
        return "no_rate", asks
    return "", asks


def _busy_shares(sending: list[OpenOrder], symbol: str) -> float:
    return sum(o.quantity for o in sending if o.side == "sell" and o.symbol == symbol)


def _size(i: Inputs, cash: float, sending: list[OpenOrder]) -> tuple[str, float, float, float]:
    """(why the size is not possible, or empty; quantity, value, fee). `cash` is what may be spent;
    orders that are on their way come off it, and off the shares."""
    busy_cash = sum(o.value * (1 + LIMIT_MARGIN) + o.fee for o in sending if o.side == "buy")
    free_cash = max(0.0, cash - busy_cash)
    unit = i.price.price * i.rate
    if i.size_kind == "quantity":
        quantity = i.size
    elif i.size_kind == "percent_of_position":
        quantity = i.held * i.size / 100
    elif i.size_kind == "percent_of_budget":
        quantity = i.controls.budget * i.size / 100 / unit
    elif i.size_kind == "percent_of_cash":
        gross = free_cash * i.size / 100
        quantity = max(0.0, gross - i.fee_for(gross)) / (1 + LIMIT_MARGIN) / unit  # "all of it" must fit
    else:
        quantity = i.size / unit
    step = 10_000 if i.fractional else 1
    quantity = math.floor(quantity * step + _EPS) / step
    value = quantity * unit
    if quantity <= 0 or value < 1:
        return "too_small", 0.0, 0.0, 0.0
    fee = i.fee_for(value)
    if i.side == "sell":
        if quantity > i.held - _busy_shares(sending, i.asset.symbol) + _EPS:
            return "not_enough_shares", 0.0, 0.0, 0.0
    elif value * (1 + LIMIT_MARGIN) + fee > free_cash + _EPS:
        return "not_enough_cash", 0.0, 0.0, 0.0
    return "", quantity, value, fee


def check(i: Inputs) -> Decision:
    c = i.controls
    if i.broker_is_live:
        return _refuse("live_not_allowed")
    if not i.takes_orders:
        return _refuse("no_orders")
    if c.paused:
        return _refuse("paused")
    if c.level < 2:
        return _refuse("advice_only")
    if i.account_id not in c.accounts or not c.currency:
        return _refuse("not_set_up")
    if i.ended:
        return _refuse("ended")
    if loss_reached(c, i.book, i.result):
        return _refuse("loss_cap")
    sending = [o for o in i.open_orders if o.status == "sending"]
    if any(i.now - o.updated_at > UNCLEAR_AFTER for o in sending):
        return _refuse("order_unclear")

    # The asset
    if not _valid_request(i):
        return _refuse("bad_request")
    asset = i.asset
    if i.outside_list:
        return _refuse("not_on_list")
    if asset is None or not asset.listed:
        return _refuse("unknown_asset")
    if not asset.types & _TRADABLE_TYPES:
        return _refuse("asset_not_allowed")
    if _LEVERAGED.search(asset.name):
        return _refuse("leveraged")
    if is_locked(asset, c.locks):
        return _refuse("locked")
    if asset.not_sold and i.side == "buy":
        return _refuse("not_sold")

    # The price and the size
    code, asks = _price(i)
    if code:
        return _refuse(code)
    if i.approved and "market_closed" in asks:
        return _refuse("old_price")
    code, quantity, value, fee = _size(i, i.cash - c.locked_cash, sending)
    if code:
        return _refuse(code)

    busy_shares = _busy_shares(sending, asset.symbol)
    pocket = i.book.pockets.get(asset.symbol, Pocket())
    busy_pocket = sum(o.pocket_quantity for o in sending if o.side == "sell" and o.symbol == asset.symbol)
    pocket_free = max(0.0, pocket.quantity - busy_pocket)
    own = max(0.0, i.held - busy_shares - pocket_free)

    def decision(outcome: str, code: str) -> Decision:
        if outcome == "send" and not i.approved:
            moved = quantity
        else:  # a trade the user approved takes the user's own shares first
            moved = max(0.0, quantity - own) if i.side == "sell" else 0.0
        return Decision(outcome, code, asks, quantity, value, fee, min(moved, quantity))

    if i.approved:
        return decision("send", "ok")

    # Rules that only concern requests nobody has approved yet
    waiting = [o for o in i.open_orders if o.status == "waiting"]
    same = i.book.last.get((asset.symbol, i.side))
    if (same and i.now - same < REPEAT_WINDOW) or any(
        o.symbol == asset.symbol and o.side == i.side for o in i.open_orders
    ):
        return _refuse("repeat")

    if i.ask_first:
        asks.append("asked_to_ask")
    if c.level < 4:
        asks.append("level_asks")
    elif not i.allows_automation:
        asks.append("broker_asks")
    else:
        opposite = i.book.last.get((asset.symbol, "sell" if i.side == "buy" else "buy"))
        if opposite and i.now - opposite < REVERSE_WINDOW:
            asks.append("reversal")
        if value > (c.small_trade if c.level == 4 else c.max_trade) + _EPS:
            asks.append("large")
        busy = [o for o in sending if o.automatic]
        if (
            i.book.day_trades + len(busy) + 1 > c.max_day_trades
            or i.book.day_value + sum(o.value for o in busy) + value > c.max_day_value + _EPS
        ):
            asks.append("day_limit")
        if i.result is None:
            asks.append("result_unknown")
        if i.side == "sell":
            if quantity > pocket_free + _EPS:
                asks.append("own_shares")
        else:
            cost = value * (1 + LIMIT_MARGIN) + fee
            buys = [o for o in busy if o.side == "buy"]
            planned = sum(o.value * (1 + LIMIT_MARGIN) + o.fee for o in buys)
            if cost > i.book.budget_left(c.budget) - planned + _EPS:
                asks.append("over_budget")
            if pocket.cost + cost > c.max_asset + _EPS:  # a second buy of it cannot be on its way
                asks.append("asset_limit")

    if not asks:
        return decision("send", "ok")
    if len(waiting) >= MAX_WAITING:
        return _refuse("too_many_waiting")
    return decision("ask", asks[0])


def check_by_hand(i: Inputs) -> Decision:
    """The user's own trade with pretend money. Level, limits, locks and the pause bind the AI only;
    what must still be right is the asset, the price, the cash and the shares. A doubtful price does
    not stop it, but is listed in `asks` for the user to see before confirming."""
    if i.broker_is_live:
        return _refuse("live_not_allowed")
    if i.ended:
        return _refuse("ended")
    sending = [o for o in i.open_orders if o.status == "sending"]
    if any(i.now - o.updated_at > UNCLEAR_AFTER for o in sending):
        return _refuse("order_unclear")
    if not _valid_request(i) or i.size_kind == "percent_of_budget":
        return _refuse("bad_request")
    if i.outside_list:
        return _refuse("not_on_list")
    if i.asset is None or i.asset.dead:
        return _refuse("unknown_asset")
    code, asks = _price(i)
    if code:
        return _refuse(code)
    code, quantity, value, fee = _size(i, i.cash, sending)
    if code:
        return _refuse(code)
    if i.asset.not_sold and i.side == "buy":
        asks.append("not_sold")
    moved = 0.0
    if i.side == "sell":  # the user's own shares go first, then those automation bought
        pocket = i.book.pockets.get(i.asset.symbol, Pocket())
        moved = max(0.0, quantity - max(0.0, i.held - pocket.quantity))
    return Decision("send", "ok", asks, quantity, value, fee, min(moved, quantity))
