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

    # GBP is not the EUR base, so it needs a rate; 1.0 keeps the pence assertions below simple.
    summary = _fx_service({"GBP": 1.0}).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)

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


# ---------------------------------------------------------------------------
# Base-currency conversion
# ---------------------------------------------------------------------------


class _StubFx:
    """Fixed-rate FX service: base maps to 1.0, currencies without a rate are omitted."""

    def __init__(self, rates: dict[str, float], base: str = "EUR") -> None:
        self._rates = {**rates, base: 1.0}

    def rates_to(self, base: str, currencies: set[str]) -> dict[str, float]:
        return {c: self._rates[c] for c in currencies if c in self._rates}


def _fx_service(rates: dict[str, float], base: str = "EUR") -> PortfolioService:
    return PortfolioService(fx_service_factory=lambda _repo: _StubFx(rates, base))


def _add_priced(repo: AppRepository, symbol: str, currency: str, price: float, qty: float,
                entry_currency: str | None = None, entry_price: float | None = None,
                regions: list[str] | None = None) -> None:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol=symbol, name=symbol, asset_id=symbol,
        entry_price=entry_price if entry_price is not None else price,
        price_currency=currency if entry_currency is None else entry_currency,
    )
    assert entry is not None
    repo.save_holding_metadata(
        entry_id=entry.entry_id, quantity=qty, is_external=True, asset_type="stock",
        regions=regions or ["Europe"], sectors=["diversified"],
    )
    repo.save_price_snapshot(symbol, price, currency, 0.0, "yahoo")


def test_summary_converts_usd_to_eur(repo: AppRepository) -> None:
    _add_priced(repo, "AAA", "EUR", 100.0, 10.0)
    _add_priced(repo, "BBB", "USD", 100.0, 10.0)
    summary = _fx_service({"USD": 0.5}).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.total_current_value == 1500.0
    assert summary.base_currency == "EUR"
    assert summary.unconverted_symbols == []


def test_pence_then_fx(repo: AppRepository) -> None:
    _add_priced(repo, "SWDA.L", "GBp", 1000.0, 1.0)
    summary = _fx_service({"GBP": 1.2}).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings[0].current_value == pytest.approx(12.0)
    assert summary.holdings[0].fx_rate == 1.2


def test_missing_rate_excluded_and_listed(repo: AppRepository) -> None:
    _add_priced(repo, "AAA", "EUR", 100.0, 10.0)
    _add_priced(repo, "0700.HK", "HKD", 300.0, 10.0)
    service = _fx_service({})
    summary = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.total_current_value == 1000.0
    assert summary.total_cost_basis == 1000.0
    assert summary.unconverted_symbols == ["0700.HK"]
    breakdown = service.get_allocation_breakdown(DEFAULT_PROFILE_ID, repo)
    assert breakdown.total_market_value == 1000.0
    assert breakdown.unconverted_symbols == ["0700.HK"]


def test_base_currency_from_profile(repo: AppRepository) -> None:
    from investapp.models import UserProfile

    repo.save_profile(UserProfile(
        display_name="T", age_range="30-39", base_currency="USD",
        risk_tolerance="balanced", investment_horizon="long",
    ))
    _add_priced(repo, "AAA", "EUR", 100.0, 10.0)
    summary = _fx_service({"EUR": 1.1}, base="USD").get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.base_currency == "USD"
    assert summary.total_current_value == pytest.approx(1100.0)


def test_allocation_weights_use_converted_values(repo: AppRepository) -> None:
    _add_priced(repo, "AAA", "EUR", 100.0, 10.0, regions=["Europe"])
    _add_priced(repo, "BBB", "USD", 100.0, 10.0, regions=["United States"])
    context = _fx_service({"USD": 0.5}).build_allocation_context(DEFAULT_PROFILE_ID, repo)
    assert context.region_weights == {"Europe": 66.7, "United States": 33.3}


def test_empty_entry_currency_uses_snapshot_currency(repo: AppRepository) -> None:
    _add_priced(repo, "BBB", "USD", 100.0, 10.0, entry_currency="", entry_price=80.0)
    summary = _fx_service({"USD": 0.5}).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.total_cost_basis == pytest.approx(400.0)
    assert summary.total_current_value == pytest.approx(500.0)


@pytest.mark.parametrize("minor,major", [("GBX", "GBP"), ("ZAc", "ZAR"), ("ILA", "ILS")])
def test_minor_unit_currencies_become_major_units(repo: AppRepository, minor: str, major: str) -> None:
    from investapp.services.portfolio import _normalize_money

    assert _normalize_money(1000.0, minor) == (10.0, major)
    _add_priced(repo, "XYZ", minor, 1000.0, 1.0)
    summary = _fx_service({major: 0.5}).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings[0].current_value == pytest.approx(5.0)
