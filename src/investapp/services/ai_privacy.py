"""Privacy guard: cloud AI providers never receive amounts, quantities or cash.

Task 10's AI client calls check_cloud_request() before every cloud request;
local requests skip it.
"""
import re

from ..models import AiRequest
from ..storage import DEFAULT_PROFILE_ID, AppRepository
from .portfolio import PortfolioService, _normalize_money


class PrivacyViolation(Exception):
    """A cloud AI request would leak personal or portfolio data."""


# Number tokens. Grouped form first: a thousands separator (. , space, NBSP,
# apostrophe) must be followed by exactly 3 digits, so "3.7" and "0.37" stay
# ordinary decimals while "1,250.50", "1.250,50", "1 250,50", "1'250.50" group.
_NUMBER_RE = re.compile(
    r"(?<!\d)(?:\d{1,3}(?:[.,' \u00a0]\d{3})+(?:[.,]\d+)?(?!\d)|\d+(?:[.,]\d+)?)"
)


def held_symbols(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> set[str]:
    """Upper-case symbols of holdings (watchlist entries with holding metadata or a quantity)."""
    metadata = repo.get_all_holding_metadata(profile_id)
    return {
        e.symbol.upper() for e in repo.get_watchlist(profile_id)
        if e.entry_id in metadata or e.quantity
    }


def forbidden_numbers(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> set[float]:
    """Non-zero amounts that must never reach a cloud prompt.

    Union of two sources: PortfolioService (the base-currency figures the app shows) and a raw
    watchlist pass (un-normalised native/pence products, entries PortfolioService skips).
    Stored as magnitudes: a loss of -250 must also block "250.00", and the parsed tokens are
    unsigned.
    """
    summary = PortfolioService().get_portfolio_summary(profile_id, repo)
    values: set[float | None] = {
        summary.total_cost_basis, summary.total_current_value, summary.total_unrealized_pnl,
    }
    for h in summary.holdings:
        values.update({h.quantity, h.cost_basis, h.current_value, h.unrealized_pnl})
        if h.entry_price:  # already minor-unit normalised, like the displayed cost
            values.add(h.entry_price * h.quantity)
        snapshot = repo.get_latest_price_snapshot(h.symbol)
        if snapshot and snapshot.price:
            price, _ = _normalize_money(snapshot.price, snapshot.price_currency)
            values.add(price * h.quantity)

    # Raw pass: covers pence products and entries without holding metadata or a price.
    metadata = repo.get_all_holding_metadata(profile_id)
    for entry in repo.get_watchlist(profile_id):
        meta = metadata.get(entry.entry_id)
        qty = (meta.quantity if meta else None) or entry.quantity
        if not qty:
            continue
        values.add(qty)
        if entry.entry_price:
            values.add(entry.entry_price * qty)
        snapshot = repo.get_latest_price_snapshot(entry.symbol)
        if snapshot and snapshot.price:
            values.add(snapshot.price * qty)

    saved = repo.get_profile(profile_id)
    if saved is not None:
        values.update({saved[0].lump_sum_amount, saved[0].monthly_budget})

    return {round(abs(v), 2) for v in values if v}


def _candidates(token: str) -> set[float]:
    """Plausible numeric readings of a token."""
    if re.fullmatch(r"\d+(?:[.,]\d+)?", token) and not re.fullmatch(r"\d{1,3}[.,]\d{3}", token):
        return {float(token.replace(",", "."))}  # plain decimal
    out = {float(re.sub(r"[.,' \u00a0]", "", token))}  # all separators grouping
    last = max(token.rfind("."), token.rfind(","))
    if last > 0:  # last separator is the decimal point, earlier ones grouping
        head = re.sub(r"[.,' \u00a0]", "", token[:last])
        out.add(float(head + "." + token[last + 1:]))
    # A space/NBSP/apostrophe may also just separate two numbers ("10 250"),
    # so read each part on its own too; over-reading is the safe side.
    parts = re.split(r"[' \u00a0]", token)
    if len(parts) > 1:
        for part in parts:
            out |= _candidates(part)
    return out


_UNIT_WORD_RE = re.compile(r"\b(?:shares?|units?|qty|quantity|pcs)\b", re.IGNORECASE)
_CONTEXT_CHARS = 24


def _near_holding_context(text: str, start: int, end: int, held_patterns: list[re.Pattern]) -> bool:
    window = text[max(0, start - _CONTEXT_CHARS): end + _CONTEXT_CHARS]
    return bool(_UNIT_WORD_RE.search(window)) or any(p.search(window) for p in held_patterns)


def _leaks(text: str, large: set[float], small: set[float], held: frozenset[str] | set[str]) -> bool:
    held_patterns = [
        re.compile(rf"(?<![A-Za-z0-9]){re.escape(sym)}(?![A-Za-z0-9])", re.IGNORECASE) for sym in held
    ]
    for m in _NUMBER_RE.finditer(text):
        if text[m.end():m.end() + 1] == "%":
            continue  # a percentage ("12.5%") is not an amount, and weights are sent that way
        values = {round(abs(v), 2) for v in _candidates(m.group())}
        if values & large:
            return True
        if values & small and _near_holding_context(text, m.start(), m.end(), held_patterns):
            return True
    return False


def check_cloud_request(
    req: AiRequest,
    share_weights: bool,
    forbidden: set[float],
    held: frozenset[str] | set[str] = frozenset(),
) -> None:
    if req.uses_personal_data:
        raise PrivacyViolation("request uses personal data; not allowed on cloud providers")
    if req.uses_portfolio_weights and not share_weights:
        raise PrivacyViolation("portfolio weights are not shared with cloud providers (setting off)")
    # Small whole numbers (< 100) such as share counts collide with dates, years and ratios, so
    # they only count as a leak next to a held symbol or a unit word ("7 shares"). Fractional
    # values and anything >= 100 are matched everywhere.
    rounded = {round(abs(v), 2) for v in forbidden}  # callers may pass signed values
    small = {v for v in rounded if v == int(v) and v < 100}
    large = rounded - small
    if rounded and _leaks(f"{req.system}\n{req.prompt}", large, small, held):
        raise PrivacyViolation("request text contains a holding quantity or amount")
