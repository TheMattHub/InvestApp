"""The record of buys, sells, dividends and fees."""
from fastapi import APIRouter, HTTPException

from investapp.models import Transaction, TransactionChange, TransactionInput
from investapp.routers.prices import ensure_price
from investapp.services.portfolio import record_entry_fx
from investapp.services.transactions import TransactionError, TransactionService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/transactions", tags=["transactions"])
_service = TransactionService()


def save(profile_id: str = DEFAULT_PROFILE_ID, **changes) -> TransactionChange:
    """TransactionService.apply for request handlers: a refused change answers 422, and new
    holdings get their price and purchase-date exchange rate (a failure there never undoes it)."""
    try:
        change = _service.apply(profile_id=profile_id, **changes)
    except TransactionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    after_save(change, profile_id)
    return change


def after_save(change: TransactionChange, profile_id: str = DEFAULT_PROFILE_ID) -> None:
    """Fetch what a changed holding still lacks. Never raises."""
    repo = AppRepository()
    held = repo.get_all_holding_metadata(profile_id)
    for entry in repo.get_watchlist(profile_id):
        if entry.symbol in change.symbols and entry.entry_id in held:
            ensure_price(entry.symbol)
            record_entry_fx(repo, entry.entry_id, profile_id)


@router.get("/", response_model=list[Transaction])
def list_transactions(
    symbol: str | None = None, profile_id: str = DEFAULT_PROFILE_ID
) -> list[Transaction]:
    return _service.list(profile_id, symbol)


@router.post("/", response_model=TransactionChange, status_code=201)
def add_transactions(
    entries: list[TransactionInput], profile_id: str = DEFAULT_PROFILE_ID
) -> TransactionChange:
    """Record several entries, all or none."""
    return save(profile_id, add=entries)


@router.put("/{tx_id}", response_model=TransactionChange)
def correct_transaction(
    tx_id: int, entry: TransactionInput, profile_id: str = DEFAULT_PROFILE_ID
) -> TransactionChange:
    return save(profile_id, correct={tx_id: entry})


@router.delete("/{tx_id}", response_model=TransactionChange)
def delete_transaction(tx_id: int, profile_id: str = DEFAULT_PROFILE_ID) -> TransactionChange:
    return save(profile_id, delete=[tx_id])
