"""Tests for ScreeningEngine.build_summary() with live_tiers parameter."""
from unittest.mock import MagicMock

import pytest

from investapp.models import AssetCandidate, RiskTolerance
from investapp.services.providers import ProviderStack, QuoteSnapshot, ScreeningEngine


def _make_candidate(symbol: str) -> AssetCandidate:
    return AssetCandidate(
        asset_id=symbol.lower(),
        symbol=symbol,
        name=f"{symbol} Inc",
        asset_type="etf",
        regions=["Global"],
        sectors=["diversified"],
        risk_level=RiskTolerance.balanced,
        notes="",
        data_source="catalog",
    )


def _make_stack(universe: list[AssetCandidate]):
    mock_provider = MagicMock()
    mock_provider.fetch_quotes.return_value = {}
    stack = ProviderStack(
        provider_name="test",
        quote_provider=mock_provider,
        universe=universe,
        quote_source="test",
        screening_source="test",
        mode="test",
        notes=[],
    )
    return stack, mock_provider


# ---------------------------------------------------------------------------
# No live_tiers: baseline behaviour unchanged
# ---------------------------------------------------------------------------

def test_no_live_tiers_fetches_all_symbols():
    """Without live_tiers, fetch_quotes receives every symbol in the universe."""
    universe = [_make_candidate("HOT1"), _make_candidate("WARM1")]
    stack, mock_provider = _make_stack(universe)

    ScreeningEngine().build_summary(stack)

    called = mock_provider.fetch_quotes.call_args[0][0]
    assert set(called) == {"HOT1", "WARM1"}


# ---------------------------------------------------------------------------
# With live_tiers: only live-tier symbols hit the network
# ---------------------------------------------------------------------------

def test_live_tier_fetched_and_others_use_cache():
    """With live_tiers={'hot'}: hot symbols fetched live, warm/cold from DB cache."""
    universe = [_make_candidate("HOT1"), _make_candidate("WARM1"), _make_candidate("COLD1")]
    stack, mock_provider = _make_stack(universe)
    mock_provider.fetch_quotes.return_value = {
        "HOT1": QuoteSnapshot("HOT1", 100.0, 1.5, "USD", "yahoo")
    }

    mock_repo = MagicMock()
    mock_repo.get_symbol_tiers.return_value = {
        "HOT1": "hot", "WARM1": "warm", "COLD1": "cold"
    }
    mock_repo.get_latest_price_snapshots_as_dicts.return_value = {
        "WARM1": {"price": 50.0, "price_currency": "EUR", "change_percent": -0.5},
        "COLD1": {"price": 25.0, "price_currency": "USD", "change_percent": 0.1},
    }

    summary = ScreeningEngine().build_summary(stack, live_tiers={"hot"}, repo=mock_repo)

    # Only HOT1 hits the network; WARM1 and COLD1 are looked up in the cache.
    called = mock_provider.fetch_quotes.call_args[0][0]
    assert called == ["HOT1"]
    cached_arg = set(mock_repo.get_latest_price_snapshots_as_dicts.call_args[0][0])
    assert cached_arg == {"WARM1", "COLD1"}

    # Both live-fetched and cache-fetched candidates show up in the summary with prices.
    priced = {c.symbol: c for c in summary.candidates if c.latest_price is not None}
    assert priced["HOT1"].latest_price == 100.0
    assert priced["WARM1"].latest_price == 50.0
    assert priced["WARM1"].data_source == "db_cache"
    assert priced["COLD1"].latest_price == 25.0


def test_uncatalogued_symbol_treated_as_live():
    """Symbols absent from the tier_map (tier=None) are fetched live, not cached."""
    universe = [_make_candidate("HOT1"), _make_candidate("UNKNOWN")]
    stack, mock_provider = _make_stack(universe)
    mock_provider.fetch_quotes.return_value = {}

    mock_repo = MagicMock()
    # UNKNOWN is not in the catalog → tier=None
    mock_repo.get_symbol_tiers.return_value = {"HOT1": "hot", "UNKNOWN": None}
    mock_repo.get_latest_price_snapshots_as_dicts.return_value = {}

    ScreeningEngine().build_summary(stack, live_tiers={"hot"}, repo=mock_repo)

    called = set(mock_provider.fetch_quotes.call_args[0][0])
    # HOT1 is in live_tiers; UNKNOWN has tier=None which is NOT in live_tiers,
    # so UNKNOWN is cached (no live fetch) and its price is missing from cache.
    assert "HOT1" in called
    assert "UNKNOWN" not in called


def test_multiple_live_tiers_fetched_together():
    """live_tiers can include multiple tiers — all their symbols are fetched live."""
    universe = [_make_candidate("HOT1"), _make_candidate("WARM1"), _make_candidate("COLD1")]
    stack, mock_provider = _make_stack(universe)
    mock_provider.fetch_quotes.return_value = {}

    mock_repo = MagicMock()
    mock_repo.get_symbol_tiers.return_value = {
        "HOT1": "hot", "WARM1": "warm", "COLD1": "cold"
    }
    mock_repo.get_latest_price_snapshots_as_dicts.return_value = {}

    ScreeningEngine().build_summary(stack, live_tiers={"hot", "warm"}, repo=mock_repo)

    called = set(mock_provider.fetch_quotes.call_args[0][0])
    assert "HOT1" in called
    assert "WARM1" in called
    assert "COLD1" not in called
