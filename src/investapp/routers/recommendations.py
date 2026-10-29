from fastapi import APIRouter

from investapp.models import (
    LatestRecommendationResponse,
    MonitoringBoardResponse,
    RecommendationPreviewResponse,
    UserProfile,
)
from investapp.services.analysis.views import attach_ai_views
from investapp.services.discovery import DiscoveryService
from investapp.services.monitoring_board import MonitoringBoardService
from investapp.services.portfolio import PortfolioService
from investapp.services.profile import ProfileService
from investapp.services.quant_signals import compute_quant_signals
from investapp.services.recommendations import RecommendationService
from investapp.services.trend import TrendAnalyzer
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])
discovery_service = DiscoveryService()
profile_service = ProfileService()
recommendation_service = RecommendationService()
portfolio_service = PortfolioService()
monitoring_board_service = MonitoringBoardService()
trend_analyzer = TrendAnalyzer()
repository = AppRepository()


@router.post("/preview", response_model=RecommendationPreviewResponse)
def recommendation_preview(
    profile: UserProfile,
    include_portfolio_context: bool = False,
    profile_id: str = DEFAULT_PROFILE_ID,
) -> RecommendationPreviewResponse:
    profile_summary = profile_service.summarize_fit(profile)
    candidates = discovery_service.list_candidates(profile=profile)

    portfolio_context = None
    if include_portfolio_context:
        try:
            repo = AppRepository()
            portfolio_context = portfolio_service.build_allocation_context(profile_id, repo)
            if portfolio_context.total_value == 0:
                portfolio_context = None
        except Exception:
            portfolio_context = None

    trend_contexts = None
    try:
        repo = AppRepository()
        all_trend = trend_analyzer.analyze_all(
            [c.symbol for c in candidates],
            repo,
            trading_style=profile.trading_style,
        )
        if any(tc.days_of_data >= 5 for tc in all_trend.values()):
            trend_contexts = all_trend
    except Exception:
        pass

    try:
        quant_signals = compute_quant_signals([c.symbol for c in candidates], AppRepository())
    except Exception:
        quant_signals = None

    recommendations = recommendation_service.build_recommendations(
        profile=profile,
        profile_summary=profile_summary,
        candidates=candidates,
        portfolio_context=portfolio_context,
        trend_contexts=trend_contexts,
        quant_signals=quant_signals,
    )
    attach_ai_views(repository, recommendations)

    return RecommendationPreviewResponse(
        profile_summary=profile_summary,
        recommendations=recommendations,
    )


@router.get("/latest", response_model=LatestRecommendationResponse)
def latest_recommendation_snapshot() -> LatestRecommendationResponse:
    snapshot = repository.get_latest_snapshot()
    if snapshot is not None:
        attach_ai_views(repository, snapshot.recommendations)
    return LatestRecommendationResponse(snapshot=snapshot)


@router.get("/board", response_model=MonitoringBoardResponse)
def recommendation_board() -> MonitoringBoardResponse:
    stored_profile = repository.get_profile()
    profile = stored_profile[0] if stored_profile is not None else profile_service.default_profile()
    profile_summary = profile_service.summarize_fit(profile)
    discovery_summary = discovery_service.get_summary(profile=profile)
    board = monitoring_board_service.build_board(
        profile=profile,
        profile_summary=profile_summary,
        discovery_summary=discovery_summary,
    )
    entries = [*board.overall, *(e for c in board.categories for e in c.entries)]
    attach_ai_views(repository, [e.recommendation for e in entries])
    return MonitoringBoardResponse(board=board)
