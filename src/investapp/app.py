import logging
import mimetypes
import threading
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from investapp.auth import AuthMiddleware, check_auth_config
from investapp.config import get_settings
from investapp.routers.ai import router as ai_router
from investapp.routers.alerts import router as alerts_router
from investapp.routers.assistant import router as assistant_router
from investapp.routers.companies import router as companies_router
from investapp.routers.config import router as config_router
from investapp.routers.connection import router as connection_router
from investapp.routers.data import router as data_router
from investapp.routers.health import router as health_router
from investapp.routers.news import router as news_router
from investapp.routers.portfolio import router as portfolio_router
from investapp.routers.prices import router as prices_router
from investapp.routers.profile import router as profile_router
from investapp.routers.recommendations import router as recommendations_router
from investapp.routers.system import router as system_router
from investapp.routers.trading import router as trading_router
from investapp.routers.transactions import router as transactions_router
from investapp.routers.ui import router as ui_router
from investapp.routers.universe import router as universe_router
from investapp.routers.virtual_portfolios import router as virtual_portfolios_router
from investapp.routers.watchlist import router as watchlist_router
from investapp.services import (
    ai_prices,
    company_exposure,
    exclusions,
    portfolio_assessment,
    practice_ai,
    share_splits,
)
from investapp.services import portfolio as portfolio_service
from investapp.services.analysis import runner as analysis_runner
from investapp.services.analysis import scorecard
from investapp.services.assistant import reminders as assistant_reminders
from investapp.services.db_backup import create_backup
from investapp.services.fundamentals import FundamentalsService
from investapp.services.runtime import MonitoringWorkflow
from investapp.services.scout import AlphaVantageScoutService
from investapp.services.trading import engine as trading_engine
from investapp.services.trading import practice as trading_practice
from investapp.storage import AppRepository, init_db

logger = logging.getLogger(__name__)

# Weekly and monthly jobs that run at start-up when the app was down at their time: waiting for the
# next slot would cost a week or a month. Daily jobs simply run the next day. In this order, 5 min
# apart, because the AI jobs read the fundamentals and share one slot.
_CATCH_UP_JOBS = (
    "refresh_cold_tier",
    "build_catalog",
    "refresh_fundamentals",
    "refresh_etf_holdings",
    "weekly_ai_analysis",
    "monthly_portfolio_assessment",
)
_CATCH_UP_SPACING = timedelta(minutes=5)


def _build_scheduler(workflow: MonitoringWorkflow) -> BackgroundScheduler:
    settings = get_settings()
    scheduler = BackgroundScheduler(
        timezone=settings.timezone,
        # The library default (1 s) silently drops a run whenever the machine is briefly busy.
        job_defaults={"misfire_grace_time": 3600},
    )
    scheduler.add_job(
        workflow.run_monitoring_cycle,
        trigger="interval",
        minutes=settings.monitor_interval_minutes,
        id="monitoring_cycle",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.run_daily_digest_delivery,
        trigger="cron",
        hour=settings.digest_hour,
        minute=0,
        id="daily_digest",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.run_monitoring_spotlight_delivery,
        trigger="cron",
        hour=9,
        minute=0,
        id="monitoring_spotlight",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.recompute_active_universe,
        trigger="cron",
        hour=6,
        minute=0,
        id="recompute_active_universe",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.refresh_warm_tier,
        trigger="cron",
        hour=4,
        minute=0,
        id="refresh_warm_tier",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.refresh_cold_tier,
        trigger="cron",
        day_of_week="sun",
        hour=3,
        minute=0,
        id="refresh_cold_tier",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.run_catalog_build,
        trigger="cron",
        day_of_week="sat",
        hour=2,
        minute=0,
        id="build_catalog",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        workflow.run_catalog_verify,
        trigger="interval",
        hours=2,
        id="verify_catalog",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scout = AlphaVantageScoutService()
    scheduler.add_job(
        scout.run_scout,
        trigger="cron",
        hour=7,
        minute=0,
        id="daily_scout",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    if settings.fundamentals_enabled:
        scheduler.add_job(
            lambda: FundamentalsService(AppRepository()).run_weekly(),
            trigger="cron",
            day_of_week="sun",
            hour=7,
            minute=30,
            id="refresh_fundamentals",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        scheduler.add_job(
            lambda: company_exposure.refresh_held_funds(),
            trigger="cron",
            day_of_week="sun",
            hour=7,
            minute=50,
            id="refresh_etf_holdings",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
    # After refresh_fundamentals (07:30). Always registered: the job itself skips when AI is
    # not configured or another AI job holds the slot. Resolved by attribute at run time so
    # tests can replace it.
    scheduler.add_job(
        lambda: analysis_runner.run_weekly_job(),
        trigger="cron",
        day_of_week="sun",
        hour=8,
        minute=30,
        id="weekly_ai_analysis",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Collects the weekly batch. Also runs once at start-up: that re-creates the reservations of
    # open batches (in-process only), so money already committed stays counted after a restart.
    scheduler.add_job(
        lambda: analysis_runner.collect_ai_batches(),
        trigger="interval",
        minutes=15,
        next_run_time=datetime.now(UTC),  # aware: the scheduler's zone may differ
        id="collect_ai_batches",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Skips itself when AI is not configured, weights sharing is off on a cloud provider, or
    # the AI slot is busy; resolved at run time like the weekly job.
    scheduler.add_job(
        lambda: portfolio_assessment.run_monthly_job(),
        trigger="cron",
        day=1,
        hour=8,
        minute=0,
        id="monthly_portfolio_assessment",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Current prices of the Claude models, for the AI budget. Resolved at run time so tests can stub it.
    scheduler.add_job(
        lambda: ai_prices.run_daily(),
        trigger="interval",
        days=1,
        next_run_time=datetime.now(UTC),
        id="refresh_ai_prices",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Settles AI views whose horizon has passed. Also runs at start-up, because a home computer is
    # often off at night and a missed cron run is not repeated. Resolved at run time (tests stub it).
    scheduler.add_job(
        lambda: scorecard.run_settlement_job(),
        trigger="cron",
        hour=1,
        minute=30,
        next_run_time=datetime.now(UTC),
        id="settle_ai_views",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Purchase-date FX rates the save path could not fetch. Once at start-up (in the scheduler's
    # thread, so start-up is not blocked), then daily. Resolved at run time so tests can stub it.
    scheduler.add_job(
        lambda: portfolio_service.backfill_entry_fx(),
        trigger="interval",
        days=1,
        next_run_time=datetime.now(UTC),
        id="backfill_entry_fx",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Share splits of followed assets. Resolved at run time so tests can stub it.
    scheduler.add_job(
        lambda: share_splits.run_daily(),
        trigger="interval",
        days=1,
        next_run_time=datetime.now(UTC),
        id="check_splits",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Each company's industry, only while the profile leaves out something like tobacco.
    scheduler.add_job(
        lambda: exclusions.run_daily(),
        trigger="interval",
        days=1,
        next_run_time=datetime.now(UTC),
        id="refresh_industries",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # Loss caps, unfinished orders and expired requests. At start-up too: an order may have been on
    # its way when the app stopped. Resolved at run time so tests can stub it.
    scheduler.add_job(
        lambda: trading_engine.run_trading_check(),
        trigger="interval",
        minutes=5,
        next_run_time=datetime.now(UTC),
        id="trading_check",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        lambda: trading_practice.run_value_job(),
        trigger="interval",
        minutes=60,
        next_run_time=datetime.now(UTC),
        id="practice_values",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # The AI's regular reviews of practice portfolios, only where the user turned them on.
    scheduler.add_job(
        lambda: practice_ai.run_due_reviews(),
        trigger="interval",
        minutes=60,
        next_run_time=datetime.now(UTC) + timedelta(minutes=5),
        id="practice_reviews",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        lambda: assistant_reminders.run_hourly(),
        trigger="interval",
        hours=1,
        next_run_time=datetime.now(UTC) + timedelta(minutes=2),
        id="assistant_reminders",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    if settings.db_backup_keep > 0:
        scheduler.add_job(
            lambda: create_backup(settings.db_backup_keep),
            trigger="cron",
            hour=5,
            minute=0,
            id="database_backup",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
    return scheduler


def _recorded(repo: AppRepository, job_id: str, func: Callable) -> Callable:
    """Log the run in `job_runs`. The start is written first, so a job that takes the app down
    is not caught up again and again."""

    def run() -> None:
        run_id = repo.start_job_run(job_id)
        try:
            func()
        except Exception as exc:
            repo.finish_job_run(run_id, status="failed", error_message=str(exc))
            raise
        repo.finish_job_run(run_id, status="success")

    return run


def schedule_missed_jobs(scheduler: BackgroundScheduler, repo: AppRepository) -> list[str]:
    """Record the weekly/monthly jobs and bring forward those missed while the app was down.
    A job that never ran waits for its normal time, so a first start triggers no AI spending."""
    now = datetime.now(UTC)
    missed: list[str] = []
    for job_id in _CATCH_UP_JOBS:
        job = scheduler.get_job(job_id)
        if job is None:
            continue
        job.modify(func=_recorded(repo, job_id, job.func))
        last = repo.get_last_job_run(job_id)
        if last is None:
            continue
        # +1 s: started_at has whole seconds, so the run itself must not count as the next one.
        after = datetime.fromisoformat(last.started_at) + timedelta(seconds=1)
        due = job.trigger.get_next_fire_time(None, after)
        if due is not None and due <= now:
            missed.append(job_id)
            job.modify(next_run_time=now + _CATCH_UP_SPACING * len(missed))
            logger.info("%s was due at %s while the app was down; running it soon", job_id, due)
    return missed


def start_fundamentals_bootstrap(repo: AppRepository, service, enabled: bool) -> threading.Thread | None:
    """On a fresh database fundamentals would stay empty until the Sunday job; run one refresh
    now in a daemon thread. Returns the thread, or None when there is nothing to do."""
    if not enabled or repo.has_fundamentals():
        return None
    thread = threading.Thread(target=service.run_weekly, daemon=True, name="startup-fundamentals")
    thread.start()
    return thread


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    workflow = MonitoringWorkflow()
    AppRepository().close_interrupted_job_runs()
    scheduler = _build_scheduler(workflow)
    schedule_missed_jobs(scheduler, AppRepository())
    scheduler.start()

    def _startup() -> None:
        workflow.prepare_first_start()
        workflow.run_monitoring_cycle()

    # In background so the server is ready immediately.
    threading.Thread(target=_startup, daemon=True, name="startup-cycle").start()
    repo = AppRepository()
    start_fundamentals_bootstrap(repo, FundamentalsService(repo), get_settings().fundamentals_enabled)
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    settings = get_settings()
    check_auth_config(settings)
    init_db()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Personal finance monitoring and recommendation scaffold.",
        lifespan=_lifespan,
    )
    app.add_middleware(
        AuthMiddleware,
        username=settings.auth_username,
        password=settings.auth_password,
        app_name=settings.app_name,
    )
    # Windows takes these from its registry, where other programs may have changed them, and the
    # browser refuses a script sent as plain text (nosniff).
    for media_type, suffix in (
        ("application/manifest+json", ".webmanifest"), ("text/javascript", ".js"),
        ("image/svg+xml", ".svg"), ("font/woff2", ".woff2"), ("image/png", ".png"),
    ):
        mimetypes.add_type(media_type, suffix)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(ui_router)
    app.include_router(health_router)
    app.include_router(news_router)
    app.include_router(config_router)
    app.include_router(profile_router)
    app.include_router(recommendations_router)
    app.include_router(alerts_router)
    app.include_router(system_router)
    app.include_router(watchlist_router)
    app.include_router(portfolio_router)
    app.include_router(transactions_router)
    app.include_router(virtual_portfolios_router)
    app.include_router(data_router)
    app.include_router(universe_router)
    app.include_router(prices_router)
    app.include_router(companies_router)
    app.include_router(ai_router)
    app.include_router(trading_router)
    app.include_router(assistant_router)
    app.include_router(connection_router)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    _s = get_settings()
    uvicorn.run(app, host=_s.web_host, port=_s.web_port)
