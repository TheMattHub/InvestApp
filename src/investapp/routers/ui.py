import re
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from investapp.catalog import by_symbol, canonical_symbol, load_catalog, symbol_index
from investapp.config import SOURCE_URL, get_settings
from investapp.models import (
    ExperienceLevel,
    IncomeStability,
    InvestmentHorizon,
    InvestmentObjective,
    LiquidityNeed,
    NotificationPreferences,
    RiskTolerance,
    SuitabilityProfile,
    TradingStyle,
    UserProfile,
    WatchlistAddRequest,
)
from investapp.routers.transactions import save
from investapp.routers.watchlist import first_buy
from investapp.services import bonds, exclusions, listings, yahoo_health
from investapp.services.analysis.views import attach_ai_views
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant.setup import CURRENCIES
from investapp.services.discovery import DiscoveryService
from investapp.services.monitoring_board import MonitoringBoardService
from investapp.services.platforms import NOT_SOLD_LABEL, TradingPlatformService
from investapp.services.profile import (
    AGE_RANGE_OPTIONS,
    ASSET_OPTIONS,
    EXPERIENCE_OPTIONS,
    INCOME_STABILITY_OPTIONS,
    LIQUIDITY_NEED_OPTIONS,
    REGION_OPTIONS,
    SECTOR_OPTIONS,
    TER_LIMIT_OPTIONS,
    TRADING_PLATFORM_OPTION_VALUES,
    TRADING_STYLE_OPTIONS,
    ProfileService,
)
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(tags=["ui"])
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))

# Module-level service instances (single web process — safe for MVP).
_repository = AppRepository()
_profile_service = ProfileService()
_discovery_service = DiscoveryService()
_monitoring_workflow = MonitoringWorkflow()
_notification_service = _monitoring_workflow.notification_service
_monitoring_board_service = MonitoringBoardService()
_trading_platform_service = TradingPlatformService()


def _watch_rows() -> tuple[list[dict[str, object]], int]:
    """(watched assets that are not owned, with their latest stored price; number of holdings)."""
    entries = _repository.get_watchlist()
    owned = _repository.get_all_holding_metadata(DEFAULT_PROFILE_ID)
    watched = [e for e in entries if e.entry_id not in owned]
    quotes = _repository.get_latest_price_snapshots_as_dicts([e.symbol for e in watched])
    catalog = by_symbol(load_catalog()) if watched else {}
    rows: list[dict[str, object]] = []
    for e in watched:
        quote, asset = quotes.get(e.symbol), catalog.get(e.symbol.upper())
        same_currency = quote and e.price_currency == quote["price_currency"]
        rows.append({
            "entry": e, "quote": quote,
            "isin": asset.isin if asset else None,
            "asset_type": asset.asset_type if asset else "",
            "in_percent": bonds.in_percent(e.symbol),
            "since_pct": (quote["price"] / e.entry_price - 1) * 100
            if same_currency and e.entry_price else None,
        })
    return rows, len(entries) - len(watched)


def _build_ui_context(request: Request) -> dict[str, object]:
    settings = get_settings()
    app_settings = AppSettingsService(_repository)
    stored_profile = _repository.get_profile()
    if stored_profile is None:
        profile = _profile_service.default_profile()
        updated_at = None
    else:
        profile, updated_at = stored_profile
        profile = _profile_service.normalize_profile(profile)

    # Use stored snapshot data for digest preview and spotlight — no extra network calls.
    latest_snapshot = _repository.get_latest_snapshot()
    alerts = _repository.list_alerts(limit=8, hours=168)  # last 7 days only
    deliveries = _repository.list_notification_deliveries(limit=8)
    jobs = _repository.list_job_runs(limit=4)
    watch_rows, owned_count = _watch_rows()
    scout_observations = _repository.list_scout_observations(limit=20)

    # Build monitoring board from the stored snapshot when available; fall back to live fetch.
    if latest_snapshot is not None:
        monitoring_board = _monitoring_board_service.build_board_from_snapshot(latest_snapshot)
    else:
        monitoring_board = None

    # Build digest preview from stored data only.
    digest_preview = _monitoring_workflow.build_digest_preview()
    if digest_preview is None:
        digest_preview = _notification_service.build_daily_digest(
            profile=profile,
            snapshot=latest_snapshot,
            alerts=alerts,
            monitoring_board=monitoring_board,
        )

    # Spotlight preview from stored snapshot (no network).
    spotlight_preview = _monitoring_workflow.build_monitoring_spotlight_preview()

    setup_status = _notification_service.build_setup_status(profile)

    # Stored prices only: the page must not wait for Yahoo. The 30-minute market check keeps them fresh.
    discovery_summary = _discovery_service.get_summary(profile=profile, repo=_repository, live_tiers=set())

    latest_candidates = (
        latest_snapshot.recommendations if latest_snapshot is not None else []
    )
    # AI badges and sizing are read-time extras (never stored in snapshots), as in the JSON routers.
    board_recs = [
        e.recommendation for e in (
            [*monitoring_board.overall, *(e for c in monitoring_board.categories for e in c.entries)]
            if monitoring_board is not None else [])
    ]
    attach_ai_views(_repository, [*latest_candidates, *board_recs])

    return {
        "request": request,
        "app_name": settings.app_name,
        "source_url": SOURCE_URL,
        "login_enabled": bool(settings.auth_username and settings.auth_password),
        "profile": profile,
        "profile_updated_at": updated_at,
        "fit_summary": _profile_service.summarize_fit(profile),
        "latest_snapshot": latest_snapshot,
        "latest_recommendations": latest_candidates,
        "alerts": alerts,
        "deliveries": deliveries,
        "digest_preview": digest_preview,
        "spotlight_preview": spotlight_preview,
        "monitoring_board": monitoring_board,
        "setup_status": setup_status,
        "jobs": jobs,
        "watch_rows": watch_rows,
        "owned_count": owned_count,
        "scout_observations": scout_observations,
        "provider_name": settings.market_provider,
        "provider_status": discovery_summary.provider_status,
        "data_warnings": yahoo_health.warnings(),
        "provider_universe_size": discovery_summary.universe_size,
        "provider_screened_count": discovery_summary.screened_count,
        "provider_quote_coverage": discovery_summary.quote_coverage_count,
        "provider_top_movers": discovery_summary.top_movers,
        "provider_candidates": discovery_summary.candidates[:4],
        "provider_macro_context": discovery_summary.macro_context,
        "age_ranges": AGE_RANGE_OPTIONS,
        "currency_options": list(dict.fromkeys([*CURRENCIES, profile.base_currency])),
        "risk_tolerances": [item.value for item in RiskTolerance],
        "investment_horizons": [item.value for item in InvestmentHorizon],
        "objective_options": [item.value for item in InvestmentObjective],
        "region_options": REGION_OPTIONS,
        "sector_options": SECTOR_OPTIONS,
        "asset_options": ASSET_OPTIONS,
        "trading_platform_options": [
            {
                "value": option,
                "label": _trading_platform_service.label(option),
            }
            for option in TRADING_PLATFORM_OPTION_VALUES
        ],
        "experience_options": EXPERIENCE_OPTIONS,
        "income_stability_options": INCOME_STABILITY_OPTIONS,
        "liquidity_need_options": LIQUIDITY_NEED_OPTIONS,
        "trading_style_options": TRADING_STYLE_OPTIONS,
        "ter_limit_options": TER_LIMIT_OPTIONS,
        "status_failed": "failed" in request.query_params,
        "status_message": request.query_params.get("message"),
        "not_sold_label": NOT_SOLD_LABEL,
        "exclusion_help": exclusions.HOW_TOPICS_WORK,
        "exclusions_unknown": exclusions.unknown(profile),
        "exclusions_unchecked": exclusions.unchecked(_repository, profile),
        "git_backup_configured": bool(
            app_settings.get("github_token") and app_settings.get("github_repo")
        ),
        "git_backup_repo": app_settings.get("github_repo"),
        "git_backup_username": app_settings.get("backup_username") or settings.auth_username or "default",
    }


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context=_build_ui_context(request),
    )


@router.post("/dashboard/profile")
def save_profile_from_form(
    display_name: str = Form(...),
    age_range: str = Form(...),
    country: str = Form(...),
    base_currency: str = Form(...),
    lump_sum_amount: float = Form(0.0),
    monthly_budget: float = Form(0.0),
    risk_tolerance: str = Form(...),
    investment_horizon: str = Form(...),
    objectives: list[str] = Form(default=[]),
    preferred_regions: list[str] = Form(default=[]),
    preferred_sectors: list[str] = Form(default=[]),
    preferred_assets: list[str] = Form(default=[]),
    trading_platforms: list[str] = Form(default=[]),
    excluded_sectors: str = Form(""),
    dividend_preference: bool = Form(False),
    esg_preference: bool = Form(False),
    investing_experience: str = Form("intermediate"),
    income_stability: str = Form("stable"),
    emergency_fund_months: int = Form(6),
    liquidity_need: str = Form("medium"),
    max_drawdown_comfort: int = Form(25),
    needs_portfolio_income: bool = Form(False),
    trading_style: str = Form("long_term_investor"),
    max_ter_pct: str = Form(""),
    email_enabled: bool = Form(False),
    email_address: str = Form(""),
    telegram_enabled: bool = Form(False),
    telegram_chat_id: str = Form(""),
    daily_digest_enabled: bool = Form(False),
    instant_alerts_enabled: bool = Form(False),
) -> RedirectResponse:
    try:
        profile = UserProfile(
            display_name=display_name,
            age_range=age_range,
            country=country,
            base_currency=base_currency,
            trading_style=TradingStyle(trading_style),
            lump_sum_amount=lump_sum_amount,
            monthly_budget=monthly_budget,
            risk_tolerance=RiskTolerance(risk_tolerance),
            investment_horizon=InvestmentHorizon(investment_horizon),
            objectives=[InvestmentObjective(item) for item in objectives],
            preferred_regions=preferred_regions,
            preferred_sectors=preferred_sectors,
            excluded_sectors=[
                item.strip() for item in re.split("[,;]", excluded_sectors) if item.strip()
            ],
            preferred_assets=preferred_assets or ["etf", "stock", "bond", "index"],
            trading_platforms=trading_platforms,
            max_ter_pct=float(max_ter_pct) if max_ter_pct.strip() else None,
            dividend_preference=dividend_preference,
            esg_preference=esg_preference,
            suitability_profile=SuitabilityProfile(
                investing_experience=ExperienceLevel(investing_experience),
                income_stability=IncomeStability(income_stability),
                emergency_fund_months=emergency_fund_months,
                liquidity_need=LiquidityNeed(liquidity_need),
                max_drawdown_comfort=max_drawdown_comfort,
                needs_portfolio_income=needs_portfolio_income,
            ),
            notification_preferences=NotificationPreferences(
                email_enabled=email_enabled,
                email_address=email_address.strip() or None,
                telegram_enabled=telegram_enabled,
                telegram_chat_id=telegram_chat_id.strip() or None,
                daily_digest_enabled=daily_digest_enabled,
                instant_alerts_enabled=instant_alerts_enabled,
            ),
        )
    except ValueError as exc:  # pydantic's ValidationError is one
        wrong = exc.errors()[0] if isinstance(exc, ValidationError) else {"loc": ("form",), "msg": str(exc)}
        field = str(wrong["loc"][-1]).replace("_", " ")
        query = urlencode({"message": f"Your profile was not saved. Check {field}: {wrong['msg']}.", "failed": 1})
        return RedirectResponse(url=f"/?{query}", status_code=303)
    _repository.save_profile(profile)
    exclusions.refresh_soon(_repository)
    _monitoring_workflow.run_monitoring_cycle()

    query = urlencode({"message": "Profile saved and monitoring refreshed."})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/monitoring")
def run_monitoring_from_ui() -> RedirectResponse:
    if _repository.get_profile() is None:
        message = "Set up your profile first: the ranking is made for you."
    else:
        message = _monitoring_workflow.run_monitoring_cycle().message
    query = urlencode({"message": message})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/digest")
def run_daily_digest_from_ui() -> RedirectResponse:
    result = _monitoring_workflow.run_daily_digest_delivery()
    query = urlencode({"message": result.message})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/spotlight")
def run_monitoring_spotlight_from_ui() -> RedirectResponse:
    result = _monitoring_workflow.run_monitoring_spotlight_delivery()
    query = urlencode({"message": result.message})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/test-notification/{channel}")
def send_test_notification_from_ui(channel: str) -> RedirectResponse:
    stored = _repository.get_profile()
    if stored is None:
        query = urlencode({"message": "Save a profile first before sending a test notification."})
        return RedirectResponse(url=f"/?{query}", status_code=303)

    profile, _ = stored
    result = _notification_service.send_test_notification(
        profile=profile,
        channel=channel,
        profile_id=DEFAULT_PROFILE_ID,
    )
    msg = result.message
    if result.error:
        msg += f" Error: {result.error}"
    query = urlencode({"message": msg})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/watchlist/add")
def add_to_watchlist_from_ui(
    symbol: str = Form(...),
    name: str = Form(...),
    asset_id: str = Form(""),
    entry_price: str = Form(""),
    price_currency: str = Form(""),
    notes: str = Form(""),
    quantity: str = Form(""),
    purchase_date: str = Form(""),
    is_external: str = Form("false"),
    asset_type: str = Form(""),
    regions: str = Form(""),   # comma-separated
    sectors: str = Form(""),   # comma-separated
    themes: str = Form(""),    # comma-separated
) -> RedirectResponse:
    price: float | None = None
    if entry_price.strip():
        try:
            price = float(entry_price.strip())
        except ValueError:
            pass

    sym = listings.typed_ticker(_repository, symbol, price_currency)
    listings.adopt(_repository, sym)
    if not _repository.is_on_watchlist(DEFAULT_PROFILE_ID, sym):
        sym = canonical_symbol(sym)
    qty: float | None = None
    if quantity.strip():
        try:
            qty = float(quantity.strip())
        except ValueError:
            pass
    buy = None
    if qty is not None:
        buy = first_buy(WatchlistAddRequest(
            symbol=sym,
            name=name.strip(),
            asset_id=asset_id.strip(),
            entry_price=price,
            price_currency=price_currency.strip() or None,
            quantity=qty,
            purchase_date=purchase_date.strip() or None,
            is_external=is_external.lower() in {"true", "1", "yes"},
            asset_type=asset_type.strip(),
            regions=[r.strip() for r in regions.split(",") if r.strip()],
            sectors=[s.strip() for s in sectors.split(",") if s.strip()],
            themes=[t.strip() for t in themes.split(",") if t.strip()],
        ))
    entry = _repository.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID,
        symbol=sym,
        name=name.strip(),
        asset_id=asset_id.strip(),
        entry_price=price,
        price_currency=price_currency.strip() or None,
        notes=notes.strip(),
    )
    if buy is not None:
        save(add=[buy])  # adds to the holding when the asset is owned already
        msg = f"{sym} added to your portfolio."
    elif entry is None:
        msg = f"{sym} is already on your watchlist."
    else:
        msg = f"{sym} added to watchlist."
    if (entry is not None or buy is not None) and sym.upper() not in symbol_index():
        msg += " No list knows this ticker, so it may get no price. Search for the asset in Markets to find the right one."

    query = urlencode({"message": msg})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.post("/dashboard/watchlist/remove/{symbol}")
def remove_from_watchlist_from_ui(symbol: str) -> RedirectResponse:
    removed = _repository.remove_from_watchlist(
        profile_id=DEFAULT_PROFILE_ID,
        symbol=symbol,
    )
    msg = f"{symbol} removed from watchlist." if removed else f"{symbol} was not on the watchlist."
    query = urlencode({"message": msg})
    return RedirectResponse(url=f"/?{query}", status_code=303)
