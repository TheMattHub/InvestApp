"""The life of an order: request, checkpoint, approval, broker, log. Also the loss check and recovery.

`request` and `check_now` may run on their own. `approve`, `decline` and `trade_by_hand` are for the
signed-in user, through the trading router.
"""

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from investapp.services.platforms import not_sold_to
from investapp.services.portfolio import _catalog_by_symbol
from investapp.services.trading import controls as user_controls
from investapp.services.trading import experiment, ledger, payouts
from investapp.services.trading.broker import (
    Account,
    Broker,
    BrokerOrder,
    BrokerRejected,
    Fill,
    SimulatedBroker,
)
from investapp.services.trading.checkpoint import (
    LIMIT_MARGIN,
    MESSAGES,
    Asset,
    Book,
    Controls,
    Decision,
    Inputs,
    Lock,
    OpenOrder,
    Price,
    build_book,
    check,
    check_by_hand,
    loss_reached,
)
from investapp.services.trading.prices import Market
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, get_connection

logger = logging.getLogger(__name__)

WAIT_HOURS = 24
_JUMP = 0.2  # a change since the last close that may be a share split
_MOVED = 0.02  # an approved price may differ this much from the reviewed one
_SEND_SECONDS = 60
_GIVE_UP = timedelta(minutes=10)
_MAX_REQUESTS_PER_HOUR = 60
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]+")
SIZE_LIMIT = 1e12


class ApprovalError(ValueError):
    """The order was not sent; the text is for the user."""


@dataclass
class _Snapshot:
    """What was looked up outside the database transaction."""

    seq: int
    account_id: str = ""  # empty when the AI may not trade there
    asset: Asset | None = None
    account: Account | None = None
    quotes: dict[str, Price] = field(default_factory=dict)
    rates: dict[str, float] = field(default_factory=dict)
    last_close: float | None = None
    terms: experiment.Terms = field(default_factory=lambda: experiment.Terms())


def _now() -> datetime:
    return datetime.now(UTC)


def _clean(text: str, limit: int) -> str:
    return _CONTROL_CHARS.sub(" ", str(text)).strip()[:limit]


def _fingerprint(order_id: str, review: dict[str, Any]) -> str:
    shown = [order_id, *(review[k] for k in ("symbol", "side", "quantity", "price", "value"))]
    return hashlib.sha256(json.dumps(shown).encode()).hexdigest()[:32]


class TradingEngine:
    def __init__(self, repo: AppRepository | None = None, broker: Broker | None = None,
                 market: Market | None = None) -> None:
        self._repo = repo or AppRepository()
        self._broker = broker or SimulatedBroker()
        self._market = market or Market(self._repo)

    # ── Reading ───────────────────────────────────────────────────────

    def _read(self, account_id: str) -> tuple[list[dict[str, Any]], Controls, Book]:
        with get_connection() as conn:
            events = ledger.read(conn)
        return events, user_controls.current(events), build_book(events, account_id, _now())

    def controls(self) -> Controls:
        return self._read("")[1]

    def _asset(self, symbol: str, on_list: bool = False) -> Asset | None:
        """`on_list`: the user put it on an experiment's list, so it need not be in the active list."""
        row = self._repo.get_catalog_entry(symbol)
        if row is None:
            return None
        types = {*row["asset_type"].split("|"), *json.loads(row["asset_categories_json"] or "[]")}
        currency = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}.get(
            row["price_currency"] or "", (row["price_currency"] or "").upper())
        saved = self._repo.get_profile(DEFAULT_PROFILE_ID)
        categories = json.loads(row["asset_categories_json"] or "[]") or [row["asset_type"]]
        return Asset(
            symbol=row["symbol"], name=row["name"], isin=row["isin"] or "",
            types=frozenset(t.strip().lower() for t in types if t.strip()), currency=currency,
            listed=(on_list or bool(row["active"])) and row["data_quality"] == "verified", dead=row["data_quality"] == "dead",
            not_sold=saved is not None and not_sold_to(saved[0], row["symbol"], row["isin"], categories),
        )

    def _gather(self, account_id: str, symbol: str | None) -> _Snapshot:
        events, _, book = self._read(account_id)
        snap = _Snapshot(seq=len(events), account_id=account_id)
        if not account_id:
            return snap
        currency = self._broker.currency(account_id)
        snap.terms = experiment.terms(account_id)
        snap.asset = self._asset(symbol, symbol in snap.terms.companies) if symbol else None
        snap.account = self._broker.account(account_id)
        wanted = set(book.pockets) | ({snap.asset.symbol} if snap.asset else set())
        snap.quotes = self._market.quotes(wanted)
        snap.rates = self._market.rates(currency, {q.currency for q in snap.quotes.values()})
        today = _now().date()
        if any((last := self._market.last_close(s, today)) and abs(q.price / last - 1) > _JUMP
               for s, q in snap.quotes.items() if s in book.pockets) and self.settle_payouts(account_id, force=True):
            return self._gather(account_id, symbol)  # a split, not a loss
        if snap.asset:
            snap.last_close = self._market.last_close(snap.asset.symbol, _now().date())
        return snap

    @staticmethod
    def _result(book: Book, snap: _Snapshot) -> float | None:
        return book.result({
            s: q.price * snap.rates[q.currency] for s, q in snap.quotes.items() if q.currency in snap.rates
        })

    # ── Deciding, inside an exclusive transaction ─────────────────────

    def _decide(self, conn: sqlite3.Connection, snap: _Snapshot, side: str, size_kind: str, size: float,
                approved: bool, order_id: str = "", by_hand: bool = False,
                ask_first: bool = False) -> Decision:
        events = ledger.read(conn)
        controls = user_controls.current(events)
        now = _now()
        book = build_book(events, snap.account_id, now)
        result = self._result(book, snap)
        if not by_hand and snap.account_id in controls.accounts and result is not None and book.day_start is None:
            ledger.append(conn, "day", "guard", {"account_id": snap.account_id, "result": result})
            book.day_start = result
        price = snap.quotes.get(snap.asset.symbol) if snap.asset else None
        account = snap.account or Account(0.0)
        rows = conn.execute(
            "SELECT * FROM trading_orders WHERE status IN ('waiting', 'sending') AND account_id = ? AND order_id != ?",
            (snap.account_id, order_id),
        ).fetchall()
        open_orders = []
        for row in rows:
            r = json.loads(row["review_json"])
            open_orders.append(OpenOrder(
                row["symbol"], row["side"], row["status"], bool(row["automatic"]), r["quantity"], r["value"],
                r["fee"], r["pocket_quantity"], datetime.fromisoformat(row["updated_at"])))
        decision = (check_by_hand if by_hand else check)(Inputs(
            now=now, account_id=snap.account_id, controls=controls, book=book, broker_is_live=self._broker.is_live,
            fractional=self._broker.fractional, side=side, size_kind=size_kind, size=size, asset=snap.asset,
            price=price, last_close=snap.last_close, rate=snap.rates.get(price.currency) if price else None,
            cash=account.cash, held=account.positions.get(snap.asset.symbol, 0.0) if snap.asset else 0.0,
            result=result, fee_for=self._broker.fee, open_orders=open_orders, approved=approved,
            takes_orders=self._broker.takes_orders, allows_automation=self._broker.allows_automation,
            ask_first=ask_first, ended=snap.terms.ended,
            outside_list=bool(snap.terms.companies and snap.asset and snap.asset.symbol not in snap.terms.companies),
        ))
        if decision.code == "loss_cap":
            self._pause_for_loss(conn, controls)
        return decision

    def _pause_for_loss(self, conn: sqlite3.Connection, controls: Controls) -> None:
        user_controls.pause(conn, controls, "guard", "A loss cap was reached.")

    def _review(self, snap: _Snapshot, d: Decision, side: str, symbol: str,
                size: dict[str, float]) -> dict[str, Any]:
        price = snap.quotes.get(snap.asset.symbol) if snap.asset else None
        unit = price.price * snap.rates.get(price.currency, 0.0) if price else 0.0
        return {
            "symbol": symbol, "side": side, "size": size,
            "name": snap.asset.name if snap.asset else "", "isin": snap.asset.isin if snap.asset else "",
            "quantity": d.quantity, "value": round(d.value, 2), "fee": d.fee, "pocket_quantity": d.pocket_quantity,
            "price": price.price if price else None, "price_currency": price.currency if price else "",
            "priced_at": price.quoted_at.isoformat() if price else "",
            "unit_value": unit, "currency": self._broker.currency(snap.account_id) if snap.account_id else "",
            "asks": [MESSAGES[c] for c in d.asks],
        }

    # ── Requests ──────────────────────────────────────────────────────

    def request(self, request_id: str, symbol: str, side: str, reason: str, size: dict[str, float],
                portfolio: str | None = None, ask_first: bool = False) -> dict[str, Any]:
        """The assistant asks for a trade. Without `portfolio`, its only one is meant."""
        request_id, symbol = _clean(request_id, 80), _clean(symbol, 40)
        side, reason = _clean(side, 8).lower(), _clean(reason, 400)
        if not request_id or not symbol or side not in ("buy", "sell") or len(size) != 1:
            return _refusal("bad_request")
        kind, amount = next(iter(size.items()))
        if isinstance(amount, bool) or not isinstance(amount, int | float) or not 0 < amount < SIZE_LIMIT:
            return _refusal("bad_request")  # also catches NaN
        size = {kind: float(amount)}
        try:
            return self._request(request_id, symbol, side, reason, size, portfolio, ask_first)
        except ledger.LedgerBroken:
            logger.error("The trading log failed its check; trading is stopped")
            return _refusal("log_broken")
        except Exception:
            logger.exception("Trading request could not be checked")
            return _refusal("check_failed")

    def _request(self, request_id: str, symbol: str, side: str, reason: str,
                 size: dict[str, float], portfolio: str | None, ask_first: bool) -> dict[str, Any]:
        kind, amount = next(iter(size.items()))
        for _ in range(3):
            accounts = self.controls().accounts
            if portfolio is not None and portfolio not in accounts:
                return _refusal("no_such_portfolio")
            if portfolio is None and len(accounts) > 1:
                return _refusal("which_portfolio")
            snap = self._gather(portfolio or (accounts[0] if accounts else ""), symbol)
            with ledger.exclusive() as conn:
                if known := _same_request(conn, request_id, snap.account_id, symbol, side, size):
                    return known
                if self._changed_since(conn, snap.seq):
                    continue  # a fill or a new setting made the look-up old
                hour_ago = (_now() - timedelta(hours=1)).replace(microsecond=0).isoformat()
                recent = conn.execute("SELECT COUNT(*) AS n FROM trading_orders "
                                      "WHERE created_at > ? AND placed_by = 'assistant'", (hour_ago,))
                if recent.fetchone()["n"] >= _MAX_REQUESTS_PER_HOUR:
                    return _refusal("too_many_requests")
                decision = self._decide(conn, snap, side, kind, amount, approved=False, ask_first=ask_first)
                review = self._review(snap, decision, side, symbol, size)
                order_id = self._store(conn, snap, "assistant", request_id, reason, decision, review)
            if decision.outcome == "send":
                self._send(order_id)
            return self.order(order_id)
        return _refusal("check_failed")

    @staticmethod
    def _store(conn: sqlite3.Connection, snap: _Snapshot, placed_by: str, request_id: str, reason: str,
               decision: Decision, review: dict[str, Any]) -> str:
        order_id, stamp = uuid.uuid4().hex, ledger.now_iso()
        status = {"refuse": "refused", "ask": "waiting", "send": "sending"}[decision.outcome]
        conn.execute(
            "INSERT INTO trading_orders (order_id, request_id, fingerprint, account_id, created_at, "
            "updated_at, status, placed_by, automatic, symbol, side, reason, code, message, review_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order_id, request_id, _fingerprint(order_id, review), snap.account_id, stamp, stamp, status, placed_by,
             int(status == "sending" and placed_by == "assistant"), review["symbol"], review["side"], reason,
             decision.code, decision.message, json.dumps(review)))
        ledger.append(conn, "decision", placed_by, {
            "account_id": snap.account_id, "order_id": order_id, "symbol": review["symbol"], "side": review["side"],
            "quantity": decision.quantity, "value": review["value"], "outcome": decision.outcome,
            "code": decision.code, "reason": reason})
        return order_id

    # ── The user's own trades, with pretend money only ────────────────

    def trade_by_hand(self, account_id: str, request_id: str, symbol: str, side: str, size: dict[str, float],
                      note: str = "", seen_unit: float | None = None) -> dict[str, Any]:
        """Without `seen_unit` this only returns the review. With it, the price of one share from that
        review, the trade is made, unless the price has moved since. The caller has checked that the
        user may trade in this account by hand."""
        request_id, symbol, note = _clean(request_id, 80), _clean(symbol, 40), _clean(note, 400)
        kind, amount = next(iter(size.items()))
        for _ in range(3):
            snap = self._gather(account_id, symbol)
            with ledger.exclusive() as conn:
                known = _same_request(conn, request_id, account_id, symbol, side, size)
                if known and seen_unit is not None:
                    return known
                if self._changed_since(conn, snap.seq):
                    continue
                decision = self._decide(conn, snap, side, kind, amount, approved=False, by_hand=True)
                if decision.outcome == "refuse":
                    raise ApprovalError(MESSAGES[decision.code])
                review = self._review(snap, decision, side, symbol, size)
                if seen_unit is None:
                    return {"review": review}
                if not (seen_unit > 0 and abs(review["unit_value"] / seen_unit - 1) <= _MOVED):
                    raise ApprovalError("The price moved. Check the trade again.")
                order_id = self._store(conn, snap, "user", request_id, note, decision, review)
            self._send(order_id)
            return self.order(order_id)
        raise ApprovalError("Something else changed at the same moment. Try again.")

    @staticmethod
    def _changed_since(conn: sqlite3.Connection, seq: int) -> bool:
        return conn.execute(
            "SELECT 1 FROM trading_log WHERE seq > ? AND kind IN ('filled', 'controls', 'payout') LIMIT 1", (seq,)
        ).fetchone() is not None

    # ── The user's answer ─────────────────────────────────────────────

    def approve(self, order_id: str, fingerprint: str) -> dict[str, Any]:
        for _ in range(3):
            row = self._waiting(order_id)
            snap = self._gather(row["account_id"], row["symbol"])
            problem = None
            with ledger.exclusive() as conn:
                row = self._waiting(order_id, conn)
                if self._changed_since(conn, snap.seq):
                    continue
                if row["fingerprint"] != fingerprint:
                    raise ApprovalError("The order changed. Check it again.")
                if _expired(row):
                    raise ApprovalError("This request has expired.")
                review = json.loads(row["review_json"])
                decision = self._decide(
                    conn, snap, row["side"], "quantity", review["quantity"], approved=True, order_id=order_id)
                if decision.outcome != "send":
                    problem = MESSAGES[decision.code]
                else:
                    new = self._review(snap, decision, row["side"], row["symbol"], review["size"])
                    moved = abs(new["unit_value"] / review["unit_value"] - 1) if review["unit_value"] else 1.0
                    if moved > _MOVED:
                        problem = "The price moved. Check the new amount and approve again."
                    new["asks"] = review["asks"]
                    conn.execute(
                        "UPDATE trading_orders SET review_json = ?, fingerprint = ?, updated_at = ?, status = ? "
                        "WHERE order_id = ?",
                        (json.dumps(new), _fingerprint(order_id, new), ledger.now_iso(),
                         "waiting" if problem else "sending", order_id))
                    if not problem:
                        ledger.append(conn, "approved", "user", {
                            "account_id": snap.account_id, "order_id": order_id,
                            "quantity": new["quantity"], "value": new["value"]})
            if problem:  # raised outside, so that a pause or a new price is kept
                raise ApprovalError(problem)
            self._send(order_id)
            return self.order(order_id)
        raise ApprovalError("Something else changed at the same moment. Try again.")

    def decline(self, order_id: str) -> dict[str, Any]:
        with ledger.exclusive() as conn:
            self._waiting(order_id, conn)
            self._close(conn, order_id, "declined", "The user declined it.")
            ledger.append(conn, "declined", "user", {"order_id": order_id})
        return self.order(order_id)

    @staticmethod
    def _waiting(order_id: str, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
        row = _order_row(order_id, conn)
        if row is None:
            raise LookupError("There is no such order.")
        if row["status"] != "waiting":
            raise ApprovalError("This order is no longer waiting.")
        return row

    @staticmethod
    def _close(conn: sqlite3.Connection, order_id: str, status: str, message: str) -> None:
        conn.execute("UPDATE trading_orders SET status = ?, message = ?, updated_at = ? WHERE order_id = ?",
                     (status, message, ledger.now_iso(), order_id))

    # ── Sending and recovery ──────────────────────────────────────────

    def _send(self, order_id: str) -> None:
        """The order is stored as `sending` already, so a crash from here on is recovered later."""
        with ledger.exclusive() as conn:
            row = _order_row(order_id, conn)
            if row["status"] != "sending":
                return
            if row["placed_by"] == "assistant" and user_controls.current(ledger.read(conn)).paused:  # in the last instant
                self._close(conn, order_id, "cancelled", MESSAGES["paused"])
                return
        review = json.loads(row["review_json"])
        margin = 1 + LIMIT_MARGIN if row["side"] == "buy" else 1 - LIMIT_MARGIN
        order = BrokerOrder(
            order_id=order_id, account_id=row["account_id"], symbol=row["symbol"], side=row["side"],
            quantity=review["quantity"], price=review["unit_value"], limit_price=review["unit_value"] * margin,
            valid_until=datetime.fromisoformat(row["updated_at"]) + timedelta(seconds=_SEND_SECONDS))
        try:
            fill = self._broker.place(order)
        except BrokerRejected as exc:
            self._failed(order_id, str(exc))
        except Exception:
            logger.exception("The broker gave no clear answer for an order; asking again")
            self._recover(order_id)
        else:
            self._record(order_id, fill)

    def _record(self, order_id: str, fill: Fill) -> None:
        with ledger.exclusive() as conn:
            row = _order_row(order_id, conn)
            if row["status"] == "filled":
                return
            review = json.loads(row["review_json"])
            ledger.append(conn, "filled", "broker", {
                "account_id": row["account_id"], "order_id": order_id, "symbol": row["symbol"], "side": row["side"],
                "quantity": fill.quantity, "price": fill.price, "value": fill.value, "fee": fill.fee,
                "automatic": bool(row["automatic"]), "by": _made_by(row), "priced_at": review["priced_at"],
                "pocket_quantity": min(review["pocket_quantity"], fill.quantity)})
            review.update(filled_value=round(fill.value, 2), filled_fee=fill.fee)
            conn.execute("UPDATE trading_orders SET review_json = ? WHERE order_id = ?", (json.dumps(review), order_id))
            self._close(conn, order_id, "filled", "Done, with pretend money.")

    def _failed(self, order_id: str, why: str) -> None:
        with ledger.exclusive() as conn:
            if _order_row(order_id, conn)["status"] != "sending":
                return
            self._close(conn, order_id, "failed", why)
            ledger.append(conn, "failed", "broker", {"order_id": order_id, "why": why})

    def _recover(self, order_id: str) -> None:
        """Ask the broker what became of an order. Never sends it again."""
        try:
            fill = self._broker.find(order_id)
        except Exception:
            logger.exception("The broker could not say what became of an order; pausing trading")
            with ledger.exclusive() as conn:
                user_controls.pause(conn, user_controls.current(ledger.read(conn)), "guard",
                                    "An order has no clear result.")
            return
        if fill:
            self._record(order_id, fill)
            return
        row = _order_row(order_id)
        # The broker refuses an order after 60 seconds, so by now it can no longer go through.
        if _now() - datetime.fromisoformat(row["updated_at"]) > _GIVE_UP:
            self._failed(order_id, "It never reached the broker.")

    def check_now(self) -> None:
        """Every few minutes and at start-up: unfinished orders, old requests and the loss caps."""
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM trading_orders WHERE status IN ('waiting', 'sending')").fetchall()
        sending = [r for r in rows if r["status"] == "sending"]
        for row in sending:
            if _now() - datetime.fromisoformat(row["updated_at"]) > timedelta(seconds=_SEND_SECONDS):
                self._recover(row["order_id"])
        for row in rows:
            if row["status"] == "waiting" and _expired(row):
                with ledger.exclusive() as conn:
                    if _order_row(row["order_id"], conn)["status"] == "waiting":
                        self._close(conn, row["order_id"], "expired", "Nobody answered within a day.")
        for account_id in self.controls().accounts:
            self._check_losses(account_id)

    def _check_losses(self, account_id: str) -> None:
        _, controls, book = self._read(account_id)
        if controls.paused or not (book.pockets or book.realised):
            return
        snap = self._gather(account_id, None)
        _, controls, book = self._read(account_id)  # again: a share split may just have been booked
        with ledger.exclusive() as conn:
            if self._changed_since(conn, snap.seq):
                return  # the next run looks again
            result = self._result(book, snap)
            if result is None:
                return
            if book.day_start is None:
                ledger.append(conn, "day", "guard", {"account_id": account_id, "result": result})
            if loss_reached(controls, book, result):
                self._pause_for_loss(conn, controls)

    def settle_payouts(self, account_id: str, force: bool = False) -> bool:
        """Book the dividends and splits of what an account holds or held. True when there was one.
        `force` asks Yahoo again even when it was asked a short while ago."""
        with get_connection() as conn:
            events = ledger.read(conn)
            opened = conn.execute("SELECT * FROM sim_accounts WHERE account_id = ?", (account_id,)).fetchone()
            starts = {r["symbol"]: r["quantity"] for r in conn.execute(
                "SELECT symbol, quantity FROM practice_starts WHERE account_id = ?", (account_id,))}
        since = datetime.fromisoformat(opened["created_at"])
        symbols = {*starts, *(e["data"]["symbol"] for e in payouts.timeline(events, account_id))}
        found = [p for s in symbols for p in self._market.payouts(s, since.date().isoformat(), force)
                 if since < p.at <= _now() and not payouts.is_known(events, account_id, p)]
        rates = self._market.rates(opened["currency"], {p.currency for p in found if p.currency})
        booked = False
        for p in sorted(found, key=lambda p: p.at):
            if p.kind == "dividend" and p.currency not in rates:
                continue  # the next run tries again
            with ledger.exclusive() as conn:
                events = ledger.read(conn)
                if payouts.is_known(events, account_id, p):
                    continue
                held = payouts.held_at(events, account_id, p.symbol, p.at, starts.get(p.symbol, 0.0))
                data = payouts.entry(account_id, p, *held, rates.get(p.currency, 1.0))
                if data:
                    payouts.book(conn, data)
                    ledger.append(conn, "payout", "broker", data)
                    booked = True
        return booked

    def pause(self, actor: str, reason: str) -> None:
        with ledger.exclusive() as conn:
            user_controls.pause(conn, user_controls.current(ledger.read(conn)), actor, _clean(reason, 200))

    def lock_asset(self, symbol: str) -> None:
        """Lock one asset by symbol, name and ISIN. Something the catalog does not know can be locked
        too: it cannot be traded today, but it might be listed later."""
        text = _clean(symbol, 60)
        if not text:
            raise user_controls.ControlError("Enter a symbol.")
        found = self._asset(text) or self._asset(text.upper())
        if found is None and (known := _catalog_by_symbol().get(text.upper())):
            found = self._asset(known.symbol)
        lock = Lock(kind="asset", key=found.symbol if found else text.upper(),
                    name=found.name if found else "", isin=found.isin if found else "")
        with ledger.exclusive() as conn:
            controls = user_controls.current(ledger.read(conn))
            if lock not in controls.locks:
                user_controls.store(conn, controls.model_copy(update={"locks": [*controls.locks, lock]}), "user")

    def results_now(self) -> dict[str, float | None]:
        """The automation's result in each of its accounts; None where a price is missing."""
        return {a: self._result(self._read(a)[2], self._gather(a, None)) for a in self.controls().accounts}

    # ── Views ─────────────────────────────────────────────────────────

    def order(self, order_id: str) -> dict[str, Any]:
        row = _order_row(order_id)
        if row is None:
            raise LookupError("There is no such order.")
        return _view(row)

    def state(self) -> dict[str, Any]:
        """Everything the Trading page shows. Uses stored prices, so it never waits for the network."""
        base = {"has_password": user_controls.has_password()}
        try:
            events, controls, _ = self._read("")
        except (ledger.LedgerBroken, ValueError) as exc:
            return {**base, "log_ok": False, "problem": str(exc)}
        out: dict[str, Any] = {
            **base, "log_ok": True, "controls": controls.model_dump(), "accounts": [],
            "log": [{k: e[k] for k in ("created_at", "kind", "actor", "data")} for e in events[-60:][::-1]],
        }
        with get_connection() as conn:
            rows = conn.execute("SELECT * FROM trading_orders WHERE status = 'waiting' "
                                "ORDER BY created_at DESC, rowid DESC").fetchall()
            names = {r["account_id"]: r["name"] for r in conn.execute("SELECT account_id, name FROM practice_portfolios")}
            rows += conn.execute("SELECT * FROM trading_orders WHERE status != 'waiting' AND placed_by = 'assistant' "
                                 "ORDER BY created_at DESC, rowid DESC LIMIT 20").fetchall()
        views = [{**_view(r), "review": json.loads(r["review_json"]), "reason": r["reason"],
                  "fingerprint": r["fingerprint"], "automatic": bool(r["automatic"]),
                  "portfolio_name": names.get(r["account_id"], "")} for r in rows]
        out["waiting"] = [v for v, r in zip(views, rows, strict=True) if v["status"] == "waiting" and not _expired(r)]
        out["orders"] = [v for v in views if v["status"] != "waiting"]
        for account_id in controls.accounts:
            book = build_book(events, account_id, _now())
            unit = self.unit_values(controls.currency, set(book.pockets))
            out["accounts"].append({
                "account_id": account_id, "name": names.get(account_id, ""), "result": book.result(unit), "tied_up": book.tied_up,
                "budget_left": max(0.0, book.budget_left(controls.budget)),
                "day_trades": book.day_trades, "day_value": book.day_value,
            })
        return out

    def unit_values(self, currency: str, symbols: set[str]) -> dict[str, float]:
        """What one share is worth at the last stored price. For display."""
        stored = self._market.stored(symbols)
        rates = self._market.rates(currency, {c for _, c in stored.values()})
        return {s: p * rates[c] for s, (p, c) in stored.items() if c in rates}


def _same_request(conn: sqlite3.Connection, request_id: str, account_id: str, symbol: str, side: str,
                  size: dict[str, float]) -> dict[str, Any] | None:
    """The first answer when this request id was used before, so that a repeat never trades twice."""
    row = conn.execute("SELECT * FROM trading_orders WHERE request_id = ?", (request_id,)).fetchone()
    if row is None:
        return None
    review = json.loads(row["review_json"])
    if (row["account_id"], review["symbol"], review["side"], review["size"]) != (account_id, symbol, side, size):
        return _refusal("request_id_reused")
    return _view(row)


def _made_by(row: dict[str, Any]) -> str:
    """user: by hand; assistant: by itself; approved: asked by the assistant, approved by the user."""
    return "user" if row["placed_by"] == "user" else "assistant" if row["automatic"] else "approved"


def _order_row(order_id: str, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM trading_orders WHERE order_id = ?"
    if conn is not None:
        return conn.execute(sql, (order_id,)).fetchone()
    with get_connection() as own:
        return own.execute(sql, (order_id,)).fetchone()


def _expired(row: dict[str, Any]) -> bool:
    return _now() - datetime.fromisoformat(row["created_at"]) > timedelta(hours=WAIT_HOURS)


def _refusal(code: str) -> dict[str, Any]:
    return {"order_id": None, "status": "refused", "code": code, "message": MESSAGES[code]}


def _view(row: dict[str, Any]) -> dict[str, Any]:
    """No amounts: the assistant gets this as it is."""
    return {"order_id": row["order_id"], "status": row["status"], "code": row["code"], "message": row["message"],
            "symbol": row["symbol"], "side": row["side"], "created_at": row["created_at"], "portfolio": row["account_id"]}


def run_trading_check() -> None:
    try:
        TradingEngine().check_now()
    except ledger.LedgerBroken:
        logger.error("The trading log failed its check; trading is stopped")
