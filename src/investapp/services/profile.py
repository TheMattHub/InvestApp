from investapp.models import (
    AllocationSlice,
    ExperienceLevel,
    IncomeStability,
    InvestmentHorizon,
    InvestmentObjective,
    LiquidityNeed,
    NotificationPreferences,
    ProfileFitSummary,
    RiskTolerance,
    SuitabilityAssessment,
    SuitabilityProfile,
    TradingStyle,
    UserProfile,
)
from investapp.services.platforms import TRADING_PLATFORM_OPTIONS

AGE_RANGE_OPTIONS = [
    "18-24",
    "25-34",
    "35-44",
    "45-54",
    "55-64",
    "65+",
]

REGION_OPTIONS = ["Europe", "United States", "Asia", "Global", "Emerging Markets"]
SECTOR_OPTIONS = [
    "technology",
    "semiconductors",
    "healthcare",
    "energy",
    "clean-tech",
    "financials",
    "industrials",
    "consumer",
    "dividend",
    "government",
    "corporate",
    "fixed-income",
    "inflation-linked",
    "quality-factor",
]
ASSET_OPTIONS = ["etf", "stock", "bond", "index", "fund"]
EXPERIENCE_OPTIONS = [item.value for item in ExperienceLevel]
INCOME_STABILITY_OPTIONS = [item.value for item in IncomeStability]
LIQUIDITY_NEED_OPTIONS = [item.value for item in LiquidityNeed]
TRADING_PLATFORM_OPTION_VALUES = TRADING_PLATFORM_OPTIONS

TER_LIMIT_OPTIONS = [
    {"value": "", "label": "No limit"},
    {"value": "0.10", "label": "≤ 0.10%  (index-fund grade)"},
    {"value": "0.25", "label": "≤ 0.25%  (low cost)"},
    {"value": "0.50", "label": "≤ 0.50%  (moderate)"},
    {"value": "0.75", "label": "≤ 0.75%  (accept higher fees)"},
]

TRADING_STYLE_OPTIONS = [
    {"value": TradingStyle.long_term_investor.value, "label": "Long-term Investor", "description": "Buy and hold. Ignores daily noise, focuses on profile fit and fundamentals."},
    {"value": TradingStyle.active_trader.value, "label": "Active Trader", "description": "Momentum-aware. Tracks intraday moves, entry points, and news flow more aggressively."},
]


CORE_ALLOCATIONS: dict[RiskTolerance, list[AllocationSlice]] = {
    RiskTolerance.conservative: [
        AllocationSlice(
            sleeve="bonds",
            target_weight=60,
            rationale="Stability is the main priority for a conservative profile.",
        ),
        AllocationSlice(
            sleeve="global_equities",
            target_weight=25,
            rationale="A smaller growth sleeve supports long-term compounding.",
        ),
        AllocationSlice(
            sleeve="cash_or_short_duration",
            target_weight=15,
            rationale="Liquidity helps absorb volatility and preserve flexibility.",
        ),
    ],
    RiskTolerance.balanced: [
        AllocationSlice(
            sleeve="global_equities",
            target_weight=55,
            rationale="Balanced profiles can carry meaningful equity exposure.",
        ),
        AllocationSlice(
            sleeve="bonds",
            target_weight=30,
            rationale="Fixed income keeps the portfolio grounded during drawdowns.",
        ),
        AllocationSlice(
            sleeve="cash_or_short_duration",
            target_weight=15,
            rationale="A small buffer improves resilience and opportunity-readiness.",
        ),
    ],
    RiskTolerance.growth: [
        AllocationSlice(
            sleeve="global_equities",
            target_weight=70,
            rationale="Growth-oriented users benefit from a larger equity core.",
        ),
        AllocationSlice(
            sleeve="bonds",
            target_weight=20,
            rationale="Some ballast still helps manage volatility and rebalancing.",
        ),
        AllocationSlice(
            sleeve="cash_or_short_duration",
            target_weight=10,
            rationale="A smaller reserve supports tactical flexibility.",
        ),
    ],
    RiskTolerance.aggressive: [
        AllocationSlice(
            sleeve="global_equities",
            target_weight=80,
            rationale="Aggressive profiles usually accept high equity exposure.",
        ),
        AllocationSlice(
            sleeve="bonds",
            target_weight=10,
            rationale="A limited stabilizer still reduces concentration risk.",
        ),
        AllocationSlice(
            sleeve="cash_or_short_duration",
            target_weight=10,
            rationale="Even aggressive plans benefit from a reserve sleeve.",
        ),
    ],
}


def _risk_from_score(score: int) -> RiskTolerance:
    if score < 35:
        return RiskTolerance.conservative
    if score < 55:
        return RiskTolerance.balanced
    if score < 75:
        return RiskTolerance.growth
    return RiskTolerance.aggressive


def _build_investor_style(profile: UserProfile, recommended_risk: RiskTolerance) -> str:
    horizon_label = profile.investment_horizon.value.replace("_", " ")
    return f"{recommended_risk.value.title()} {horizon_label} investor plan"


def _build_watchlist_themes(profile: UserProfile) -> list[str]:
    themes = list(profile.preferred_sectors)

    if InvestmentObjective.wealth_growth in profile.objectives:
        themes.append("long-term growth")
    if InvestmentObjective.income in profile.objectives or profile.dividend_preference:
        themes.append("income and dividends")
    if InvestmentObjective.inflation_protection in profile.objectives:
        themes.append("inflation resilience")
    if InvestmentObjective.diversification in profile.objectives:
        themes.append("broad diversification")
    if profile.esg_preference:
        themes.append("esg aligned ideas")

    if not themes:
        themes.extend(["broad market exposure", "portfolio stabilizers"])

    return list(dict.fromkeys(themes))


def _build_satellite_allocations(
    profile: UserProfile,
    recommended_risk: RiskTolerance,
) -> list[AllocationSlice]:
    satellites = [
        AllocationSlice(
            sleeve="themes_and_sectors",
            target_weight=15,
            rationale="Satellite ideas let the user express convictions without replacing the core.",
        ),
        AllocationSlice(
            sleeve="income_or_inflation_hedges",
            target_weight=10,
            rationale="Secondary sleeves can address cash-flow or inflation concerns.",
        ),
    ]

    if recommended_risk == RiskTolerance.conservative:
        satellites[0] = AllocationSlice(
            sleeve="themes_and_sectors",
            target_weight=10,
            rationale="Conservative profiles should keep thematic risk contained.",
        )

    return satellites


class ProfileService:
    def normalize_profile(self, profile: UserProfile) -> UserProfile:
        updates: dict[str, object] = {}

        if not hasattr(profile, "notification_preferences"):
            updates["notification_preferences"] = NotificationPreferences()
        if not hasattr(profile, "suitability_profile"):
            updates["suitability_profile"] = SuitabilityProfile()
        if not hasattr(profile, "max_ter_pct"):
            updates["max_ter_pct"] = None

        if not updates:
            return profile

        return profile.model_copy(update=updates)

    def default_profile(self) -> UserProfile:
        return UserProfile(
            display_name="Marco",
            age_range="35-44",
            country="Italy",
            base_currency="EUR",
            lump_sum_amount=12000,
            monthly_budget=600,
            risk_tolerance=RiskTolerance.balanced,
            investment_horizon=InvestmentHorizon.long,
            objectives=[
                InvestmentObjective.wealth_growth,
                InvestmentObjective.diversification,
            ],
            preferred_regions=["Europe", "United States"],
            preferred_sectors=["technology"],
            preferred_assets=["etf", "stock", "bond"],
            trading_platforms=["degiro", "fineco"],
            excluded_sectors=["tobacco"],
            dividend_preference=False,
            esg_preference=True,
            suitability_profile=SuitabilityProfile(
                investing_experience=ExperienceLevel.intermediate,
                income_stability=IncomeStability.stable,
                emergency_fund_months=6,
                liquidity_need=LiquidityNeed.medium,
                max_drawdown_comfort=25,
                needs_portfolio_income=False,
            ),
            notification_preferences=NotificationPreferences(
                email_enabled=False,
                telegram_enabled=False,
                daily_digest_enabled=True,
                instant_alerts_enabled=True,
            ),
        )

    def summarize_fit(self, profile: UserProfile) -> ProfileFitSummary:
        profile = self.normalize_profile(profile)
        suitability_assessment = self.build_suitability_assessment(profile)
        target_risk = suitability_assessment.recommended_risk_tolerance
        return ProfileFitSummary(
            investor_style=_build_investor_style(profile, target_risk),
            suitability_assessment=suitability_assessment,
            core_allocations=CORE_ALLOCATIONS[target_risk],
            satellite_allocations=_build_satellite_allocations(profile, target_risk),
            watchlist_themes=_build_watchlist_themes(profile),
            recommended_channels=["email", "telegram"],
        )

    def build_suitability_assessment(
        self,
        profile: UserProfile,
    ) -> SuitabilityAssessment:
        profile = self.normalize_profile(profile)
        suitability = profile.suitability_profile
        score = self._risk_capacity_score(profile)
        recommended_risk = _risk_from_score(score)
        notes = self._suitability_notes(profile, suitability, score, recommended_risk)

        return SuitabilityAssessment(
            risk_capacity_score=score,
            recommended_risk_tolerance=recommended_risk,
            liquidity_posture=self._liquidity_posture(suitability),
            notes=notes,
        )

    def _risk_capacity_score(self, profile: UserProfile) -> int:
        suitability = profile.suitability_profile
        score = {
            RiskTolerance.conservative: 20,
            RiskTolerance.balanced: 45,
            RiskTolerance.growth: 65,
            RiskTolerance.aggressive: 80,
        }[profile.risk_tolerance]

        score += {"short": -15, "medium": 0, "long": 10}[profile.investment_horizon.value]
        score += {
            "18-24": 6,
            "25-34": 5,
            "35-44": 3,
            "45-54": 0,
            "55-64": -7,
            "65+": -15,
        }.get(profile.age_range, 0)
        score += {
            ExperienceLevel.beginner: -4,
            ExperienceLevel.intermediate: 2,
            ExperienceLevel.advanced: 6,
        }[suitability.investing_experience]
        score += {
            IncomeStability.variable: -8,
            IncomeStability.stable: 0,
            IncomeStability.very_stable: 6,
        }[suitability.income_stability]
        score += {
            LiquidityNeed.high: -12,
            LiquidityNeed.medium: -4,
            LiquidityNeed.low: 4,
        }[suitability.liquidity_need]

        if suitability.emergency_fund_months < 3:
            score -= 15
        elif suitability.emergency_fund_months < 6:
            score -= 5
        else:
            score += 5

        if suitability.max_drawdown_comfort < 15:
            score -= 10
        elif suitability.max_drawdown_comfort < 30:
            score -= 2
        elif suitability.max_drawdown_comfort < 45:
            score += 4
        else:
            score += 8

        if suitability.needs_portfolio_income:
            score -= 6
        if profile.dividend_preference:
            score -= 2

        return max(0, min(100, score))

    def _liquidity_posture(self, suitability: SuitabilityProfile) -> str:
        if suitability.liquidity_need == LiquidityNeed.high:
            return "Keep a larger cash and short-duration sleeve available."
        if suitability.emergency_fund_months < 6:
            return "Build more liquidity before leaning further into higher-volatility ideas."
        return "Current liquidity inputs support a medium to long-term investing posture."

    def _suitability_notes(
        self,
        profile: UserProfile,
        suitability: SuitabilityProfile,
        score: int,
        recommended_risk: RiskTolerance,
    ) -> list[str]:
        notes: list[str] = []

        if recommended_risk != profile.risk_tolerance:
            notes.append(
                "Your questionnaire answers suggest a different risk posture than the one you selected manually."
            )

        if suitability.emergency_fund_months < 6:
            notes.append(
                "Emergency reserves are still thin, so the plan should keep more flexibility and less forced risk."
            )

        if suitability.liquidity_need == LiquidityNeed.high:
            notes.append(
                "High liquidity needs make broad ETFs and short-duration instruments a better default than concentrated positions."
            )

        if suitability.needs_portfolio_income:
            notes.append(
                "Income needs tilt the plan toward dividend or bond sleeves even when growth remains a core objective."
            )

        if score >= 75:
            notes.append(
                "Your inputs support a high-equity plan, but diversification still matters more than picking only thematic winners."
            )
        elif score <= 35:
            notes.append(
                "Your inputs point toward a more defensive plan, so stability and cash-flow matter more than chasing momentum."
            )

        if not notes:
            notes.append(
                "The current questionnaire answers and stated goals are reasonably aligned with the recommended allocation mix."
            )

        return notes
