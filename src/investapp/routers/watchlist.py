from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from investapp.catalog import canonical_symbol, symbol_index
from investapp.models import (
    TransactionInput,
    WatchlistAddRequest,
    WatchlistEntry,
    WatchlistResponse,
)
from investapp.routers.transactions import save
from investapp.services import listings
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


def get_repository() -> AppRepository:
    return AppRepository()


@router.get("/", response_model=WatchlistResponse)
def list_watchlist(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> WatchlistResponse:
    return WatchlistResponse(entries=repo.get_watchlist(profile_id))


def listed_currency(request: WatchlistAddRequest) -> str | None:
    """The currency of the listing, for a price typed without one."""
    asset = symbol_index().get(request.symbol.upper()) if request.entry_price is not None else None
    return asset.price_currency if asset else None


def first_buy(request: WatchlistAddRequest) -> TransactionInput:
    """The purchase described by a "what I own" form. Answers 422 when it makes no sense."""
    try:
        return TransactionInput(
            kind="buy", traded_at=request.purchase_date, price=request.entry_price,
            currency=request.price_currency or listed_currency(request),
            **request.model_dump(include={
                "symbol", "quantity", "name", "asset_id", "is_external", "asset_type",
                "regions", "sectors", "themes"}),
        )
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_context=False, include_url=False)) from exc


@router.post("/", response_model=WatchlistEntry, status_code=201)
def add_to_watchlist(
    request: WatchlistAddRequest,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> WatchlistEntry:
    request = request.model_copy(update={
        "symbol": listings.typed_ticker(repo, request.symbol, request.price_currency)})
    # An entry saved under the plain ticker keeps it, so the same asset is not added twice.
    listings.adopt(repo, request.symbol)
    if not repo.is_on_watchlist(profile_id, request.symbol):
        request = request.model_copy(update={"symbol": canonical_symbol(request.symbol)})
    buy = first_buy(request) if request.quantity is not None else None
    entry = repo.add_to_watchlist(
        profile_id=profile_id,
        symbol=request.symbol,
        name=request.name,
        asset_id=request.asset_id,
        entry_price=request.entry_price,
        price_currency=request.price_currency,
        notes=request.notes,
    )
    if entry is None and buy is not None:  # watched, but maybe not owned yet
        watched = next(e for e in repo.get_watchlist(profile_id) if e.symbol == request.symbol)
        entry = watched if repo.get_holding_metadata(watched.entry_id) is None else None
    if entry is None:
        raise HTTPException(status_code=409, detail=f"{request.symbol} is already on the watchlist.")

    if buy is not None:
        save(profile_id, add=[buy])
        entry = entry.model_copy(update={
            "entry_price": request.entry_price, "price_currency": request.price_currency,
            "quantity": request.quantity, "purchase_date": request.purchase_date,
        })

    return entry


@router.delete("/{symbol}", status_code=204)
def remove_from_watchlist(
    symbol: str,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> None:
    removed = repo.remove_from_watchlist(profile_id=profile_id, symbol=symbol)
    if not removed:
        raise HTTPException(status_code=404, detail=f"{symbol} was not found on the watchlist.")
