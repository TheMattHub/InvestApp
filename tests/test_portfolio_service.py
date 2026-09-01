"""Unit tests for PortfolioService — holdings enrichment, P&L, allocation breakdown."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.services.portfolio import PortfolioService
from investapp.storage import AppRepository, DEFAULT_PROFILE_ID, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "portfolio.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _add_holding(repo: AppRepository, symbol: str, name: str, entry_price: float, quantity: float,
                  asset_type: str = "etf", regions: list[str] | None = None,
                  sectors: list[str] | None = None) -> int:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID,
        symbol=symbol,
        name=name,
        asset_id=symbol,
        entry_price=entry_price,
        price_currency="EUR",
    )
    assert entry is not None
    repo.save_holding_metadata(
        entry_id=entry.entry_id,
        quantity=quantity,
        is_external=True,
        asset_type=asset_type,
        regions=regions or ["Europe"],
        sectors=sectors or ["diversified"],
    )
    return entry.entry_id


def test_holding_with_metadata_is_included(repo: AppRepository) -> None:
    _add_holding(repo, "CSPX", "iShares Core S&P 500", 500.0, 10.0)
    holdings = PortfolioService().get_enriched_holdings(DEFAULT_PROFILE_ID, repo)
    assert len(holdings) == 1
    assert holdings[0].symbol == "CSPX"
    assert holdings[0].quantity == 10.0


def test_multiple_holdings_all_returned(repo: AppRepository) -> None:
    _add_holding(repo, "CSPX", "iShares S&P 500", 500.0, 5.0)
    _add_holding(repo, "VWCE", "Vanguard All-World", 120.0, 20.0)
    holdings = PortfolioService().get_enriched_holdings(DEFAULT_PROFILE_ID, repo)
    assert len(holdings) == 2


def test_portfolio_summary_with_no_holdings(repo: AppRepository) -> None:
    summary = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings_count == 0
    assert summary.total_cost_basis == 0.0
    assert summary.total_current_value == 0.0
    assert summary.total_unrealized_pnl == 0.0


def test_portfolio_summary_cost_basis_from_entry_price(repo: AppRepository) -> None:
    _add_holding(repo, "CSPX", "iShares S&P 500", 500.0, 10.0)
    summary = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings_count == 1
    assert summary.total_cost_basis == 5_000.0


@pytest.mark.parametrize(
    "entry_price, current_price, expected_pnl, expected_pct",
    [
        (400.0, 500.0, 1_000.0, pytest.approx(25.0)),
        (600.0, 500.0, -1_000.0, pytest.approx(-100 / 6)),
    ],
)
def test_portfolio_summary_pnl_with_price_snapshot(
    repo: AppRepository, entry_price, current_price, expected_pnl, expected_pct
) -> None:
    _add_holding(repo, "CSPX", "iShares S&P 500", entry_price, 10.0)
    repo.save_price_snapshot("CSPX", current_price, "EUR", 1.0, "stooq")

    summary = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo)

    assert summary.total_cost_basis == entry_price * 10
    assert summary.total_current_value == current_price * 10
    assert summary.total_unrealized_pnl == expected_pnl
    assert summary.holdings[0].unrealized_pnl_pct == expected_pct


def test_portfolio_summary_no_price_falls_back_to_cost_basis(repo: AppRepository) -> None:
    _add_holding(repo, "UNKNOWN", "Unknown Asset", 100.0, 5.0)
    summary = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.price_data_coverage == 0
    assert summary.total_unrealized_pnl == 0.0


def test_portfolio_summary_normalizes_gbp_pence_currency(repo: AppRepository) -> None:
    """Yahoo quotes LSE-listed securities in GBp (pence); totals must land in GBP major units,
    not be summed as if GBp were already a whole-currency value."""
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID,
        symbol="SWDA.L",
        name="iShares Core MSCI World UCITS ETF",
        asset_id="SWDA.L",
        entry_price=9800.0,
        price_currency="GBp",
    )
    assert entry is not None
    repo.save_holding_metadata(
        entry_id=entry.entry_id,
        quantity=10.0,
        is_external=True,
        asset_type="etf",
        regions=["Global"],
        sectors=["diversified"],
    )
    repo.save_price_snapshot("SWDA.L", 10856.0, "GBp", -1.0, "yahoo")

    summary = PortfolioService().get_portfolio_summary(DEFAULT_PROFILE_ID, repo)

    # 9800 GBp = 98.00 GBP; 10856 GBp = 108.56 GBP.
    assert summary.total_cost_basis == pytest.approx(980.0)
    assert summary.total_current_value == pytest.approx(1085.6)
    assert summary.holdings[0].price_currency == "GBP"
    assert summary.holdings[0].current_price == pytest.approx(108.56)


def test_allocation_breakdown_empty_portfolio(repo: AppRepository) -> None:
    breakdown = PortfolioService().get_allocation_breakdown(DEFAULT_PROFILE_ID, repo)
    assert breakdown.total_market_value == 0.0
    assert breakdown.by_asset_type == []
    assert breakdown.by_region == []


def test_allocation_breakdown_single_and_split_holdings(repo: AppRepository) -> None:
    # Single holding → 100% allocation to its bucket.
    _add_holding(repo, "CSPX", "iShares S&P 500", 500.0, 10.0,
                  asset_type="etf", regions=["United States"], sectors=["diversified"])

    breakdown = PortfolioService().get_allocation_breakdown(DEFAULT_PROFILE_ID, repo)
    assert len(breakdown.by_asset_type) == 1
    assert breakdown.by_asset_type[0].label == "etf"
    assert breakdown.by_asset_type[0].allocation_pct == pytest.approx(100.0)
    assert breakdown.by_region[0].label == "United States"

    # Add a second holding of equal cost basis → 50/50 split.
    _add_holding(repo, "EUNA", "Euro Bonds", 50.0, 100.0,
                  asset_type="bond", regions=["Europe"])

    breakdown = PortfolioService().get_allocation_breakdown(DEFAULT_PROFILE_ID, repo)
    asset_pcts = {b.label: b.allocation_pct for b in breakdown.by_asset_type}
    assert asset_pcts["etf"] == pytest.approx(50.0)
    assert asset_pcts["bond"] == pytest.approx(50.0)
