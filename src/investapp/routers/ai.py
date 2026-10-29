from fastapi import APIRouter
from fastapi.responses import JSONResponse

from investapp.models import AiRequest
from investapp.services.ai_budget import AiBudget, _month_start_iso
from investapp.services.ai_client import AiClient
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
        "share_portfolio_weights": settings.get("ai_share_portfolio_weights") == "1",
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
