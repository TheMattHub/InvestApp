from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from investapp.services.app_settings import ALL_KEYS, AppSettingsService
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/config", tags=["config"])
_repository = AppRepository()


@router.get("/")
def get_config() -> JSONResponse:
    svc = AppSettingsService(_repository)
    return JSONResponse(svc.get_all())


@router.post("/")
async def save_config(request: Request) -> JSONResponse:
    body = await request.json()
    svc = AppSettingsService(_repository)
    to_save = {k: str(v) for k, v in body.items() if k in ALL_KEYS}
    svc.save(to_save)
    return JSONResponse({"ok": True})
