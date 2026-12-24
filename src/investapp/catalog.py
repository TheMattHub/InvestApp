"""Asset universe entry point.

The historical ``LIVE_CATALOG`` / ``EXPANDED_LIVE_CATALOG`` Python literals have
been replaced by a CSV-driven loader (``UniverseLoader``). The active universe
is whatever sits in ``data/universes/*.csv`` at startup — currently ~800 symbols
spanning the S&P 500, FTSE MIB, major European blue chips, and a curated ETF
selection (US-listed + UCITS).

Broker-coverage constants remain here because they are referenced by other
modules and by the loader's default-platform logic.
"""
from functools import lru_cache

from investapp.models import AssetCandidate
from investapp.services.universe_loader import load_universe as _load_universe

WIDE_BROKER_COVERAGE = [
    "degiro",
    "interactive_brokers",
    "fineco",
    "trading_212",
    "scalable_capital",
    "directa",
    "euromobiliare",  # CREDEM full brokerage: European stocks, ETFs, bonds
]
US_STOCK_COVERAGE = [
    "interactive_brokers",
    "fineco",
    "trading_212",
    "etoro",
    "directa",
]
ETF_COVERAGE = [
    "degiro",
    "interactive_brokers",
    "fineco",
    "trading_212",
    "scalable_capital",
    "directa",
    "euromobiliare",
    "moneyfarm",
]
INDEX_TRACKER_COVERAGE = [
    "degiro",
    "interactive_brokers",
    "fineco",
    "scalable_capital",
    "euromobiliare",
]
BOND_COVERAGE = [
    "degiro",
    "interactive_brokers",
    "fineco",
    "trading_212",
    "scalable_capital",
    "directa",
    "euromobiliare",
    "moneyfarm",
]


@lru_cache(maxsize=1)
def _load_active_cached() -> list[AssetCandidate]:
    """Load the active universe from DB, falling back to CSV if catalog is empty."""
    from investapp.storage import AppRepository
    rows = AppRepository().load_active_catalog()
    if rows:
        return rows
    return _load_universe()


def load_universe() -> list[AssetCandidate]:
    """Return the active asset universe (DB-backed when catalog is seeded, CSV fallback)."""
    return list(_load_active_cached())


@lru_cache(maxsize=1)
def _load_catalog_cached() -> list[AssetCandidate]:
    """Load the full catalog from DB, falling back to CSV if catalog is empty."""
    from investapp.storage import AppRepository
    rows = AppRepository().load_full_catalog()
    if rows:
        return rows
    return _load_universe()


def load_catalog() -> list[AssetCandidate]:
    """Return the full asset catalog (all verified entries).

    Reads from the asset_catalog DB table when seeded; falls back to CSV universe
    if the catalog hasn't been seeded yet (e.g. fresh install before build_catalog.py).
    Call _load_catalog_cached.cache_clear() to invalidate after a catalog rebuild.
    """
    return list(_load_catalog_cached())


def by_symbol(assets: list[AssetCandidate]) -> dict[str, AssetCandidate]:
    """Upper-case symbol -> asset. US listings also answer to their plain ticker: the lists say
    ``AAPL.US`` where people, brokers and Yahoo say ``AAPL``."""
    index = {a.symbol.upper(): a for a in assets}
    for symbol, asset in list(index.items()):
        if symbol.endswith(".US"):
            index.setdefault(symbol.removesuffix(".US"), asset)
    return index


@lru_cache(maxsize=1)
def _load_symbol_index_cached() -> dict[str, AssetCandidate]:
    return by_symbol(_load_catalog_cached())


def symbol_index() -> dict[str, AssetCandidate]:
    """`by_symbol` of the whole catalog. Read only: it is shared."""
    return _load_symbol_index_cached()


def canonical_symbol(symbol: str) -> str:
    """The catalog's spelling of a typed ticker, or the ticker unchanged when it is not listed."""
    asset = _load_symbol_index_cached().get(symbol.strip().upper())
    return asset.symbol if asset else symbol.strip()


def clear_caches() -> None:
    """After any change to the catalog: everything that remembers its rows."""
    import investapp.services.portfolio as portfolio

    _load_catalog_cached.cache_clear()
    _load_active_cached.cache_clear()
    _load_symbol_index_cached.cache_clear()
    portfolio._catalog_index.cache_clear()
    portfolio._catalog_by_symbol.cache_clear()
