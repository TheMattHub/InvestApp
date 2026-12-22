"""The Trading page's endpoints: what only the signed-in user may do. No AI tool may call these."""

from typing import Any

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from investapp.services.trading import controls
from investapp.services.trading.engine import ApprovalError, TradingEngine
from investapp.services.trading.ledger import LedgerBroken
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/trading", tags=["trading"])
_repository = AppRepository()


class ControlsChange(BaseModel):
    changes: dict[str, Any]
    password: str | None = None


class PasswordChange(BaseModel):
    new: str = Field(max_length=200)
    old: str | None = None


class Simulation(BaseModel):
    cash: float
    copy_holdings: bool = True
    password: str | None = None


class LockRequest(BaseModel):
    symbol: str


class Approval(BaseModel):
    fingerprint: str


def _engine() -> TradingEngine:
    return TradingEngine(_repository)


async def _run(func, *args) -> JSONResponse:
    try:
        await run_in_threadpool(func, *args)
        return JSONResponse(await run_in_threadpool(_engine().state))
    except controls.PasswordNeeded as exc:
        return JSONResponse({"detail": str(exc), "password_needed": True}, status_code=403)
    except LedgerBroken:
        return JSONResponse({"detail": "The trading log failed its check, so trading is stopped."}, status_code=409)
    except LookupError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=404)
    except ApprovalError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except controls.ControlError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=422)


@router.get("/state")
def trading_state() -> JSONResponse:
    return JSONResponse(_engine().state())


@router.post("/controls")
async def change_controls(body: ControlsChange) -> JSONResponse:
    def apply() -> None:
        resuming = body.changes.get("paused") is False
        controls.change(body.changes, body.password, _engine().result_now() if resuming else None)

    return await _run(apply)


@router.post("/locks")
async def lock_asset(body: LockRequest) -> JSONResponse:
    """Adds a lock with the asset's name and ISIN, so that it also covers other listings of it."""
    return await _run(_engine().lock_asset, body.symbol)


@router.post("/pause")
async def pause() -> JSONResponse:
    return await _run(_engine().pause, "user", "Paused by you.")


@router.post("/password")
async def set_password(body: PasswordChange) -> JSONResponse:
    return await _run(controls.set_password, body.new, body.old)


@router.post("/simulation")
async def open_simulation(body: Simulation) -> JSONResponse:
    return await _run(_engine().open_simulation, body.cash, body.copy_holdings, body.password)


@router.post("/orders/{order_id}/approve")
async def approve(order_id: str, body: Approval) -> JSONResponse:
    return await _run(_engine().approve, order_id, body.fingerprint)


@router.post("/orders/{order_id}/decline")
async def decline(order_id: str) -> JSONResponse:
    return await _run(_engine().decline, order_id)
