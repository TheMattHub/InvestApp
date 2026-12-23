"""The Trading page's endpoints: what only the signed-in user may do. No AI tool may call these."""

import threading
from typing import Any

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from investapp.services.trading import controls, practice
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


class NewPortfolio(BaseModel):
    name: str = Field(max_length=200)
    goal: str = Field(default="", max_length=2000)
    cash: float
    copy_holdings: bool = False
    run_by: str = "me"
    password: str | None = None
    companies: list[str] = Field(default_factory=list, max_length=100)
    months: int = 6


class Reviews(BaseModel):
    every_days: int


class RunBy(BaseModel):
    run_by: str
    password: str | None = None


class HandTrade(BaseModel):
    """One size. Without `seen_unit`, the answer is only a review."""

    request_id: str = Field(max_length=80)
    symbol: str
    side: str
    note: str = Field(default="", max_length=2000)
    quantity: float | None = None
    amount: float | None = None
    percent_of_position: float | None = None
    seen_unit: float | None = None


class LockRequest(BaseModel):
    symbol: str


class Approval(BaseModel):
    fingerprint: str


def _engine() -> TradingEngine:
    return TradingEngine(_repository)


async def _answer(func, *args) -> JSONResponse:
    try:
        return JSONResponse(await run_in_threadpool(func, *args))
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


async def _run(func, *args) -> JSONResponse:
    """Make a change and answer with the Trading page's new state."""
    def run() -> dict[str, Any]:
        func(*args)
        return _engine().state()

    return await _answer(run)


async def _run_practice(func, *args) -> JSONResponse:
    """The same for the Practice page. What `func` returns goes along as `done`."""
    def run() -> dict[str, Any]:
        done = func(*args)
        return {**practice.overview(_engine()), "done": done}

    return await _answer(run)


@router.get("/state")
def trading_state() -> JSONResponse:
    return JSONResponse(_engine().state())


@router.post("/controls")
async def change_controls(body: ControlsChange) -> JSONResponse:
    def apply() -> None:
        resuming = body.changes.get("paused") is False
        controls.change(body.changes, body.password, _engine().results_now() if resuming else None)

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


@router.post("/orders/{order_id}/approve")
async def approve(order_id: str, body: Approval) -> JSONResponse:
    return await _run(_engine().approve, order_id, body.fingerprint)


@router.post("/orders/{order_id}/decline")
async def decline(order_id: str) -> JSONResponse:
    return await _run(_engine().decline, order_id)


# ── Practice portfolios ───────────────────────────────────────────────

@router.get("/practice")
def practice_overview() -> JSONResponse:
    return JSONResponse(practice.overview(_engine()))


@router.post("/practice")
async def create_practice(body: NewPortfolio) -> JSONResponse:
    answer = await _run_practice(practice.create, _engine(), body.name, body.goal, body.cash, body.copy_holdings,
                                 body.run_by, body.password, body.companies, body.months)
    if body.companies and answer.status_code == 200:  # price history for the comparison and the AI
        threading.Thread(target=practice.run_value_job, name="practice-start", daemon=True).start()
    return answer


@router.get("/practice/companies")
def suggest_companies(index: str, count: int = 10) -> JSONResponse:
    """Companies drawn by lot from an index, for a new experiment."""
    return JSONResponse(practice.suggest_companies(_repository, index, count))


@router.post("/practice/{account_id}/reviews")
async def practice_reviews(account_id: str, body: Reviews) -> JSONResponse:
    return await _run_practice(practice.set_review_every, account_id, body.every_days)


@router.post("/practice/{account_id}/run-by")
async def practice_run_by(account_id: str, body: RunBy) -> JSONResponse:
    return await _run_practice(practice.set_run_by, account_id, body.run_by, body.password)


@router.post("/practice/{account_id}/close")
async def close_practice(account_id: str) -> JSONResponse:
    return await _run_practice(practice.close, account_id)


@router.post("/practice/{account_id}/trade")
async def practice_trade(account_id: str, body: HandTrade) -> JSONResponse:
    sizes = {k: getattr(body, k) for k in ("quantity", "amount", "percent_of_position")}
    args = (_engine(), account_id, body.request_id, body.symbol, body.side,
            {k: v for k, v in sizes.items() if v is not None}, body.note, body.seen_unit)
    if body.seen_unit is None:
        return await _answer(practice.trade, *args)
    return await _run_practice(practice.trade, *args)
