from fastapi import APIRouter, Depends, HTTPException, Query

from investapp.models import (
    AllocationBreakdown,
    HoldingMetadata,
    IsinLookupResult,
    PortfolioSummary,
    PortfolioValueHistory,
)
from investapp.routers.prices import daily_history
from investapp.services.isin_lookup import IsinLookupService
from investapp.services.portfolio import PortfolioService, record_entry_fx
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])
portfolio_service = PortfolioService()
isin_service = IsinLookupService()


def get_repository() -> AppRepository:
    return AppRepository()


@router.get("/summary", response_model=PortfolioSummary)
def portfolio_summary(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> PortfolioSummary:
    return portfolio_service.get_portfolio_summary(profile_id, repo)


@router.get("/history", response_model=PortfolioValueHistory)
def portfolio_value_history(
    horizon: str = Query("1a", pattern="^(1m|3m|6m|1a|3a|5a|ytd|max)$"),
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> PortfolioValueHistory:
    """Value of today's holdings on each past day. Fetches missing price history on first use."""
    return portfolio_service.get_value_history(
        profile_id, repo, lambda symbol: daily_history(symbol, horizon)
    )


@router.get("/allocation", response_model=AllocationBreakdown)
def portfolio_allocation(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> AllocationBreakdown:
    return portfolio_service.get_allocation_breakdown(profile_id, repo)


@router.get("/isin/{isin}", response_model=IsinLookupResult)
def lookup_isin(isin: str) -> IsinLookupResult:
    return isin_service.lookup(isin)


@router.put("/holdings/{entry_id}/metadata", response_model=HoldingMetadata)
def update_holding_metadata(
    entry_id: int,
    quantity: float,
    purchase_date: str | None = None,
    is_external: bool = False,
    asset_type: str = "",
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> HoldingMetadata:
    watchlist = repo.get_watchlist(profile_id)
    if not any(e.entry_id == entry_id for e in watchlist):
        raise HTTPException(status_code=404, detail=f"Watchlist entry {entry_id} not found.")
    repo.save_holding_metadata(
        entry_id=entry_id,
        quantity=quantity,
        purchase_date=purchase_date,
        is_external=is_external,
        asset_type=asset_type,
    )
    record_entry_fx(repo, entry_id, profile_id)
    return repo.get_holding_metadata(entry_id)
