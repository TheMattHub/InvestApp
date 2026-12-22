from fastapi import APIRouter, Depends, HTTPException

from investapp.catalog import canonical_symbol
from investapp.models import WatchlistAddRequest, WatchlistEntry, WatchlistResponse
from investapp.routers.prices import ensure_price
from investapp.services.portfolio import record_entry_fx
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


def _watched_entry(
    repo: AppRepository, profile_id: str, request: WatchlistAddRequest
) -> WatchlistEntry | None:
    """The existing entry when the asset is watched but not owned yet, updated to the purchase."""
    entry = next(e for e in repo.get_watchlist(profile_id) if e.symbol == request.symbol)
    if repo.get_holding_metadata(entry.entry_id) is not None:
        return None
    # The price stored while watching is a reference price, never the cost of the purchase.
    repo.set_entry_price(entry.entry_id, request.entry_price, request.price_currency)
    return entry.model_copy(
        update={"entry_price": request.entry_price, "price_currency": request.price_currency}
    )


@router.post("/", response_model=WatchlistEntry, status_code=201)
def add_to_watchlist(
    request: WatchlistAddRequest,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> WatchlistEntry:
    # An entry saved under the plain ticker keeps it, so the same asset is not added twice.
    if not repo.is_on_watchlist(profile_id, request.symbol):
        request = request.model_copy(update={"symbol": canonical_symbol(request.symbol)})
    entry = repo.add_to_watchlist(
        profile_id=profile_id,
        symbol=request.symbol,
        name=request.name,
        asset_id=request.asset_id,
        entry_price=request.entry_price,
        price_currency=request.price_currency,
        notes=request.notes,
    )
    if entry is None and request.quantity is not None:
        entry = _watched_entry(repo, profile_id, request)
    if entry is None:
        raise HTTPException(status_code=409, detail=f"{request.symbol} is already on the watchlist.")

    # Persist holding metadata when quantity is provided.
    if request.quantity is not None:
        repo.save_holding_metadata(
            entry_id=entry.entry_id,
            quantity=request.quantity,
            purchase_date=request.purchase_date,
            is_external=request.is_external,
            asset_type=request.asset_type,
            regions=request.regions,
            sectors=request.sectors,
            themes=request.themes,
        )
        ensure_price(entry.symbol)
        record_entry_fx(repo, entry.entry_id, profile_id)
        entry = entry.model_copy(
            update={"quantity": request.quantity, "purchase_date": request.purchase_date}
        )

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
