"""Share splits: found through Yahoo, settled by the user.

Whether a recorded number of shares already counts a split can't be told from the record: a broker
shows old purchases in today's shares. So nothing changes by itself. The user picks the number of
shares the broker shows, and each split becomes one entry in the record. Such an entry exists once
per asset and day, and deleting it brings the question back.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from investapp.models import PendingSplit, SplitChoice, Transaction, TransactionInput
from investapp.services.providers import YahooQuoteProvider
from investapp.services.transactions import TransactionError, TransactionService, position
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

_SAME_SPLIT = 10  # days between two sources' dates for one split
_SETTLING = 5  # days until Yahoo surely shows older closes in new shares
_AT_ONCE = 3  # assets checked while the user waits


def _fetch_splits(symbol: str, start: str) -> dict[str, tuple[float, float]] | None:
    return YahooQuoteProvider().fetch_splits(symbol, start)


def _fetch_prices(symbol: str, start: str, end: str) -> list[dict]:
    return YahooQuoteProvider().fetch_historical_prices(symbol, start, end)


def _counted_from(t: Transaction) -> str:
    """The day whose shares the entry is in; for an undated one, the day it was entered."""
    return (t.traded_at or t.created_at)[:10]


def _days_apart(a: str, b: str) -> int:
    return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)


def _open(repo: AppRepository, profile_id: str) -> dict[str, tuple[PendingSplit, list[dict]]]:
    """Per owned asset, the question to ask and the splits it is about, oldest first."""
    splits: dict[str, list[dict]] = defaultdict(list)
    for s in repo.get_splits():
        splits[s["symbol"]].append(s)
    if not splits:
        return {}
    held = repo.get_all_holding_metadata(profile_id)
    service = TransactionService()
    out = {}
    for entry in repo.get_watchlist(profile_id):
        if entry.entry_id not in held or entry.symbol not in splits:
            continue
        record = [t for t in service.list(profile_id, entry.symbol) if t.kind in ("buy", "sell", "split")]
        settled = [t.traded_at for t in record if t.kind == "split"]
        trades = [_counted_from(t) for t in record if t.kind != "split"]
        missing = [s for s in splits[entry.symbol]
                   if any(day < s["split_on"] for day in trades)
                   and not any(_days_apart(day, s["split_on"]) <= _SAME_SPLIT for day in settled)]
        choices: list[SplitChoice] = []
        for count in range(len(missing), -1, -1):
            try:
                quantity = position(
                    [*record, *(_stored(t, i) for i, t in enumerate(_entries(entry.symbol, missing, count)))]
                ).quantity
            except TransactionError:
                continue  # with these splits, more would have been sold than owned
            if not any(abs(c.quantity - quantity) < 1e-6 for c in choices):
                choices.append(SplitChoice(count=count, quantity=round(quantity, 8)))
        if len(choices) > 1:
            out[entry.symbol] = PendingSplit(
                symbol=entry.symbol, name=entry.name, choices=choices,
                splits=[f"{_ratio(s)} on {s['split_on']}" for s in missing]), missing
    return out


@dataclass(frozen=True)
class Known:
    """A split that matters for the recorded trades of an asset."""

    day: str
    ratio: float  # new shares for each old one
    counted: float | None  # what the record multiplies earlier trades by; None: not answered yet


def known(repo: AppRepository, symbol: str, profile_id: str = DEFAULT_PROFILE_ID) -> list[Known]:
    """The splits to mind when trades from before them are added. One that is not answered matters
    only when something from before it is recorded; otherwise the question comes afterwards."""
    record = TransactionService().list(profile_id, symbol)
    answered = [t for t in record if t.kind == "split"]
    trades = [_counted_from(t) for t in record if t.kind in ("buy", "sell")]
    found = repo.get_splits(symbol)

    def near(day: str, days: Iterable[str]) -> bool:
        return any(_days_apart(day, d) <= _SAME_SPLIT for d in days)

    out = []
    for t in answered:
        seen = next((s for s in found if near(t.traded_at, [s["split_on"]])), None)
        ratio = seen["new_units"] / seen["old_units"] if seen and t.quantity == 1 else t.quantity
        out.append(Known(t.traded_at[:10], ratio, t.quantity))
    for s in found:
        if not near(s["split_on"], (t.traded_at for t in answered)) and any(d < s["split_on"] for d in trades):
            out.append(Known(s["split_on"], s["new_units"] / s["old_units"], None))
    return out


def _ratio(split: dict) -> str:
    return f"{split['new_units']:g} for {split['old_units']:g}"


def _entries(symbol: str, missing: list[dict], count: int) -> list[TransactionInput]:
    """One entry per split. The latest ``count`` change the number of shares; the earlier ones are
    in the recorded numbers already and only say so."""
    done = len(missing) - count
    return [TransactionInput(
        symbol=symbol, kind="split", traded_at=s["split_on"], source="split", note=_ratio(s),
        quantity=1 if i < done else s["new_units"] / s["old_units"]) for i, s in enumerate(missing)]


def _stored(t: TransactionInput, tx_id: int) -> Transaction:
    return Transaction.model_construct(**t.model_dump(), tx_id=tx_id, profile_id="", created_at="",
                                       fx_rate=None, fx_date=None, fx_pair=None)


def pending(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> list[PendingSplit]:
    return [question for question, _ in _open(repo, profile_id).values()]


def entries_for(repo: AppRepository, symbol: str, choice: SplitChoice,
                profile_id: str = DEFAULT_PROFILE_ID) -> list[TransactionInput] | None:
    """What to record for an answer; None when it is no longer one of the choices."""
    question, missing = _open(repo, profile_id).get(symbol, (None, []))
    if question is None or choice not in question.choices:
        return None
    return _entries(symbol, missing, choice.count)


def check(repo: AppRepository, symbols: Iterable[str] | None = None,
          profile_id: str = DEFAULT_PROFILE_ID) -> None:
    """Look for splits of followed assets, and download again the prices stored in old shares.
    An asset Yahoo doesn't answer for is tried again the next day."""
    wanted = None if symbols is None else set(symbols)
    first: dict[str, str] = {}
    for t in TransactionService().list(profile_id):
        first[t.symbol] = min(first.get(t.symbol, "9999"), _counted_from(t))
    for entry in repo.get_watchlist(profile_id):
        symbol = entry.symbol
        if wanted is not None and symbol not in wanted:
            continue
        fix_prices(repo, symbol, first.get(symbol, entry.added_at[:10]))


def fix_prices(repo: AppRepository, symbol: str, since: str = "9999") -> None:
    """Look for splits of one asset since that day or its first stored price, and download again the
    prices stored in old shares."""
    today = datetime.now(UTC).date()
    oldest = repo.get_earliest_recorded_date(symbol)
    start = min(since, oldest or "9999")
    if start >= today.isoformat():
        return
    found = _fetch_splits(symbol, start)
    if found:
        repo.save_splits(symbol, found)
    unfixed = [s for s in repo.get_splits(symbol) if not s["prices_fixed"]]
    if not unfixed:
        return
    latest = unfixed[-1]["split_on"]
    if oldest and oldest < latest:
        prices = _fetch_prices(symbol, oldest, today.isoformat())
        if not prices:
            return
        repo.replace_prices_before(symbol, latest, prices)
    repo.mark_split_prices_fixed(symbol, (today - timedelta(days=_SETTLING)).isoformat())


def check_soon(repo: AppRepository, symbols: list[str], profile_id: str = DEFAULT_PROFILE_ID) -> None:
    """After a change to the record. Never raises; a long list is checked in the background."""
    def run() -> None:
        try:
            check(repo, symbols, profile_id)
        except Exception:
            logger.warning("Could not check for share splits; the daily job will", exc_info=True)

    if len(symbols) <= _AT_ONCE:
        run()
    else:
        threading.Thread(target=run, name="split-check", daemon=True).start()


def run_daily() -> None:
    check(AppRepository())
