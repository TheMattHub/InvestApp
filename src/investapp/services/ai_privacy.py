"""Privacy guard: cloud AI providers never receive amounts, quantities or cash.

Task 10's AI client calls check_cloud_request() before every cloud request;
local requests skip it.
"""
import re

from ..models import AiRequest
from ..storage import DEFAULT_PROFILE_ID, AppRepository


class PrivacyViolation(Exception):
    """A cloud AI request would leak personal or portfolio data."""


# Number tokens. Grouped form first: a thousands separator (. , space, NBSP,
# apostrophe) must be followed by exactly 3 digits, so "3.7" and "0.37" stay
# ordinary decimals while "1,250.50", "1.250,50", "1 250,50", "1'250.50" group.
_NUMBER_RE = re.compile(
    r"(?<!\d)(?:\d{1,3}(?:[.,' \u00a0]\d{3})+(?:[.,]\d+)?(?!\d)|\d+(?:[.,]\d+)?)"
)


def forbidden_numbers(repo: AppRepository, profile_id: str = DEFAULT_PROFILE_ID) -> set[float]:
    """Non-zero amounts that must never reach a cloud prompt.

    Native-currency values only: no FX lookups (no network); an FX-converted
    figure is not what an LLM prompt would be built from.
    """
    values: set[float] = set()
    metadata = repo.get_all_holding_metadata(profile_id)
    for entry in repo.get_watchlist(profile_id):
        meta = metadata.get(entry.entry_id)
        quantity = meta.quantity if meta and meta.quantity else entry.quantity
        if not quantity:
            continue
        values.add(quantity)
        if entry.entry_price:
            values.add(entry.entry_price * quantity)
        snapshot = repo.get_latest_price_snapshot(entry.symbol)
        if snapshot and snapshot.price:
            values.add(snapshot.price * quantity)

    saved = repo.get_profile(profile_id)
    if saved is not None:
        profile = saved[0]
        values.add(profile.lump_sum_amount)
        values.add(profile.monthly_budget)

    return {round(v, 2) for v in values if v}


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


def _leaks(text: str, forbidden: set[float]) -> bool:
    for token in _NUMBER_RE.findall(text):
        for value in _candidates(token):
            if round(value, 2) in forbidden:
                return True
    return False


def check_cloud_request(req: AiRequest, share_weights: bool, forbidden: set[float]) -> None:
    if req.uses_personal_data:
        raise PrivacyViolation("request uses personal data; not allowed on cloud providers")
    if req.uses_portfolio_weights and not share_weights:
        raise PrivacyViolation("portfolio weights are not shared with cloud providers (setting off)")
    # Small whole numbers (< 100) are not matched: share counts like 10 or 37
    # collide with dates, years and percentages and would block nearly every
    # prompt. Fractional values and anything >= 100 are still matched.
    matchable = {round(v, 2) for v in forbidden if v != int(v) or abs(v) >= 100}
    if matchable and _leaks(f"{req.system}\n{req.prompt}", matchable):
        raise PrivacyViolation("request text contains a holding quantity or amount")
