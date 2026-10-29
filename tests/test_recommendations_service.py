"""Unit tests for RecommendationService — scoring, ranking, and filtering."""
import pytest

from investapp.models import (
    AssetCandidate,
    InvestmentHorizon,
    InvestmentObjective,
    NotificationPreferences,
    QuantSignal,
    QuantSignalSet,
    RiskTolerance,
    TradingStyle,
    UserProfile,
)
from investapp.services.profile import ProfileService
from investapp.services.recommendations import QUANT_MAX_POINTS, RecommendationService


def _profile(**overrides) -> UserProfile:
    defaults = dict(
        display_name="Test",
        age_range="35-44",
        country="Italy",
        base_currency="EUR",
        lump_sum_amount=10_000,
        monthly_budget=500,
        risk_tolerance=RiskTolerance.balanced,
        investment_horizon=InvestmentHorizon.long,
        objectives=[InvestmentObjective.wealth_growth, InvestmentObjective.diversification],
        preferred_regions=["Europe", "United States"],
        preferred_sectors=["technology"],
        preferred_assets=["etf", "stock", "bond"],
        notification_preferences=NotificationPreferences(),
        trading_style=TradingStyle.long_term_investor,
    )
    defaults.update(overrides)
    return UserProfile(**defaults)


def _candidate(
    symbol: str = "VWCE",
    asset_type: str = "etf",
    regions: list[str] | None = None,
    sectors: list[str] | None = None,
    risk_level: RiskTolerance = RiskTolerance.balanced,
    themes: list[str] | None = None,
) -> AssetCandidate:
    return AssetCandidate(
        asset_id=f"{symbol}.TEST",
        symbol=symbol,
        name=f"Test Asset {symbol}",
        asset_type=asset_type,
        regions=regions or ["Europe", "United States"],
        sectors=sectors or ["diversified"],
        risk_level=risk_level,
        themes=themes or [],
        notes="",
    )


def test_matching_candidate_is_recommended_with_full_structure() -> None:
    profile = _profile()
    summary = ProfileService().summarize_fit(profile)
    candidate = _candidate(asset_type="etf", regions=["Europe"], sectors=["technology"])

    results = RecommendationService().build_recommendations(profile, summary, [candidate], limit=10)
    assert len(results) == 1
    rec = results[0]
    assert rec.candidate.symbol == "VWCE"
    assert rec.match_score > 0
    assert rec.match_score <= 100
    assert rec.portfolio_role
    assert len(rec.reasons) > 0


def test_score_capped_at_100() -> None:
    profile = _profile(
        esg_preference=True,
        dividend_preference=True,
        preferred_sectors=["technology", "diversified"],
    )
    summary = ProfileService().summarize_fit(profile)
    candidate = _candidate(asset_type="etf", sectors=["diversified"], themes=["esg", "income"])
    results = RecommendationService().build_recommendations(profile, summary, [candidate], limit=10)
    assert all(r.match_score <= 100 for r in results)


def test_wrong_asset_type_excluded() -> None:
    profile = _profile(preferred_assets=["etf"])
    summary = ProfileService().summarize_fit(profile)
    candidate = _candidate(symbol="AAPL", asset_type="stock", sectors=["technology"])

    results = RecommendationService().build_recommendations(profile, summary, [candidate], limit=10)
    if results:
        assert not any("Matches preferred asset type" in r for r in results[0].reasons)


def test_filtering_ranking_and_limit() -> None:
    """Excluded sectors reduce score, results sort descending, limit caps count."""
    profile = _profile(excluded_sectors=["tobacco"])
    summary = ProfileService().summarize_fit(profile)

    candidate_clean = _candidate(symbol="VWCE", sectors=["diversified"], asset_type="etf")
    candidate_tobacco = _candidate(symbol="TABK", sectors=["tobacco"], asset_type="etf")
    service = RecommendationService()

    # Excluded sector reduces score.
    clean = service.build_recommendations(profile, summary, [candidate_clean], limit=10)
    bad = service.build_recommendations(profile, summary, [candidate_tobacco], limit=10)
    assert (clean[0].match_score if clean else 0) > (bad[0].match_score if bad else 0)

    # Sorted descending and limit respected.
    candidates = [
        _candidate(f"SYM{i}", asset_type="etf", sectors=["technology"])
        for i in range(10)
    ]
    limited = service.build_recommendations(profile, summary, candidates, limit=3)
    all_above_threshold = service.build_recommendations(profile, summary, candidates, limit=None)
    scores = [r.match_score for r in limited]
    assert scores == sorted(scores, reverse=True)
    assert len(limited) <= 3
    assert len(all_above_threshold) >= len(limited)


def test_empty_candidate_list_returns_empty() -> None:
    profile = _profile()
    summary = ProfileService().summarize_fit(profile)
    assert RecommendationService().build_recommendations(profile, summary, [], limit=5) == []


def test_dip_bonus_applied_for_active_trader() -> None:
    profile = _profile(trading_style=TradingStyle.active_trader)
    summary = ProfileService().summarize_fit(profile)
    candidate = _candidate(asset_type="etf", sectors=["technology"])

    service = RecommendationService()
    no_dip = service.build_recommendations(
        profile, summary, [candidate], limit=10, price_positions={"VWCE": 0.0}
    )
    dip = service.build_recommendations(
        profile, summary, [candidate], limit=10, price_positions={"VWCE": -5.0}
    )
    score_no_dip = no_dip[0].match_score if no_dip else 0
    score_dip = dip[0].match_score if dip else 0
    assert score_dip >= score_no_dip


def _quant(composite: float | None) -> QuantSignalSet:
    return QuantSignalSet(
        symbol="VWCE",
        signals=[
            QuantSignal(name="momentum", conviction=composite, reason="6-month momentum +25%"),
            QuantSignal(name="quality", conviction=None, reason="not a stock"),
        ],
        composite=composite,
    )


def _score(quant: QuantSignalSet | None) -> tuple[int, list[str]]:
    profile = _profile()
    summary = ProfileService().summarize_fit(profile)
    return RecommendationService()._score_candidate(profile, summary, _candidate(), quant=quant)


def test_quant_composite_adds_and_subtracts_capped_points() -> None:
    base, _ = _score(None)
    assert _score(_quant(1.0))[0] == base + QUANT_MAX_POINTS == base + 8
    assert _score(_quant(-1.0))[0] == base - 8
    assert _score(_quant(None))[0] == base


def test_quant_reasons_only_from_non_abstaining_signals() -> None:
    _, reasons = _score(_quant(0.5))
    assert "6-month momentum +25%" in reasons
    assert "not a stock" not in reasons


def test_quant_signals_exposed_on_recommendation_and_never_push_score_below_zero() -> None:
    profile = _profile()
    summary = ProfileService().summarize_fit(profile)
    quant = {"VWCE": _quant(-1.0)}
    recs = RecommendationService().build_recommendations(
        profile, summary, [_candidate()], limit=10, quant_signals=quant
    )
    assert recs and recs[0].quant_signals == quant["VWCE"]
    assert recs[0].match_score >= 0
