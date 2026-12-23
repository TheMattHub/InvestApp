"""Practice portfolios: pretend money at real prices, run by the user, by the AI, or by both.

Each is one simulated account. Creating, closing and trading by hand are for the signed-in user;
the AI reads through `agent` and trades only where the user lets it. Who made each trade comes from
the log, so it cannot be changed afterwards. Real holdings are read once, for a copy, never written.
"""

import json
import logging
import random
import sqlite3
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from investapp.catalog import load_catalog
from investapp.services import exclusions
from investapp.services.portfolio import PortfolioService, _catalog_by_symbol, _catalog_index
from investapp.services.trading import controls, experiment, ledger, payouts
from investapp.services.trading.broker import SimulatedBroker
from investapp.services.trading.checkpoint import MAX_QUOTE_AGE, Book, Controls, build_book
from investapp.services.trading.engine import SIZE_LIMIT, ApprovalError, TradingEngine, _clean
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, get_connection

logger = logging.getLogger(__name__)

# iShares Core MSCI World, the app's default benchmark. It reinvests its dividends.
INDEX_SYMBOL = "SWDA.L"
RUN_BY = ("me", "ai", "both")
MAX_OPEN = 10
REVIEW_EVERY = (0, 7, 28)  # days between the AI's reviews; 0: only when asked
_SHOWN_TRADES = 100
_SHOWN_REVIEWS = 20
_REVIEW_AGAIN = timedelta(hours=20)  # after a review that could not be made


def _rows() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM practice_portfolios WHERE closed_at IS NULL ORDER BY rowid").fetchall()
    return [dict(r) for r in rows]


def _open_row(account_id: str) -> dict[str, Any]:
    for row in _rows():
        if row["account_id"] == account_id:
            return row
    raise LookupError("There is no such practice portfolio.")


def _check_run_by(run_by: str) -> None:
    if run_by not in RUN_BY:
        raise controls.ControlError("Choose who runs the portfolio.")


# ── Changes, by the user only ─────────────────────────────────────────

def create(engine: TradingEngine, name: str, goal: str, cash: float, copy_holdings: bool, run_by: str,
           password: str | None, companies: list[str] | None = None, months: int = 6) -> list[str]:
    """Returns the holdings that could not be copied because they have no price. With `companies` it is an
    experiment: it trades only those, for so many months."""
    name, goal = _clean(name, 60), _clean(goal, 600)
    _check_run_by(run_by)
    if not name:
        raise controls.ControlError("Give the portfolio a name.")
    if not 0 <= cash < SIZE_LIMIT:
        raise controls.ControlError("Enter the cash to start with.")
    repo = engine._repo
    profile = repo.get_profile(DEFAULT_PROFILE_ID)
    currency = (profile[0].base_currency if profile else "EUR").strip().upper() or "EUR"
    listed = _check_list(engine, companies, currency, copy_holdings, months) if companies else []
    held = _real_holdings(repo) if copy_holdings else {}
    quotes = engine._market.quotes(set(held) | {INDEX_SYMBOL})
    rates = engine._market.rates(currency, {q.currency for q in quotes.values()})
    unit = {s: q.price * rates[q.currency] for s, q in quotes.items() if q.currency in rates}
    starts = {s: (q, unit[s]) for s, q in held.items() if s in unit}
    start_value = cash + sum(q * p for q, p in starts.values())
    if start_value <= 0:
        raise controls.ControlError("No price was found for any of your holdings. Try again later, or start with cash."
                                    if held else "Start with some cash.")
    account_id = "sim-" + uuid.uuid4().hex[:12]
    with ledger.exclusive() as conn:
        rows = conn.execute("SELECT name FROM practice_portfolios WHERE closed_at IS NULL").fetchall()
        if len(rows) >= MAX_OPEN:
            raise controls.ControlError(f"There are {MAX_OPEN} portfolios already. Close one first.")
        if name.casefold() in {r["name"].casefold() for r in rows}:
            raise controls.ControlError("Another portfolio has this name.")
        SimulatedBroker.open_account(conn, account_id, currency, cash, {s: q for s, (q, _) in starts.items()})
        conn.execute(
            "INSERT INTO practice_portfolios (account_id, created_at, name, goal, currency, by_hand, copied, "
            "start_cash, start_value, start_index, ends_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, ledger.now_iso(), name, goal, currency, int(run_by != "ai"), int(copy_holdings), cash,
             start_value, unit.get(INDEX_SYMBOL), _months_from_now(months) if listed else None))
        conn.executemany("INSERT INTO practice_companies (account_id, symbol) VALUES (?, ?)",
                         [(account_id, s) for s in listed])
        conn.executemany("INSERT INTO practice_starts (account_id, symbol, quantity, price) VALUES (?, ?, ?, ?)",
                         [(account_id, s, q, p) for s, (q, p) in starts.items()])
    if run_by != "me":
        try:
            controls.set_access(account_id, currency, True, password)
        except Exception:  # most often the password is still missing: leave nothing half made
            with ledger.exclusive() as conn:
                for table in ("practice_starts", "practice_companies", "practice_portfolios", "sim_positions", "sim_accounts"):
                    conn.execute(f"DELETE FROM {table} WHERE account_id = ?", (account_id,))
            raise
    return sorted(set(held) - set(starts))


def _months_from_now(months: int) -> str:
    today = datetime.now(UTC).date()
    index = today.year * 12 + today.month - 1 + months
    return date(index // 12, index % 12 + 1, min(today.day, 28)).isoformat()


def _check_list(engine: TradingEngine, companies: list[str], currency: str, copy_holdings: bool,
                months: int) -> list[str]:
    """The exact symbols of an experiment's companies, each with a price now."""
    if copy_holdings:
        raise controls.ControlError("An experiment starts from cash, not from a copy of your holdings.")
    if months not in experiment.MONTHS:
        raise controls.ControlError("Choose how long the experiment runs.")
    found = {}
    for symbol in companies:
        asset = engine._asset(symbol)
        if asset is None or asset.dead or "stock" not in asset.types:
            raise controls.ControlError(f"{_clean(symbol, 40)} is not a company the app knows.")
        found[asset.symbol] = asset
    if not experiment.MIN_COMPANIES <= len(found) <= experiment.MAX_COMPANIES:
        raise controls.ControlError(
            f"Choose {experiment.MIN_COMPANIES} to {experiment.MAX_COMPANIES} different companies.")
    quotes = engine._market.quotes(set(found))
    rates = engine._market.rates(currency, {q.currency for q in quotes.values()})
    if silent := sorted(s for s in found if s not in quotes or quotes[s].currency not in rates):
        raise controls.ControlError(f"No current price for {', '.join(silent)}. Remove it or try again later.")
    for symbol, asset in found.items():
        if not asset.listed:
            engine._repo.mark_catalog_verified(symbol)  # it has a price, so the AI may trade it as well
    return sorted(found)


def suggest_companies(repo: AppRepository, index: str, count: int) -> list[dict[str, str]]:
    """Companies drawn by lot from an index, without those the profile leaves out. By lot, because a list
    chosen by what did well before would flatter every strategy that trades it."""
    stored = repo.get_profile(DEFAULT_PROFILE_ID)
    known = {a.symbol: a for a in load_catalog()} if stored and stored[0].excluded_sectors else {}
    rows = [r for r in repo.search_catalog("", index_code=index, asset_type="stock", limit=1000)
            if not (r["symbol"] in known and exclusions.matches(stored[0], known[r["symbol"]]))]
    drawn = random.sample(rows, min(len(rows), max(1, min(count, experiment.MAX_COMPANIES))))
    return [{"symbol": r["symbol"], "name": r["name"]} for r in drawn]


def set_review_every(account_id: str, days: int) -> None:
    """How often the AI looks at the portfolio by itself. Each time costs money, within the AI budget."""
    row = _open_row(account_id)
    if days not in REVIEW_EVERY:
        raise controls.ControlError("Choose how often the AI looks.")
    if days and _ended(row):
        raise controls.ControlError("This experiment has ended.")
    with ledger.exclusive() as conn:
        conn.execute("UPDATE practice_portfolios SET review_every = ? WHERE account_id = ?", (days, account_id))


def _ended(row: dict[str, Any]) -> bool:
    return bool(row["ends_on"]) and datetime.now(UTC).date().isoformat() >= row["ends_on"]


def _real_holdings(repo: AppRepository) -> dict[str, float]:
    held: dict[str, float] = {}
    for h in PortfolioService().get_enriched_holdings(DEFAULT_PROFILE_ID, repo):
        asset = _catalog_index().get(h.asset_id) or _catalog_by_symbol().get(h.symbol.upper())
        symbol = asset.symbol if asset else h.symbol
        if h.quantity > 0:
            held[symbol] = held.get(symbol, 0.0) + h.quantity
    return held


def set_run_by(account_id: str, run_by: str, password: str | None) -> None:
    _check_run_by(run_by)
    row = _open_row(account_id)
    if _ended(row):
        raise controls.ControlError("This experiment has ended.")
    controls.set_access(account_id, row["currency"], run_by != "me", password)
    with ledger.exclusive() as conn:
        conn.execute("UPDATE practice_portfolios SET by_hand = ? WHERE account_id = ?",
                     (int(run_by != "ai"), account_id))


def close(account_id: str) -> None:
    """Put a portfolio away. Its trades stay in the log."""
    row = _open_row(account_id)
    controls.set_access(account_id, row["currency"], False, None)
    with ledger.exclusive() as conn:
        conn.execute("UPDATE practice_portfolios SET closed_at = ? WHERE account_id = ?",
                     (ledger.now_iso(), account_id))


def trade(engine: TradingEngine, account_id: str, request_id: str, symbol: str, side: str,
          size: dict[str, float], note: str, seen_unit: float | None) -> dict[str, Any]:
    """The user's own trade. The first call, without `seen_unit`, only returns what it would do."""
    if not _open_row(account_id)["by_hand"]:
        raise ApprovalError("This portfolio is run by the AI alone. Change who runs it to trade here.")
    if side not in ("buy", "sell") or len(size) != 1 or not request_id:
        raise ApprovalError("Choose buy or sell and one size.")
    return engine.trade_by_hand(account_id, request_id, symbol, side, size, note, seen_unit)


# ── Results ───────────────────────────────────────────────────────────

def _percent(now: float | None, start: float | None) -> float | None:
    return (now / start - 1) * 100 if now is not None and start else None


def _run_by(row: dict[str, Any], c: Controls) -> str:
    if row["account_id"] not in c.accounts:
        return "me"
    return "both" if row["by_hand"] else "ai"


def _summary(conn: sqlite3.Connection, engine: TradingEngine, row: dict[str, Any], events: list[dict[str, Any]],
             c: Controls, unit: dict[str, float]) -> dict[str, Any]:
    account_id = row["account_id"]
    account = engine._broker.account(account_id)
    starts = conn.execute("SELECT * FROM practice_starts WHERE account_id = ?", (account_id,)).fetchall()
    fills = [e for e in events if e["kind"] == "filled" and e["data"]["account_id"] == account_id]

    # Average cost per share, and what each hand added compared with not having made its trades: the
    # shares its trades add or take away today, and the money they moved. A hand that sold shares also
    # gave up their later dividends.
    held = {s["symbol"]: [s["quantity"], s["quantity"] * s["price"]] for s in starts}
    hands = ("start", "user", "approved", "assistant")
    money = dict.fromkeys(hands, 0.0)
    shares: dict[str, dict[str, float]] = {who: {} for who in hands}
    count = {"user": 0, "approved": 0, "assistant": 0}
    dividends = 0.0
    for s in starts:
        shares["start"][s["symbol"]] = s["quantity"]
        money["start"] -= s["quantity"] * s["price"]
    for e in payouts.timeline(events, account_id):
        d, symbol = e["data"], e["data"]["symbol"]
        lot = held.setdefault(symbol, [0.0, 0.0])
        if e["kind"] == "payout":
            for who in hands:
                if own := shares[who].get(symbol):
                    money[who] += own * d["per_share"]
                    shares[who][symbol] = own * d["ratio"]
            lot[0] *= d["ratio"]
            dividends += d["quantity"] * d["per_share"]
            continue
        buy = d["side"] == "buy"
        if buy:
            lot[0] += d["quantity"]
            lot[1] += d["value"] + d["fee"]
        else:
            lot[1] -= lot[1] * min(1.0, d["quantity"] / lot[0]) if lot[0] else 0.0
            lot[0] -= d["quantity"]
        shares[d["by"]][symbol] = shares[d["by"]].get(symbol, 0.0) + (d["quantity"] if buy else -d["quantity"])
        money[d["by"]] -= (d["value"] if buy else -d["value"]) + d["fee"]
        count[d["by"]] += 1
    effect = {who: None if any(s not in unit for s in shares[who])
              else money[who] + sum(q * unit[s] for s, q in shares[who].items()) for who in hands}

    listed = experiment.terms(account_id).companies
    names = {s: a["name"] for s in {*account.positions, *listed, *(e["data"]["symbol"] for e in fills)}
             if (a := engine._repo.get_catalog_entry(s))}
    positions = []
    for symbol, quantity in sorted(account.positions.items()):
        value = quantity * unit[symbol] if symbol in unit else None
        positions.append({"symbol": symbol, "name": names.get(symbol, ""), "quantity": quantity, "value": value,
                          "gain_pct": _percent(value, held.get(symbol, [0, 0])[1])})
    missing = [p["symbol"] for p in positions if p["value"] is None]
    value = None if missing else account.cash + sum(p["value"] for p in positions)
    index_pct = _percent(unit.get(INDEX_SYMBOL), row["start_index"])

    notes = {r["order_id"]: r["reason"] for r in conn.execute(
        "SELECT order_id, reason FROM trading_orders WHERE account_id = ? AND status = 'filled'", (account_id,))}
    days = conn.execute("SELECT * FROM practice_values WHERE account_id = ? ORDER BY day", (account_id,)).fetchall()
    first, today = row["created_at"][:10], datetime.now(UTC).date().isoformat()
    points = {first: (0.0, 0.0 if row["start_index"] else None)}
    points |= {d["day"]: (_percent(d["value"], row["start_value"]), _percent(d["index_price"], row["start_index"]))
               for d in days if d["day"] > first}
    result_pct = _percent(value, row["start_value"])
    if today > first and result_pct is not None:
        points[today] = (result_pct, index_pct)
    out = {
        "account_id": account_id, "name": row["name"], "goal": row["goal"], "currency": row["currency"],
        "created_at": row["created_at"], "copied": bool(row["copied"]), "run_by": _run_by(row, c),
        "cash": account.cash, "value": value, "start_value": row["start_value"], "result_pct": result_pct,
        "index_pct": index_pct, "missing": missing, "positions": positions, "effect": effect, "count": count,
        "dividends": dividends,
        "trades": [{**{k: e["data"][k] for k in ("symbol", "side", "quantity", "price", "value", "fee", "by")},
                    "name": names.get(e["data"]["symbol"], ""), "at": e["created_at"],
                    "note": notes.get(e["data"]["order_id"], "")} for e in fills[::-1][:_SHOWN_TRADES]],
        "series": [{"day": d, "pct": p, "index_pct": i} for d, (p, i) in points.items()], "experiment": None,
    }
    if listed:
        found = json.loads(row["rivals_json"]) if row["rivals_json"] else None
        weights = {p["symbol"]: _share(p["value"], value) for p in positions}
        out["experiment"] = {
            "ends_on": row["ends_on"], "ended": _ended(row),
            "companies": [{"symbol": s, "name": names.get(s, ""), "weight_pct": weights.get(s, 0.0),
                           "move_pct": found["moves"].get(s) if found else None} for s in sorted(listed)],
            "rivals": found and {
                "as_of": found["as_of"], "picks": found["picks"], "random": found["random"],
                **{f"{k}_pct": experiment.rival_pct(found, k, unit, row["start_cash"]) for k in ("equal", "rule")},
                "rule_holds": sorted(found["rule_units"]),
                "series": [{"day": d, "equal": e, "rule": r}
                           for d, e, r in zip(found["days"], found["equal"], found["rule"], strict=True)]},
        }
    return out


def _live_parts(conn: sqlite3.Connection, row: dict[str, Any], events: list[dict[str, Any]], c: Controls) -> dict[str, Any]:
    """What still changes after an experiment has ended: its last forecasts are settled later."""
    account_id = row["account_id"]
    out: dict[str, Any] = {} if row["final_json"] else {"run_by": _run_by(row, c)}
    out |= {"review_every": row["review_every"], "reviews": [
        {**{k: r[k] for k in ("created_at", "status", "comment", "detail", "cost_usd")}, "scheduled": bool(r["scheduled"]),
         "trades": json.loads(r["trades_json"])}
        for r in conn.execute("SELECT * FROM practice_reviews WHERE account_id = ? ORDER BY review_id DESC LIMIT ?",
                              (account_id, _SHOWN_REVIEWS))]}
    if not row["ends_on"]:
        return out
    results = {e["data"]["forecast"]: e["data"]["beat"] for e in events
               if e["kind"] == "forecast_result" and e["data"]["account_id"] == account_id}
    rounds = [{"made": e["created_at"][:10], "until": e["data"]["until"], "settled": e["seq"] in results,
               "odds": {s: {**o, "beat": results.get(e["seq"], {}).get(s)} for s, o in e["data"]["odds"].items()}}
              for e in events if e["kind"] == "forecast" and e["data"]["account_id"] == account_id]
    return {**out, "forecasts": rounds[::-1], "score": experiment.score(events, account_id)}


def overview(engine: TradingEngine, only: str | None = None) -> dict[str, Any]:
    """Every open portfolio with its results at the last stored prices; no network but exchange rates."""
    rows = [r for r in _rows() if only in (None, r["account_id"])]
    base = {"has_password": controls.has_password()}
    try:
        events, c, _ = engine._read("")
    except (ledger.LedgerBroken, ValueError) as exc:
        return {**base, "log_ok": False, "problem": str(exc), "portfolios": []}
    units: dict[str, dict[str, float]] = {}
    for currency in {r["currency"] for r in rows}:
        symbols = {INDEX_SYMBOL}
        for r in rows:
            if r["currency"] == currency:
                symbols |= _symbols(r["account_id"], events)
        units[currency] = engine.unit_values(currency, symbols)
    with get_connection() as conn:
        portfolios = [{**(json.loads(r["final_json"]) if r["final_json"]
                          else _summary(conn, engine, r, events, c, units[r["currency"]])),
                       **_live_parts(conn, r, events, c)} for r in rows]
    return {**base, "log_ok": True, "level": c.level, "paused": c.paused, "portfolios": portfolios}


def _symbols(account_id: str, events: list[dict[str, Any]]) -> set[str]:
    """Everything held at some point, because the comparison of who did what needs sold assets too, and
    the companies of an experiment."""
    with get_connection() as conn:
        rows = conn.execute("SELECT symbol FROM practice_starts WHERE account_id = ? UNION "
                            "SELECT symbol FROM practice_companies WHERE account_id = ?", (account_id, account_id)).fetchall()
    return {r["symbol"] for r in rows} | {
        e["data"]["symbol"] for e in events if e["kind"] == "filled" and e["data"]["account_id"] == account_id}


def record_values(engine: TradingEngine | None = None) -> None:
    """Hourly: dividends and splits, fresh prices for what the portfolios hold, today's value of each for
    the chart, and how the rivals of each experiment did."""
    everything = _rows()
    if not everything:
        return
    engine = engine or TradingEngine()
    rows = [r for r in everything if not r["final_json"]]
    for r in rows:
        engine.settle_payouts(r["account_id"])
    events, c, _ = engine._read("")
    engine._market.quotes({INDEX_SYMBOL}.union(*(_symbols(r["account_id"], events) for r in rows)))
    for r in everything:
        if r["ends_on"]:
            try:
                engine._market.fill_history(set() if r["final_json"] else set(experiment.terms(r["account_id"]).companies))
                experiment.refresh(engine._market, r, events, bool(r["final_json"]))
            except ledger.LedgerBroken:
                raise
            except Exception:
                logger.warning("An experiment's comparison could not be worked out", exc_info=True)
    today = datetime.now(UTC).date()
    live = {r["account_id"]: r for r in rows}
    for p in overview(engine)["portfolios"]:
        if p["value"] is None or p["account_id"] not in live:
            continue
        index = engine.unit_values(p["currency"], {INDEX_SYMBOL}).get(INDEX_SYMBOL)
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO practice_values (account_id, day, value, index_price) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(account_id, day) DO UPDATE SET value = excluded.value, index_price = excluded.index_price",
                (p["account_id"], today.isoformat(), p["value"], index))
            if _ended(live[p["account_id"]]):  # the result of the last day, kept as it is from now on
                conn.execute("UPDATE practice_portfolios SET final_json = ?, review_every = 0 WHERE account_id = ?",
                             (json.dumps(p), p["account_id"]))
                ended = True
            else:
                ended = False
        if ended:  # what its shares do from here on must not count towards the loss caps
            controls.set_access(p["account_id"], p["currency"], False, None, "guard")


def run_value_job() -> None:
    try:
        record_values()
    except ledger.LedgerBroken:
        logger.error("The trading log failed its check; practice values were not recorded")


# ── For the AI, without amounts ───────────────────────────────────────

def _share(part: float | None, whole: float | None) -> float | None:
    return round(part / whole * 100, 1) if part is not None and whole else None


def for_ai(engine: TradingEngine, account_id: str) -> dict[str, Any] | None:
    """A portfolio the AI may trade in, as percentages. None when it may not."""
    events, c, _ = engine._read("")
    if account_id not in c.accounts:
        return None
    found = overview(engine, account_id)["portfolios"]
    if not found:
        return None
    p = found[0]
    book: Book = build_book(events, account_id, datetime.now(UTC))
    free = max(0.0, p["cash"] - c.locked_cash)
    automatic = 0.0
    if c.level >= 4 and not c.paused and free:
        automatic = max(0.0, min(c.small_trade if c.level == 4 else c.max_trade, book.budget_left(c.budget),
                                 c.max_day_value - book.day_value)) / free
    listed = p["experiment"]
    due = experiment.forecast_until(events, account_id, experiment.terms(account_id)) if listed else None
    return {
        "companies": [{"symbol": x["symbol"], "name": x["name"]} for x in listed["companies"]] if listed else [],
        "ends_on": listed["ends_on"] if listed else None, "ended": bool(listed and listed["ended"]),
        "forecast_until": due,
        "portfolio": account_id, "name": p["name"], "goal": p["goal"], "copy_of_real_holdings": p["copied"],
        "cash_pct": _share(p["cash"], p["value"]), "result_pct": _round(p["result_pct"]),
        "index_result_pct": _round(p["index_pct"]),
        "largest_automatic_buy_pct_of_cash": min(100, int(automatic * 100)),
        "positions": [{"symbol": x["symbol"], "name": x["name"], "weight_pct": _share(x["value"], p["value"]),
                       "gain_pct": _round(x["gain_pct"])} for x in p["positions"]],
    }


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def names_for_ai(accounts: list[str]) -> list[dict[str, str]]:
    return [{"portfolio": r["account_id"], "name": r["name"], "goal": r["goal"],
             "run_by": "both" if r["by_hand"] else "ai"} for r in _rows() if r["account_id"] in accounts]


# ── The AI's reviews ──────────────────────────────────────────────────

def save_review(account_id: str, status: str, comment: str, detail: str, cost_usd: float,
                trades: list[dict[str, Any]], scheduled: bool) -> None:
    """Keep what the AI said. A second review in a row that could not be made replaces the first."""
    with ledger.exclusive() as conn:
        last = conn.execute("SELECT review_id, status FROM practice_reviews WHERE account_id = ? "
                            "ORDER BY review_id DESC LIMIT 1", (account_id,)).fetchone()
        if status == "skipped" and last and last["status"] == "skipped":
            conn.execute("DELETE FROM practice_reviews WHERE review_id = ?", (last["review_id"],))
        conn.execute(
            "INSERT INTO practice_reviews (account_id, created_at, scheduled, status, comment, detail, cost_usd, trades_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, ledger.now_iso(), int(scheduled), status, comment, detail, cost_usd, json.dumps(trades)))


def due_for_review(engine: TradingEngine) -> list[str]:
    """Portfolios whose next review by the AI is due, while most of what they trade has a fresh price:
    with the markets closed, every trade would only wait."""
    accounts, now = engine.controls().accounts, datetime.now(UTC)
    due = []
    for row in _rows():
        account_id = row["account_id"]
        if not row["review_every"] or account_id not in accounts or _ended(row):
            continue
        with get_connection() as conn:
            made = conn.execute("SELECT created_at, status, cost_usd FROM practice_reviews WHERE account_id = ? "
                                "ORDER BY review_id DESC", (account_id,)).fetchall()
        # One that was paid for counts, readable or not, so that a failure cannot cost money every day.
        paid = next((datetime.fromisoformat(r["created_at"]) for r in made if r["status"] == "done" or r["cost_usd"]), None)
        if paid and (now.date() - paid.date()).days < row["review_every"]:
            continue
        if made and now - datetime.fromisoformat(made[0]["created_at"]) < _REVIEW_AGAIN:
            continue
        symbols = set(experiment.terms(account_id).companies or engine._broker.account(account_id).positions) or {INDEX_SYMBOL}
        quotes = engine._market.quotes(symbols)
        if sum(now - q.quoted_at <= MAX_QUOTE_AGE for q in quotes.values()) * 2 >= len(symbols):
            due.append(account_id)
    return due
