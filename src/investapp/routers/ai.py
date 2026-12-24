import logging
import math
import threading

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from investapp.models import AiRequest, DeepDiveRequest, PracticeRequest, Segment
from investapp.services import portfolio_assessment as assessment_svc
from investapp.services import practice_ai
from investapp.services.ai_budget import AiBudget, _month_start_iso
from investapp.services.ai_client import AiClient
from investapp.services.ai_prices import PriceBook
from investapp.services.analysis import deep_dive, scorecard, slot
from investapp.services.analysis.runner import analyse_symbols, shortlist_size
from investapp.services.analysis.segment_report import build_report, estimate
from investapp.services.analysis.segments import shortlist
from investapp.services.app_settings import AppSettingsService
from investapp.services.caps import (
    CAP_KEYS,
    CapDecisionError,
    current_caps,
    decide,
    outer_bounds,
    remove_override,
)
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/ai", tags=["ai"])
_NOT_CONFIGURED = "AI is not configured: choose a provider and fill in its settings"
_repository = AppRepository()
logger = logging.getLogger(__name__)


def _make_client(settings: AppSettingsService, budget: AiBudget) -> AiClient:
    return AiClient(_repository, settings, budget)


def _services() -> tuple[AppSettingsService, AiBudget, AiClient]:
    """Built once per request: the client caches its privacy sets for its lifetime."""
    settings = AppSettingsService(_repository)
    budget = AiBudget(_repository, settings)
    return settings, budget, _make_client(settings, budget)


@router.get("/status")
def ai_status() -> JSONResponse:
    # Never include settings values other than the ones listed: the API key must not leave the server.
    settings, budget, client = _services()
    since = _month_start_iso()
    return JSONResponse({
        "configured": client.is_configured(),
        "provider": settings.get("ai_provider"),
        "model_default": settings.get("ai_model_default"),
        "model_thorough": settings.get("ai_model_thorough"),
        "monthly_cap": budget.monthly_cap(),
        "spent_this_month": _repository.sum_ai_cost(since),
        "remaining_tier2": budget.remaining(2),
        "remaining_tier3": budget.remaining(3),
        "by_job_type": _repository.ai_cost_by_job_type(since),
        "share_portfolio_weights": settings.get_bool("ai_share_portfolio_weights"),
    })


def _price_overview(settings: AppSettingsService) -> JSONResponse:
    return JSONResponse(PriceBook(_repository).overview({
        "default": settings.get("ai_model_default"), "thorough": settings.get("ai_model_thorough")}))


@router.get("/prices")
def ai_prices() -> JSONResponse:
    """The chosen models' prices as last known. No network."""
    return _price_overview(AppSettingsService(_repository))


@router.post("/prices")
def refresh_ai_prices() -> JSONResponse:
    """Read Anthropic's price page now. Without Claude as the provider it is not contacted."""
    settings = AppSettingsService(_repository)
    if settings.get("ai_provider") == "anthropic":
        PriceBook(_repository).refresh()
    return _price_overview(settings)


@router.get("/scorecard")
def ai_scorecard() -> JSONResponse:
    """Track record per source. Works without an AI provider: it only reads the decision log."""
    return JSONResponse(scorecard.summary(_repository))


@router.post("/test")
def ai_test() -> JSONResponse:
    settings, _, client = _services()
    req = AiRequest(
        tier=2, job_type="connection_test", system="Reply with the single word OK.",
        prompt="OK?", max_output_tokens=16, effort="low",
    )
    try:
        result = client.complete(req, 20)
    except Exception as exc:  # provider, budget, privacy and config errors all end up as a message
        message = str(exc) or type(exc).__name__
        key = settings.get("anthropic_api_key")
        if key:
            message = message.replace(key, "***")
        return JSONResponse({"ok": False, "model": "", "cost_usd": 0.0, "error": message})
    return JSONResponse({"ok": True, "model": result.model, "cost_usd": result.cost_usd, "error": None})


@router.get("/caps")
def get_caps() -> JSONResponse:
    settings = AppSettingsService(_repository)
    return JSONResponse({
        "current": current_caps(_repository, settings),
        "outer": outer_bounds(settings),
        "pending": list(_repository.open_pending_cap_changes().values()),
        "history": _repository.list_cap_changes()[-20:][::-1],  # newest first
    })


def _decide(change_id: int, approve: bool) -> JSONResponse:
    try:
        row = decide(_repository, change_id, approve, AppSettingsService(_repository))
    except LookupError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=404)
    except CapDecisionError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    return JSONResponse(row)


@router.post("/caps/{change_id}/approve")
def approve_cap(change_id: int) -> JSONResponse:
    return _decide(change_id, True)


@router.post("/caps/{change_id}/reject")
def reject_cap(change_id: int) -> JSONResponse:
    return _decide(change_id, False)


@router.delete("/caps/override/{key:path}")
def delete_cap_override(key: str) -> JSONResponse:
    """Remove a region:/sector: override; the inserted `user` row restores the generic cap."""
    try:
        row = remove_override(_repository, AppSettingsService(_repository), key)
    except LookupError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=404)
    return JSONResponse(row)


@router.put("/caps/outer")
def set_outer_caps(body: dict = Body(...)) -> JSONResponse:
    """User-only outer bounds: {cap_key: fraction in (0, 1]}. Validated whole, saved whole."""
    bad = [k for k, v in body.items()
           if k not in CAP_KEYS or isinstance(v, bool) or not isinstance(v, (int, float))
           or not math.isfinite(v) or not 0 < v <= 1]
    if not body or bad:
        return JSONResponse(
            {"detail": f"expected values in (0, 1] for keys {list(CAP_KEYS)}; invalid: {bad or 'empty body'}"},
            status_code=422)
    settings = AppSettingsService(_repository)
    settings.save({f"cap_outer_{k}": str(float(v)) for k, v in body.items()})
    return JSONResponse({"outer": outer_bounds(settings)})


# ---- segment analysis --------------------------------------------------------------------
# One AI job at a time (the slot is shared with the weekly/monthly jobs). The slot holds the
# running job's progress and the outcome of the most recent job of any kind.
_SEGMENT_KIND = "segment_analysis"


def _segment_symbols(segment: Segment) -> list[str]:
    return shortlist(_repository, segment, shortlist_size(_repository))


@router.post("/segments/estimate")
def segment_estimate(segment: Segment) -> JSONResponse:
    _, budget, client = _services()
    if not client.is_configured():  # say so at the estimate step, before the user presses Run
        return JSONResponse({"configured": False, "detail": _NOT_CONFIGURED})
    symbols = _segment_symbols(segment)
    calls, cost = estimate(_repository, client, symbols)
    return JSONResponse({"configured": True, "symbols": symbols, "uncached_calls": calls,
                         "estimated_cost_usd": cost, "remaining_usd": budget.remaining(2)})


def _run_job(segment: Segment, symbols: list[str], client: AiClient) -> None:
    outcome: dict = {"status": "error", "kind": _SEGMENT_KIND, "done": 0,
                     "total": len(symbols), "report": None, "result": None}
    try:
        blends, report = analyse_symbols(_repository, client, symbols, slot.set_progress)
        outcome.update(status=report.status, report=report.model_dump(),
                       done=(slot.current_job() or {}).get("done", 0))
        if blends:
            outcome["result"] = build_report(
                _repository, segment, blends, report.cost_usd).model_dump()
    except Exception:
        logger.exception("segment analysis failed")
    finally:
        slot.set_last(outcome)  # before the release, so a poll never falls between the two
        slot.release_ai_slot()


@router.post("/segments/run")
def segment_run(segment: Segment) -> JSONResponse:
    if not slot.try_acquire_ai_slot(_SEGMENT_KIND):
        return JSONResponse({"detail": "an AI job is already running"}, status_code=409)
    started = False
    try:
        _, budget, client = _services()
        symbols = _segment_symbols(segment)
        if client.is_configured():
            calls, cost = estimate(_repository, client, symbols)
            remaining = budget.remaining(2)
            if cost > remaining:
                return JSONResponse({
                    "ok": False, "uncached_calls": calls, "estimated_cost_usd": cost,
                    "remaining_usd": remaining,
                    "detail": "estimated cost exceeds the remaining AI budget"})
        slot.set_progress(0, len(symbols))
        threading.Thread(target=_run_job, args=(segment, symbols, client), daemon=True).start()
        started = True
        return JSONResponse({"ok": True, "total": len(symbols)})
    finally:
        if not started:
            slot.release_ai_slot()


@router.get("/jobs/current")
def current_job() -> JSONResponse:
    """The running AI job's progress, else the outcome of the last job (`kind`:
    segment_analysis, assessment, weekly_ai_analysis or deep_dive), else idle."""
    job = slot.current_job()
    if job is not None:
        return JSONResponse({"status": "running", "kind": job["kind"], "done": job["done"],
                             "total": job["total"], "subject": job["subject"],
                             "report": None, "result": None})
    return JSONResponse(slot.last() or {"status": "idle", "kind": None, "done": 0, "total": 0,
                                        "report": None, "result": None})


# ---- portfolio assessment ------------------------------------------------------------------
# Same slot and last-outcome store as segment runs; the job is one AI call (total = 1).

def _assessment_service(settings: AppSettingsService,
                        client: AiClient) -> assessment_svc.PortfolioAssessmentService:
    return assessment_svc.PortfolioAssessmentService(_repository, client, settings)


@router.post("/assessment/estimate")
def assessment_estimate() -> JSONResponse:
    settings, budget, client = _services()
    service = _assessment_service(settings, client)
    refusal = service.refusal()
    cost = service.estimate() if refusal is None else 0.0
    return JSONResponse({"ok": refusal is None, "detail": refusal, "estimated_cost_usd": cost,
                         "remaining_usd": budget.remaining(2)})


@router.post("/assessment/run")
def assessment_run() -> JSONResponse:
    if not slot.try_acquire_ai_slot(assessment_svc.SLOT_KIND):
        return JSONResponse({"detail": "an AI job is already running"}, status_code=409)
    started = False
    try:
        settings, budget, client = _services()
        service = _assessment_service(settings, client)
        refusal = service.refusal()  # not configured, or cloud with weight sharing off
        if refusal:
            return JSONResponse({"ok": False, "detail": refusal})
        cost, remaining = service.estimate(), budget.remaining(2)
        if cost > remaining:
            return JSONResponse({"ok": False, "estimated_cost_usd": cost, "remaining_usd": remaining,
                                 "detail": "estimated cost exceeds the remaining AI budget"})
        slot.set_progress(0, 1)
        # run_recorded records the outcome in the slot and releases it.
        threading.Thread(target=assessment_svc.run_recorded, args=(service,), daemon=True).start()
        started = True
        return JSONResponse({"ok": True, "total": 1})
    finally:
        if not started:
            slot.release_ai_slot()


@router.get("/assessment/latest")
def assessment_latest() -> JSONResponse:
    result = assessment_svc.latest(_repository)
    return JSONResponse({"assessment": result.model_dump(mode="json") if result else None})


# ---- deep dive -----------------------------------------------------------------------------
# Same slot and last-outcome store; `subject` in /jobs/current is the asset's symbol.

def _deep_dive_service(body: DeepDiveRequest, settings: AppSettingsService,
                       client: AiClient) -> deep_dive.DeepDiveService:
    return deep_dive.DeepDiveService(_repository, client, settings, body.symbol.strip().upper(),
                                     thorough=body.thorough)


@router.post("/deep-dive/estimate")
def deep_dive_estimate(body: DeepDiveRequest) -> JSONResponse:
    settings, budget, client = _services()
    service = _deep_dive_service(body, settings, client)
    refusal = service.refusal()
    return JSONResponse({
        "ok": refusal is None, "detail": refusal, "symbol": service.symbol,
        "estimated_cost_usd": service.estimate() if refusal is None else 0.0,
        "remaining_usd": budget.remaining(2), "warning": service.warning()})


@router.post("/deep-dive/run")
def deep_dive_run(body: DeepDiveRequest) -> JSONResponse:
    if not slot.try_acquire_ai_slot(deep_dive.SLOT_KIND, body.symbol.strip().upper()):
        return JSONResponse({"detail": "an AI job is already running"}, status_code=409)
    started = False
    try:
        settings, budget, client = _services()
        service = _deep_dive_service(body, settings, client)
        refusal = service.refusal()
        if refusal:
            return JSONResponse({"ok": False, "detail": refusal})
        cost, remaining = service.estimate(), budget.remaining(2)
        if cost > remaining:
            return JSONResponse({"ok": False, "estimated_cost_usd": cost, "remaining_usd": remaining,
                                 "detail": "estimated cost exceeds the remaining AI budget"})
        total = len(deep_dive.STEPS)
        slot.set_progress(0, total)
        # run_recorded records the outcome in the slot and releases it.
        threading.Thread(target=deep_dive.run_recorded, args=(service,), daemon=True).start()
        started = True
        return JSONResponse({"ok": True, "total": total})
    finally:
        if not started:
            slot.release_ai_slot()


@router.get("/deep-dive/suggestions")
def deep_dive_suggestions() -> JSONResponse:
    return JSONResponse({"suggestions": deep_dive.suggestions(_repository)})


@router.get("/deep-dive/{symbol}/latest")
def deep_dive_latest(symbol: str) -> JSONResponse:
    report = deep_dive.latest(_repository, symbol.strip().upper())
    return JSONResponse({"deep_dive": report.model_dump(mode="json") if report else None})


# ---- trades for a practice portfolio --------------------------------------------------------
# Same slot and last-outcome store; `subject` in /jobs/current is the portfolio's id.

@router.post("/practice/estimate")
def practice_estimate(body: PracticeRequest) -> JSONResponse:
    settings, budget, client = _services()
    advisor = practice_ai.PracticeAdvisor(_repository, client, settings, body.portfolio)
    refusal = advisor.refusal()
    return JSONResponse({"ok": refusal is None, "detail": refusal,
                         "estimated_cost_usd": advisor.estimate() if refusal is None else 0.0,
                         "remaining_usd": budget.remaining(2)})


@router.post("/practice/run")
def practice_run(body: PracticeRequest) -> JSONResponse:
    if not slot.try_acquire_ai_slot(practice_ai.SLOT_KIND, body.portfolio):
        return JSONResponse({"detail": "an AI job is already running"}, status_code=409)
    started = False
    try:
        settings, budget, client = _services()
        advisor = practice_ai.PracticeAdvisor(_repository, client, settings, body.portfolio)
        refusal = advisor.refusal()
        if refusal:
            return JSONResponse({"ok": False, "detail": refusal})
        if advisor.estimate() > budget.remaining(2):
            return JSONResponse({"ok": False, "detail": "The estimated cost is more than what is left of the AI budget."})
        slot.set_progress(0, 1)
        threading.Thread(target=practice_ai.run_recorded, args=(advisor,), daemon=True).start()
        started = True
        return JSONResponse({"ok": True, "total": 1})
    finally:
        if not started:
            slot.release_ai_slot()
