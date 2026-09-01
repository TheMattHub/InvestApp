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
from investapp.services.discovery import DiscoveryService
from investapp.services.providers import ProviderRegistry


def test_provider_registry_multi_is_default_for_unknown() -> None:
    stack = ProviderRegistry().resolve("not-a-real-mode")

    assert stack.provider_name == "multi"
    assert stack.quote_source == "composite"
    assert len(stack.universe) > 100


def test_fred_parser_accepts_both_date_column_names(monkeypatch) -> None:
    """Regression pin for the FRED CSV column rename (DATE → observation_date).

    FRED renamed the date column in 2024; the parser silently returned empty data
    because it only looked up "DATE". The fix accepts either column name — this
    test pins both code paths so a future rename or a regression fails loudly.
    """
    import httpx
    from investapp.services.macro import FREDMacroProvider

    canned_responses = {
        # Current FRED format (observation_date).
        "FEDFUNDS": "observation_date,FEDFUNDS\n2024-01-01,5.33\n2024-02-01,5.40\n",
        # Legacy FRED format (DATE) — still supported by the fallback.
        "DGS10": "DATE,DGS10\n2024-01-01,4.05\n2024-02-01,4.10\n",
        # The rest return empty so _fetch_series returns None for them.
        "DGS2": "",
        "CPIAUCSL": "",
        "VIXCLS": "",
    }

    class _FakeResponse:
        def __init__(self, text: str) -> None:
            self.text = text

        def raise_for_status(self) -> None:
            pass

    def _fake_get(self, url, params=None, **_kwargs):
        series_id = (params or {}).get("id", "")
        return _FakeResponse(canned_responses.get(series_id, ""))

    monkeypatch.setattr(httpx.Client, "get", _fake_get)

    points = FREDMacroProvider().fetch()

    by_name = {p.name: p for p in points}
    # observation_date column parsed.
    fedfunds = by_name["Fed Funds Rate"]
    assert fedfunds.value == "5.40"
    assert fedfunds.date == "2024-02-01"
    assert fedfunds.source == "FRED"
    # Legacy DATE column still parsed.
    dgs10 = by_name["US 10Y Treasury Yield"]
    assert dgs10.value == "4.10"
    assert dgs10.date == "2024-02-01"


def test_discovery_summary_filters_candidates_for_profile(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "discovery-test.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    from investapp.config import get_settings
    from investapp.storage import init_db

    get_settings.cache_clear()
    try:
        init_db()
        profile = UserProfile(
            display_name="Matteo",
            age_range="25-34",
            country="Italy",
            base_currency="EUR",
            lump_sum_amount=10000,
            monthly_budget=500,
            risk_tolerance=RiskTolerance.balanced,
            investment_horizon=InvestmentHorizon.long,
            objectives=[InvestmentObjective.wealth_growth],
            preferred_regions=["Europe"],
            preferred_sectors=["technology"],
            preferred_assets=["etf", "stock"],
            suitability_profile=SuitabilityProfile(
                investing_experience=ExperienceLevel.intermediate,
                income_stability=IncomeStability.stable,
                emergency_fund_months=6,
                liquidity_need=LiquidityNeed.medium,
                max_drawdown_comfort=25,
                needs_portfolio_income=False,
            ),
        )

        summary = DiscoveryService().get_summary(profile=profile)

        assert summary.provider_status.provider_name == "demo"
        assert summary.universe_size >= summary.screened_count >= 1
        assert all(
            candidate.asset_type in {"etf", "stock"} for candidate in summary.candidates
        )
    finally:
        get_settings.cache_clear()
