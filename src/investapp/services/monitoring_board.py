from datetime import UTC, datetime

from investapp.models import (
    DiscoverySummary,
    MonitoringBoard,
    MonitoringBoardEntry,
    MonitoringCategory,
    ProfileFitSummary,
    ProviderStatus,
    Recommendation,
    RecommendationSnapshot,
    UserProfile,
)
from investapp.services.recommendations import RecommendationService

CATEGORY_LABELS = {
    "stock": "Stocks",
    "etf": "ETFs",
    "index": "Indices",
    "bond": "Bonds / Obligations",
}

CATEGORY_ORDER = ["stock", "etf", "index", "bond", "other"]


class MonitoringBoardService:
    def __init__(self) -> None:
        self.recommendation_service = RecommendationService()

    def build_board(
        self,
        profile: UserProfile,
        profile_summary: ProfileFitSummary,
        discovery_summary: DiscoverySummary,
    ) -> MonitoringBoard:
        recommendations = self.recommendation_service.build_recommendations(
            profile=profile,
            profile_summary=profile_summary,
            candidates=discovery_summary.candidates,
            limit=None,
        )
        board = self._rank_recommendations(recommendations, discovery_summary.provider_status)
        # Show every category that has at least one entry — preferred_assets already shaped
        # what candidates were screened, so no need to filter again here.
        return MonitoringBoard(
            generated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            provider_status=discovery_summary.provider_status,
            overall=board.overall,
            categories=board.categories,
        )

    def build_board_from_snapshot(self, snapshot: RecommendationSnapshot) -> MonitoringBoard:
        """Rebuild a monitoring board from stored recommendations without any network calls."""
        return self._rank_recommendations(
            recommendations=snapshot.recommendations,
            provider_status=ProviderStatus(
                provider_name="stored_snapshot",
                quote_source="stored",
                screening_source="stored_snapshot",
                mode="replay",
                fallback_used=False,
                notes=["Board reconstructed from the most recent stored recommendation snapshot."],
            ),
        )

    def _rank_recommendations(
        self,
        recommendations: list[Recommendation],
        provider_status: ProviderStatus,
    ) -> MonitoringBoard:
        sorted_recs = sorted(
            recommendations,
            key=lambda r: (
                r.platform_availability is not None and r.platform_availability.status == "restricted",
                -r.match_score, r.candidate.asset_type, r.candidate.name,
            ),
        )
        category_counters: dict[str, int] = {}
        overall_entries: list[MonitoringBoardEntry] = []
        category_entries: dict[str, list[MonitoringBoardEntry]] = {}

        for overall_rank, recommendation in enumerate(sorted_recs, start=1):
            asset_type = recommendation.candidate.asset_type
            category_key = asset_type if asset_type in CATEGORY_LABELS else "other"
            category_label = CATEGORY_LABELS.get(category_key, "Other")
            category_rank = category_counters.get(category_key, 0) + 1
            category_counters[category_key] = category_rank

            entry = MonitoringBoardEntry(
                overall_rank=overall_rank,
                category_rank=category_rank,
                asset_type=asset_type,
                category_label=category_label,
                recommendation=recommendation,
            )
            overall_entries.append(entry)
            category_entries.setdefault(category_key, []).append(entry)

        categories = [
            MonitoringCategory(
                asset_type=key,
                category_label=CATEGORY_LABELS.get(key, "Other"),
                entries=category_entries.get(key, []),
            )
            for key in CATEGORY_ORDER
            if key in category_entries
        ]

        return MonitoringBoard(
            generated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            provider_status=provider_status,
            overall=overall_entries,
            categories=categories,
        )

