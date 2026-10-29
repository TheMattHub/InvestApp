import math

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from investapp.models import AiRequest
from investapp.services.ai_budget import AiBudget, _month_start_iso
from investapp.services.ai_client import AiClient
from investapp.services.caps import CAP_KEYS, CapDecisionError, current_caps, decide, outer_bounds
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/ai", tags=["ai"])
_repository = AppRepository()


def _services() -> tuple[AppSettingsService, AiBudget, AiClient]:
    settings = AppSettingsService(_repository)
    budget = AiBudget(_repository, settings)
    return settings, budget, AiClient(_repository, settings, budget)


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
