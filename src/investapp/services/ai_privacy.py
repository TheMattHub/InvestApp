"""Privacy guard: cloud AI providers never receive amounts, quantities or cash.

Task 10's AI client calls check_cloud_request() before every cloud request;
local requests skip it.
"""
import re

from ..models import AiRequest
from ..storage import DEFAULT_PROFILE_ID, AppRepository


class PrivacyViolation(Exception):
    """A cloud AI request would leak personal or portfolio data."""


# Number tokens including grouping/decimal separators ("1,250.50", "1.250,50").
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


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
    """Plausible numeric readings of a token; separators are ambiguous
    ("12,000" is 12000 or 12.0), so over-reading is the safe side here."""
    out = {float(re.sub(r"[.,]", "", token))}  # all separators are grouping
    last = max(token.rfind("."), token.rfind(","))
    if last > 0:  # last separator is the decimal point, earlier ones grouping
        out.add(float(re.sub(r"[.,]", "", token[:last]) + "." + token[last + 1:]))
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
    if forbidden and _leaks(f"{req.system}\n{req.prompt}", {round(v, 2) for v in forbidden}):
        raise PrivacyViolation("request text contains a holding quantity or amount")
