"""Single bonds, such as a BTP: found by ISIN, with prices the person types in.

A bond has no ticker, so its symbol is its ISIN. The market quotes it in percent of its nominal value.
The app keeps nominal as the quantity and stores prices per 1 of nominal (101.08% is 1.0108), so that
quantity times price is money, as for every other asset. Percent exists only where a person types or
reads a price: `unit_price` and `price_text` here, `_inPercent` on the page.

No free source of bond prices allows this use, so `save_price` stores what the person reads at their
broker, with its day. Interest accrued since the last coupon is not counted.
"""
from __future__ import annotations

from datetime import UTC, date, datetime

from investapp.catalog import symbol_index
from investapp.services import listings
from investapp.storage import AppRepository

SOURCE = "typed"
OLD_AFTER_DAYS = 31  # a price older than this is pointed out
_PERCENT_FROM = 10.0  # no bond is worth ten times its nominal, so a larger number is a percentage


def in_percent(symbol: str, asset_type: str = "") -> bool:
    """Whether this is a single bond, quoted in percent. The type is looked up when it isn't given."""
    symbol = symbol.upper()
    if not listings.valid_isin(symbol):
        return False
    if not asset_type:
        known = symbol_index().get(symbol)
        asset_type = known.asset_type if known else (listings.get(symbol) or {}).get("type", "")
    return asset_type == "bond"


def unit_price(symbol: str, price: float | None, asset_type: str = "") -> float | None:
    """A price from a sentence or a file, per 1 of nominal. A price below 10 is taken as that already."""
    if price is not None and price >= _PERCENT_FROM and in_percent(symbol, asset_type):
        return round(price / 100, 8)
    return price


def is_wrong(symbol: str, price: float | None, asset_type: str = "") -> bool:
    """A percentage that was about to be stored as money."""
    return price is not None and price >= _PERCENT_FROM and in_percent(symbol, asset_type)


def price_text(symbol: str, price: float, currency: str | None, asset_type: str = "") -> str:
    from investapp.services.assistant.changes import number_text

    if in_percent(symbol, asset_type):
        return f"{number_text(price * 100)}%"
    return f"{number_text(price)} {currency or ''}".rstrip()


def maturity(symbol: str) -> date | None:
    known = listings.get(symbol) if listings.valid_isin(symbol.upper()) else None
    return date.fromisoformat(known["maturity"]) if known and known.get("maturity") else None


def is_old(day: str | None) -> bool:
    return bool(day) and (datetime.now(UTC).date() - date.fromisoformat(day[:10])).days > OLD_AFTER_DAYS


def save_price(repo: AppRepository, symbol: str, percent: float, day: date, currency: str) -> None:
    repo.bulk_save_price_snapshots([{
        "symbol": symbol, "recorded_at": day.isoformat(), "price": round(percent / 100, 8),
        "price_currency": currency, "change_percent": None, "data_source": SOURCE}])
