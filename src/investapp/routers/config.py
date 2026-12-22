from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from investapp.services.app_settings import (
    ALL_KEYS,
    SECRET_KEYS,
    SECRET_PLACEHOLDER,
    AppSettingsService,
)
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/config", tags=["config"])
_repository = AppRepository()


@router.get("/")
def get_config() -> JSONResponse:
    svc = AppSettingsService(_repository)
    masked = {
        k: (SECRET_PLACEHOLDER if v else "") if k in SECRET_KEYS else v
        for k, v in svc.get_all().items()
    }
    # The browser takes its list of secret inputs from here instead of keeping its own copy.
    masked["secret_keys"] = sorted(SECRET_KEYS & set(ALL_KEYS))
    return JSONResponse(masked)


@router.post("/")
async def save_config(request: Request) -> JSONResponse:
    body = await request.json()
    svc = AppSettingsService(_repository)
    to_save = {
        k: str(v)
        for k, v in body.items()
        if k in ALL_KEYS and not (k in SECRET_KEYS and v == SECRET_PLACEHOLDER)
    }
    svc.save(to_save)
    return JSONResponse({"ok": True})
