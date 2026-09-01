from investapp.models import (
    ExperienceLevel,
    IncomeStability,
    InvestmentHorizon,
    InvestmentObjective,
    LiquidityNeed,
    ProviderStatus,
    RiskTolerance,
    SuitabilityProfile,
    UserProfile,
)
from investapp.services.discovery import DiscoveryService
from investapp.services.monitoring_board import MonitoringBoardService
from investapp.services.profile import ProfileService


def test_monitoring_board_merges_rankings_by_category(monkeypatch) -> None:
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    from investapp.config import get_settings

    get_settings.cache_clear()
    try:
        profile = UserProfile(
            display_name="Matteo",
            age_range="25-34",
            country="Italy",
            base_currency="EUR",
            lump_sum_amount=12000,
            monthly_budget=600,
            risk_tolerance=RiskTolerance.growth,
            investment_horizon=InvestmentHorizon.long,
            objectives=[
                InvestmentObjective.wealth_growth,
                InvestmentObjective.diversification,
            ],
            preferred_regions=["Europe", "United States"],
            preferred_sectors=["technology", "financials", "industrials"],
            preferred_assets=["stock", "etf", "index", "bond"],
            trading_platforms=["fineco", "degiro"],
            suitability_profile=SuitabilityProfile(
                investing_experience=ExperienceLevel.intermediate,
                income_stability=IncomeStability.stable,
                emergency_fund_months=6,
                liquidity_need=LiquidityNeed.medium,
                max_drawdown_comfort=30,
                needs_portfolio_income=False,
            ),
        )

        profile_summary = ProfileService().summarize_fit(profile)
        discovery_summary = DiscoveryService().get_summary(profile=profile)
        board = MonitoringBoardService().build_board(
            profile=profile,
            profile_summary=profile_summary,
            discovery_summary=discovery_summary,
        )

        assert isinstance(board.provider_status, ProviderStatus)
        assert board.overall
        assert board.overall[0].overall_rank == 1
        assert board.categories
        assert any(category.category_label == "Stocks" for category in board.categories)
        first_category = next(category for category in board.categories if category.entries)
        assert first_category.entries[0].category_rank == 1
        assert first_category.entries[0].recommendation.candidate.asset_type == first_category.asset_type
        assert first_category.entries[0].recommendation.platform_availability is not None
    finally:
        get_settings.cache_clear()
