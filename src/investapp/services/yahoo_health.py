"""What Yahoo last refused, so the app can say so instead of showing silent gaps.

Process-wide on purpose: several providers call Yahoo, and a refusal applies to this computer's
address, not to one provider. Nothing is stored; the next fetch after a restart finds out again.
"""
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from investapp.config import get_settings

# Yahoo is reachable but will not serve us: bad or missing token, blocked address, rate limit.
REFUSAL_STATUS = frozenset({401, 403, 429})
TOO_MANY_REQUESTS = 429

# After a refused login token, wait before asking again: every caller would otherwise repeat the
# request that Yahoo is already limiting.
TOKEN_PAUSE_S = 15 * 60

QUOTES = "quotes"
PRICES = "prices"
FUNDAMENTALS = "fundamentals"


class YahooRefused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"Yahoo refused the request (HTTP {status})")
        self.status = status


@dataclass(frozen=True)
class _Refusal:
    status: int
    at: float
    refused: int
    total: int


_lock = threading.Lock()
_refusals: dict[str, _Refusal] = {}
_token_refused: tuple[int, float] | None = None  # (status, time.monotonic())


def report(area: str, status: int | None, refused: int = 0, total: int = 0) -> None:
    """Record the outcome of one fetch: a refusal status, or None once Yahoo has answered."""
    with _lock:
        if status is None:
            _refusals.pop(area, None)
        else:
            _refusals[area] = _Refusal(status, time.time(), refused, total)


def token_refused(status: int) -> None:
    global _token_refused
    with _lock:
        _token_refused = (status, time.monotonic())


def token_refusal() -> int | None:
    """Status of a login-token refusal that is still being waited out, else None."""
    with _lock:
        if _token_refused is None or time.monotonic() - _token_refused[1] >= TOKEN_PAUSE_S:
            return None
        return _token_refused[0]


def reset() -> None:
    global _token_refused
    with _lock:
        _refusals.clear()
        _token_refused = None


def warnings() -> list[str]:
    """Plain sentences for the UI, one per kind of data Yahoo is refusing."""
    with _lock:
        refusals = dict(_refusals)
    out: list[str] = []
    if quotes := refusals.get(QUOTES):
        out.append(f"Yahoo is refusing live quotes ({_why(quotes)}). "
                   "Prices come from its price history service instead.")
    if prices := refusals.get(PRICES):
        out.append(f"Yahoo's price history service is refusing requests ({_why(prices)}). "
                   "Some prices are missing or out of date.")
    if funds := refusals.get(FUNDAMENTALS):
        out.append(f"Yahoo refused company data for {funds.refused} of {funds.total} assets "
                   f"({_why(funds)}). Earlier figures are kept.")
    return out


def _why(refusal: _Refusal) -> str:
    reason = ("too many requests" if refusal.status == TOO_MANY_REQUESTS
              else f"access denied, HTTP {refusal.status}")
    try:
        zone = ZoneInfo(get_settings().timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = None  # the computer's own time zone
    return f"{reason}, {datetime.fromtimestamp(refusal.at, tz=zone):%d %b %H:%M}"
