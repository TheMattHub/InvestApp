import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Query

from investapp.config import get_settings
from investapp.models import (
    DiscoverySummary,
    JobHistoryResponse,
    MonitoringCycleResult,
    SystemStatusResponse,
)
from investapp.services.discovery import DiscoveryService
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/system", tags=["system"])
repository = AppRepository()
workflow = MonitoringWorkflow()
discovery_service = DiscoveryService()

# Tracks whether a Full Catalog Build is currently running so the UI can poll.
_build_active = False
_build_lock = threading.Lock()


@router.get("/status", response_model=SystemStatusResponse)
def system_status() -> SystemStatusResponse:
    settings = get_settings()
    provider_status = discovery_service.get_summary().provider_status
    return SystemStatusResponse(
        app_name=settings.app_name,
        environment=settings.environment,
        database_path=settings.database_path,
        monitor_interval_minutes=settings.monitor_interval_minutes,
        has_saved_profile=repository.get_profile() is not None,
        provider_status=provider_status,
        last_job_run=repository.get_last_job_run("monitoring_cycle"),
        recent_alert_count=repository.count_alerts(),
    )


@router.get("/jobs", response_model=JobHistoryResponse)
def job_history(limit: int = 20) -> JobHistoryResponse:
    return JobHistoryResponse(jobs=repository.list_job_runs(limit=limit))


@router.post("/run-monitoring", response_model=MonitoringCycleResult)
def run_monitoring_cycle() -> MonitoringCycleResult:
    return workflow.run_monitoring_cycle()


@router.get("/providers", response_model=DiscoverySummary)
def provider_summary() -> DiscoverySummary:
    stored_profile = repository.get_profile()
    profile = stored_profile[0] if stored_profile is not None else None
    return discovery_service.get_summary(profile=profile)


@router.get("/catalog-status")
def catalog_status():
    """Return current catalog stats and whether a Full Catalog Build is in progress."""
    from fastapi.responses import JSONResponse
    verified, active = repository.catalog_size()
    return JSONResponse({
        "verified": verified,
        "active": active,
        "has_catalog": verified > 0,
        "building": _build_active,
    })


@router.post("/initialize-catalog")
def initialize_catalog(
    include_web: bool = Query(
        False,
        description="Also fetch Wikipedia indices and SEC EDGAR (runs in background, takes 2-5 min)",
    )
):
    """Seed asset_catalog from curated CSVs and optionally Wikipedia + SEC EDGAR.

    CSV-only seeding (default) is synchronous and completes in under a second.
    With include_web=true the web scraping runs in a daemon thread and this
    endpoint returns immediately with status='started'.
    """
    from fastapi.responses import JSONResponse

    _SCRIPTS = str(Path(__file__).parent.parent.parent.parent / "scripts")

    def _run(include_web_: bool):
        global _build_active
        import logging
        import time
        _log = logging.getLogger("catalog_init")
        with _build_lock:
            _build_active = True
        try:
            if _SCRIPTS not in sys.path:
                sys.path.insert(0, _SCRIPTS)
            from build_catalog import build  # type: ignore[import]
            from verify_catalog_batch import verify_batch  # type: ignore[import]
            build(repository, include_web=include_web_)
            workflow.recompute_active_universe()
            if include_web_:
                # Drain the unverified queue in fast batches (500/batch) so the
                # newly scraped rows become searchable within minutes rather than days.
                _log.info("catalog_init: starting post-build verification loop")
                _BATCH = 500
                for _i in range(60):  # safety cap: max 60 iterations
                    result = verify_batch(repository, batch_size=_BATCH, cooldown_days=0)
                    _log.info(
                        "catalog_init verify pass %d: checked=%d verified=%d failed=%d dead=%d",
                        _i + 1, result["checked"], result["verified"], result["failed"], result["dead"],
                    )
                    if result["checked"] == 0:
                        break
                    if result["unanswered"] == result["checked"]:
                        _log.warning("catalog_init: Yahoo is not answering; the 2-hourly job continues")
                        break
                    time.sleep(1)
                _log.info("catalog_init: verification loop complete")
        finally:
            with _build_lock:
                _build_active = False

    if include_web:
        threading.Thread(target=_run, args=(True,), daemon=True, name="catalog-init").start()
        return JSONResponse({
            "status": "started",
            "message": (
                "Building catalog from CSVs + Wikipedia + SEC EDGAR in background, "
                "then verifying all new symbols. Catalog status will update over the next few minutes."
            ),
        })

    _run(False)
    verified, active = repository.catalog_size()
    return JSONResponse({
        "status": "completed",
        "verified": verified,
        "active": active,
        "message": f"Catalog seeded from curated CSVs: {verified} verified symbols, {active} active.",
    })
