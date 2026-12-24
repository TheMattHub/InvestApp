from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from investapp.models import (
    AllocationBreakdown,
    GoalProgress,
    HoldingMetadata,
    IsinLookupResult,
    MoneySplit,
    PortfolioSummary,
    PortfolioValueHistory,
    SavingsGoal,
    TransactionInput,
    TrueReturns,
)
from investapp.routers.prices import daily_history
from investapp.routers.transactions import save
from investapp.services import company_exposure, listings, savings_goal
from investapp.services.isin_lookup import IsinLookupService
from investapp.services.money_split import split_money
from investapp.services.portfolio import PortfolioService
from investapp.services.transactions import TransactionService
from investapp.services.true_returns import true_returns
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


@router.get("/goal", response_model=GoalProgress | None)
def get_savings_goal(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> GoalProgress | None:
    """The savings goal and how it is going; null when none is set. 404 without a profile."""
    saved = repo.get_profile(profile_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Save your profile first.")
    goal = repo.get_goal(profile_id)
    return savings_goal.progress(repo, goal, saved[0], profile_id) if goal else None


@router.put("/goal", response_model=GoalProgress | None)
def save_savings_goal(
    goal: SavingsGoal,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> GoalProgress | None:
    today = datetime.now(UTC).date()
    if savings_goal.months_until(goal.target_date, today) < 1:
        raise HTTPException(status_code=422, detail="Choose a month in the future.")
    if goal.target_date.year > today.year + 80:
        raise HTTPException(status_code=422, detail="Choose a date within 80 years.")
    repo.save_goal(goal, profile_id)
    return get_savings_goal(profile_id, repo)


@router.delete("/goal", status_code=204)
def delete_savings_goal(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> None:
    repo.delete_goal(profile_id)


@router.get("/split", response_model=MoneySplit)
def split_new_money(
    amount: float | None = Query(None, ge=0, le=1e9, allow_inf_nan=False),
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> MoneySplit:
    """Divide new money towards the plan; without an amount, the profile's monthly budget."""
    saved = repo.get_profile(profile_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Save your profile first.")
    return split_money(repo, saved[0], amount, profile_id)


@router.get("/returns", response_model=TrueReturns)
def portfolio_true_returns(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> TrueReturns:
    return true_returns(repo, profile_id)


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


@router.get("/look-through")
def portfolio_look_through(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> dict[str, Any]:
    return company_exposure.CompanyExposureService(repo, portfolio_service).build(profile_id)


@router.post("/look-through/refresh")
def refresh_look_through(repo: AppRepository = Depends(get_repository)) -> dict[str, int]:
    """Download the held ETFs' company lists now, except those less than a day old."""
    counts = company_exposure.refresh_held_funds(repo, max_age=timedelta(days=1))
    if counts is None:
        raise HTTPException(status_code=409, detail="An update is already running.")
    return counts


@router.get("/isin/{isin}", response_model=IsinLookupResult)
def lookup_isin(isin: str, repo: AppRepository = Depends(get_repository)) -> IsinLookupResult:
    saved = repo.get_profile()
    return isin_service.lookup(isin, listings.home_exchange(saved[0].country) if saved else None)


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
    symbol = next(e.symbol for e in watchlist if e.entry_id == entry_id)
    trades = [t for t in TransactionService().list(profile_id, symbol) if t.kind in ("buy", "sell", "split")]
    if len(trades) != 1:
        raise HTTPException(status_code=409, detail="Correct the buys and sells of this asset instead.")
    old = trades[0]
    save(profile_id, correct={old.tx_id: TransactionInput(
        symbol=symbol, kind="buy", quantity=quantity, traded_at=purchase_date, price=old.price,
        fee=old.fee, currency=old.currency, note=old.note,
        is_external=is_external, asset_type=asset_type)})
    return repo.get_holding_metadata(entry_id)
