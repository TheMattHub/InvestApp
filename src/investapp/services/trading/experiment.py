"""Experiments: a practice portfolio with a fixed list of companies and a last day.

Two things are measured. The AI's forecasts: the chance that each company does better than the
average of the list over the next four weeks, written to the trading log before it is known. And
the money, against rivals that trade the same list without any research: equal parts of all of it,
and a simple rule that follows the strongest risers. Rivals pay the same costs as the portfolio.

Everything that looks at prices runs in the hourly job, never while a page loads.
"""

import json
import logging
import random
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from investapp.services.trading import ledger
from investapp.services.trading.broker import SimulatedBroker
from investapp.services.true_returns import Closes
from investapp.storage import get_connection

logger = logging.getLogger(__name__)

MIN_COMPANIES, MAX_COMPANIES = 4, 20
MONTHS = (3, 6, 12)
FORECAST_DAYS = 28
_MIN_FORECAST_DAYS = 7
_LOOKBACK = timedelta(days=182)  # the simple rule ranks by the rise over half a year
_GIVE_UP = timedelta(days=10)  # a company without prices this long after a forecast's day is left open
_RANDOM_PICKS = 1000


@dataclass(frozen=True)
class Terms:
    """What the checkpoint needs to know. No companies: the portfolio may trade anything."""

    companies: frozenset[str] = frozenset()
    ends_on: str = ""
    ended: bool = False


def _today() -> date:
    return datetime.now(UTC).date()


def terms(account_id: str) -> Terms:
    with get_connection() as conn:
        row = conn.execute("SELECT ends_on FROM practice_portfolios WHERE account_id = ?", (account_id,)).fetchone()
        if row is None or not row["ends_on"]:
            return Terms()
        listed = conn.execute("SELECT symbol FROM practice_companies WHERE account_id = ?", (account_id,)).fetchall()
    return Terms(frozenset(r["symbol"] for r in listed), row["ends_on"], _today().isoformat() >= row["ends_on"])


# ── Prices, in the portfolio's currency ───────────────────────────────

@dataclass
class Prices:
    closes: dict[str, Closes]
    fx: dict[str, Closes]  # by currency; the portfolio's own is absent
    sessions: list[date] = field(default_factory=list)  # finished days on which most of the list traded

    def on(self, symbol: str, day: date) -> float | None:
        """The last known close up to that day; a company that no longer trades keeps its last one."""
        c = self.closes[symbol]
        i = bisect_right(c.days, day) - 1
        if i < 0:
            return None
        if c.currency not in self.fx:
            return c.prices[i]
        rate = self.fx[c.currency].on(day)
        return c.prices[i] * rate if rate else None


def load_prices(market: Any, companies: Iterable[str], currency: str, first: date) -> Prices:
    since = first - _LOOKBACK - timedelta(days=20)
    closes = {s: market.closes(s, since) for s in sorted(companies)}
    silent = [s for s, c in closes.items() if not c.days]
    if len(silent) * 2 < len(closes):  # Yahoo works but has dropped these, after a takeover for example
        closes |= {s: market.stored_closes(s, since) for s in silent}
    own = {c.currency for c in closes.values() if c.currency and c.currency != currency}
    fx = {c: market.closes(f"{c}{currency}=X", since) for c in own}
    days: dict[date, int] = {}
    for c in closes.values():
        for day in c.days:
            days[day] = days.get(day, 0) + 1
    sessions = sorted(d for d, n in days.items() if first <= d < _today() and n * 2 >= len(closes))
    return Prices(closes, fx, sessions)


def strongest(prices: Prices, day: date) -> list[str]:
    """The simple rule's choice, from the closes before `day`: the half that rose most over six months."""
    def rise(symbol: str) -> float:
        now, before = prices.on(symbol, day - timedelta(days=1)), prices.on(symbol, day - _LOOKBACK)
        return now / before if now and before else 0.0

    known = [s for s in prices.closes if prices.on(s, day)]
    return sorted(known, key=lambda s: (-rise(s), s))[:half(len(prices.closes))]


def half(count: int) -> int:
    return (count + 1) // 2


# ── The rivals ────────────────────────────────────────────────────────

def _cost(value: float) -> float:
    return SimulatedBroker().fee(value) + value * SimulatedBroker._SLIPPAGE if value >= 1 else 0.0


def _follow(prices: Prices, cash: float, choose: Callable[[int], list[str] | None]) -> tuple[list[float], dict[str, float]]:
    """(value after each session, units held at the end) of someone who puts equal parts in what
    `choose` names for a session, at its close. None: no trade."""
    units: dict[str, float] = {}
    values = []
    for i, day in enumerate(prices.sessions):
        if wanted := choose(i):
            at = {s: prices.on(s, day) for s in {*units, *wanted}}
            now = {s: q * at[s] for s, q in units.items()}
            total = cash + sum(now.values())
            part = total / len(wanted)
            cost = sum(_cost(abs((part if s in wanted else 0.0) - now.get(s, 0.0))) for s in at)
            units = {s: max(0.0, total - cost) / len(wanted) / at[s] for s in wanted}
            cash = 0.0
        values.append(cash + sum(q * prices.on(s, day) for s, q in units.items()))
    return values, units


def rivals(prices: Prices, cash: float, seed: str) -> dict[str, Any] | None:
    """How the rivals did up to the last finished session; None before there is one."""
    days = prices.sessions
    if not days:
        return None
    first, last = days[0], days[-1]
    listed = [s for s in prices.closes if prices.on(s, first)]
    if not listed:
        return None

    def rule(i: int) -> list[str] | None:
        return strongest(prices, days[i]) if i == 0 or days[i].month != days[i - 1].month else None

    equal, equal_units = _follow(prices, cash, lambda i: listed if i == 0 else None)
    ruled, rule_units = _follow(prices, cash, rule)
    moves = {s: prices.on(s, last) / prices.on(s, first) for s in listed}
    count = min(len(listed), half(len(prices.closes)))
    rng = random.Random(seed)
    part = cash / count
    drawn = sorted(sum(moves[s] for s in rng.sample(listed, count)) / count * (1 - min(1.0, _cost(part) / part))
                   for _ in range(_RANDOM_PICKS))

    def pct(x: float) -> float:
        return round((x - 1) * 100, 4)

    return {
        "as_of": last.isoformat(), "days": [d.isoformat() for d in days],
        "equal": [pct(v / cash) for v in equal], "rule": [pct(v / cash) for v in ruled],
        "equal_units": equal_units, "rule_units": rule_units, "moves": {s: pct(m) for s, m in moves.items()},
        "random": [pct(drawn[int(_RANDOM_PICKS * 0.05)]), pct(drawn[int(_RANDOM_PICKS * 0.95)])], "picks": count,
    }


# ── Forecasts ─────────────────────────────────────────────────────────

def _of(events: list[dict[str, Any]], account_id: str, kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["kind"] == kind and e["data"]["account_id"] == account_id]


def forecast_until(events: list[dict[str, Any]], account_id: str, t: Terms) -> str | None:
    """The day a new round of forecasts would be about; None while one is running, or near the end."""
    if not t.companies or t.ended:
        return None
    today = _today()
    made = _of(events, account_id, "forecast")
    if made and made[-1]["data"]["until"] > today.isoformat():
        return None
    until = min(today + timedelta(days=FORECAST_DAYS), date.fromisoformat(t.ends_on))
    return until.isoformat() if (until - today).days >= _MIN_FORECAST_DAYS else None


def record_forecast(account_id: str, odds: dict[str, dict[str, Any]]) -> bool:
    """Write the AI's odds in the log. All companies or nothing, so that none can be skipped to look good."""
    t = terms(account_id)
    with ledger.exclusive() as conn:
        until = forecast_until(ledger.read(conn), account_id, t)
        if until is None or set(odds) != t.companies:
            return False
        ledger.append(conn, "forecast", "assistant", {"account_id": account_id, "until": until, "odds": odds})
    return True


def open_forecasts(events: list[dict[str, Any]], account_id: str) -> list[dict[str, Any]]:
    settled = {e["data"]["forecast"] for e in _of(events, account_id, "forecast_result")}
    return [e for e in _of(events, account_id, "forecast") if e["seq"] not in settled]


def outcome(prices: Prices, made: date, until: date, today: date) -> dict[str, Any] | None:
    """Which companies did better than the list's average, from the first close on or after the day
    of the forecast to the last one up to its end. None when it is too early to tell."""
    days = [d for d in prices.sessions if made <= d <= until]
    if until >= today or len(days) < 2:
        return None
    first, last = days[0], days[-1]
    moves = {s: b / a for s, c in prices.closes.items()
             if c.on(first) and c.on(last) and (a := prices.on(s, first)) and (b := prices.on(s, last))}
    if len(moves) < len(prices.closes) and today - until <= _GIVE_UP:
        return None  # perhaps Yahoo is only down
    if not moves:
        return None
    average = sum(moves.values()) / len(moves)
    return {"beat": {s: moves[s] > average if s in moves else None for s in prices.closes},
            "rule": strongest(prices, first)}


def score(events: list[dict[str, Any]], account_id: str) -> dict[str, Any] | None:
    """How good the settled forecasts were. Odds of exactly 50% take no side."""
    odds = {e["seq"]: e["data"]["odds"] for e in _of(events, account_id, "forecast")}
    results = _of(events, account_id, "forecast_result")
    rows = [(odds[e["data"]["forecast"]][s]["chance"] / 100, beat, s in e["data"]["rule"])
            for e in results for s, beat in e["data"]["beat"].items() if beat is not None]
    if not rows:
        return None
    sided = [(p > 0.5, beat, ruled) for p, beat, ruled in rows if p != 0.5]
    miss = sum((p - beat) ** 2 for p, beat, _ in rows) / len(rows)
    return {"rounds": len(results), "settled": len(rows), "sided": len(sided),
            "right": sum(side == beat for side, beat, _ in sided),
            "rule_right": sum(ruled == beat for _, beat, ruled in sided),
            "better_than_coin_pct": round((1 - miss / 0.25) * 100, 1)}


# ── The hourly job ────────────────────────────────────────────────────

def refresh(market: Any, row: dict[str, Any], events: list[dict[str, Any]], final: bool) -> None:
    """Work out the rivals again and settle forecasts whose day has passed. `final`: the experiment is
    over, so its rivals stay as they are."""
    account_id, listed = row["account_id"], terms(row["account_id"]).companies
    waiting = open_forecasts(events, account_id)
    if final and not waiting:
        return
    first = date.fromisoformat(row["created_at"][:10])
    prices = load_prices(market, listed, row["currency"], first)
    for e in waiting:
        found = outcome(prices, date.fromisoformat(e["created_at"][:10]), date.fromisoformat(e["data"]["until"]), _today())
        if found is None:
            continue
        with ledger.exclusive() as conn:
            if any(o["seq"] == e["seq"] for o in open_forecasts(ledger.read(conn), account_id)):
                ledger.append(conn, "forecast_result", "guard",
                              {"account_id": account_id, "forecast": e["seq"], "until": e["data"]["until"], **found})
    if final or any(not c.days for c in prices.closes.values()):
        return  # an outage must not replace good figures by partial ones
    if any(not c.days for c in prices.fx.values()):
        return
    if found := rivals(prices, row["start_cash"], account_id):
        with get_connection() as conn:
            conn.execute("UPDATE practice_portfolios SET rivals_json = ? WHERE account_id = ?",
                         (json.dumps(found), account_id))


def rival_pct(found: dict[str, Any], which: str, unit: dict[str, float], cash: float) -> float | None:
    """A rival's result at the prices the portfolio itself is valued at."""
    units = found[f"{which}_units"]
    if any(s not in unit for s in units):
        return None
    return (sum(q * unit[s] for s, q in units.items()) / cash - 1) * 100
