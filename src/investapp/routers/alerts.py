from fastapi import APIRouter

from investapp.models import (
    AlertHistoryResponse,
    AlertPreviewResponse,
    DigestDeliveryResult,
    MonitoringSpotlightResponse,
    NotificationHistoryResponse,
    NotificationPreviewResponse,
    NotificationSetupResponse,
    RecommendationSnapshot,
    SpotlightDeliveryResult,
    UserProfile,
)
from investapp.services.discovery import DiscoveryService
from investapp.services.monitoring import MonitoringService
from investapp.services.profile import ProfileService
from investapp.services.recommendations import RecommendationService
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/alerts", tags=["alerts"])
discovery_service = DiscoveryService()
profile_service = ProfileService()
recommendation_service = RecommendationService()
monitoring_service = MonitoringService()
monitoring_workflow = MonitoringWorkflow()
repository = AppRepository()


@router.post("/preview", response_model=AlertPreviewResponse)
def alert_preview(profile: UserProfile) -> AlertPreviewResponse:
    profile_summary = profile_service.summarize_fit(profile)
    discovery_summary = discovery_service.get_summary(profile=profile)
    recommendations = recommendation_service.build_recommendations(
        profile=profile,
        profile_summary=profile_summary,
        candidates=discovery_summary.candidates,
    )
    alerts = monitoring_service.build_alert_preview(
        profile,
        recommendations,
        discovery_summary=discovery_summary,
    )
    return AlertPreviewResponse(alerts=alerts)


@router.get("/history", response_model=AlertHistoryResponse)
def alert_history(limit: int = 20) -> AlertHistoryResponse:
    return AlertHistoryResponse(alerts=repository.list_alerts(limit=limit))


@router.get("/digest-preview", response_model=NotificationPreviewResponse)
def digest_preview() -> NotificationPreviewResponse:
    digest = monitoring_workflow.build_digest_preview()
    if digest is None:
        profile = profile_service.default_profile()
        profile_summary = profile_service.summarize_fit(profile)
        discovery_summary = discovery_service.get_summary(profile=profile)
        recommendations = recommendation_service.build_recommendations(
            profile=profile,
            profile_summary=profile_summary,
            candidates=discovery_summary.candidates,
        )
        snapshot_like = RecommendationSnapshot(
            snapshot_id=0,
            profile_id="default",
            created_at="preview",
            profile_summary=profile_summary,
            recommendations=recommendations,
        )
        digest = monitoring_workflow.notification_service.build_daily_digest(
            profile=profile,
            snapshot=snapshot_like,
            alerts=[],
        )
    return NotificationPreviewResponse(digest=digest)


@router.get("/deliveries", response_model=NotificationHistoryResponse)
def notification_deliveries(limit: int = 20) -> NotificationHistoryResponse:
    return NotificationHistoryResponse(
        deliveries=repository.list_notification_deliveries(limit=limit)
    )


@router.post("/send-digest", response_model=DigestDeliveryResult)
def send_digest() -> DigestDeliveryResult:
    return monitoring_workflow.run_daily_digest_delivery()


@router.get("/monitoring-spotlight-preview", response_model=MonitoringSpotlightResponse)
def monitoring_spotlight_preview() -> MonitoringSpotlightResponse:
    spotlight = monitoring_workflow.build_monitoring_spotlight_preview()
    if spotlight.spotlight is not None:
        return spotlight

    profile = profile_service.default_profile()
    profile_summary = profile_service.summarize_fit(profile)
    discovery_summary = discovery_service.get_summary(profile=profile)
    board = monitoring_workflow.monitoring_board_service.build_board(
        profile=profile,
        profile_summary=profile_summary,
        discovery_summary=discovery_summary,
    )
    return monitoring_workflow.notification_service.build_monitoring_spotlight(
        profile=profile,
        monitoring_board=board,
        profile_id="default",
    )


@router.post("/send-monitoring-spotlight", response_model=SpotlightDeliveryResult)
def send_monitoring_spotlight() -> SpotlightDeliveryResult:
    return monitoring_workflow.run_monitoring_spotlight_delivery()


@router.get("/setup", response_model=NotificationSetupResponse)
def notification_setup() -> NotificationSetupResponse:
    stored_profile = repository.get_profile()
    profile = stored_profile[0] if stored_profile is not None else profile_service.default_profile()
    return monitoring_workflow.notification_service.build_setup_status(profile)
