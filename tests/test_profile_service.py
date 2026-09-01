from investapp.models import (
    ExperienceLevel,
    IncomeStability,
    InvestmentHorizon,
    InvestmentObjective,
    LiquidityNeed,
    RiskTolerance,
    SuitabilityProfile,
    UserProfile,
)
from investapp.services.profile import ProfileService


def test_suitability_assessment_can_reduce_declared_risk() -> None:
    profile = UserProfile(
        display_name="Matteo",
        age_range="25-34",
        country="Italy",
        base_currency="EUR",
        lump_sum_amount=8000,
        monthly_budget=400,
        risk_tolerance=RiskTolerance.aggressive,
        investment_horizon=InvestmentHorizon.long,
        objectives=[InvestmentObjective.wealth_growth],
        preferred_regions=["Europe"],
        preferred_sectors=["technology"],
        preferred_assets=["etf", "stock"],
        suitability_profile=SuitabilityProfile(
            investing_experience=ExperienceLevel.beginner,
            income_stability=IncomeStability.variable,
            emergency_fund_months=1,
            liquidity_need=LiquidityNeed.high,
            max_drawdown_comfort=10,
            needs_portfolio_income=True,
        ),
    )

    summary = ProfileService().summarize_fit(profile)

    assert summary.suitability_assessment.recommended_risk_tolerance in {
        RiskTolerance.conservative,
        RiskTolerance.balanced,
    }
    assert summary.suitability_assessment.risk_capacity_score < 55
    assert summary.core_allocations[0].sleeve in {
        "bonds",
        "global_equities",
    }
    assert summary.suitability_assessment.notes


def test_suitability_assessment_supports_growth_profile() -> None:
    profile = UserProfile(
        display_name="Matteo",
        age_range="25-34",
        country="Italy",
        base_currency="EUR",
        lump_sum_amount=20000,
        monthly_budget=1000,
        risk_tolerance=RiskTolerance.growth,
        investment_horizon=InvestmentHorizon.long,
        objectives=[InvestmentObjective.wealth_growth, InvestmentObjective.diversification],
        preferred_regions=["Europe", "United States"],
        preferred_sectors=["technology", "industrials"],
        preferred_assets=["etf", "stock", "index"],
        suitability_profile=SuitabilityProfile(
            investing_experience=ExperienceLevel.advanced,
            income_stability=IncomeStability.very_stable,
            emergency_fund_months=9,
            liquidity_need=LiquidityNeed.low,
            max_drawdown_comfort=45,
            needs_portfolio_income=False,
        ),
    )

    summary = ProfileService().summarize_fit(profile)

    assert summary.suitability_assessment.recommended_risk_tolerance in {
        RiskTolerance.growth,
        RiskTolerance.aggressive,
    }
    assert summary.suitability_assessment.risk_capacity_score >= 55
    assert summary.investor_style.endswith("investor plan")
