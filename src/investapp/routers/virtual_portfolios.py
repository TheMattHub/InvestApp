from fastapi import APIRouter, Depends, HTTPException

from investapp.models import (
    CloneFromRealRequest,
    SimulationResult,
    VirtualHolding,
    VirtualHoldingAddRequest,
    VirtualHoldingUpdateRequest,
    VirtualPortfolio,
    VirtualPortfolioCreateRequest,
    VirtualPortfolioWithHoldings,
    WhatIfRequest,
)
from investapp.services.simulation import SimulationService
from investapp.services.virtual_portfolio import VirtualPortfolioService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/virtual-portfolios", tags=["virtual-portfolios"])
vp_service = VirtualPortfolioService()
sim_service = SimulationService()


def get_repository() -> AppRepository:
    return AppRepository()


@router.get("/", response_model=list[VirtualPortfolio])
def list_virtual_portfolios(
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> list[VirtualPortfolio]:
    return repo.list_virtual_portfolios(profile_id)


@router.post("/", response_model=VirtualPortfolio, status_code=201)
def create_virtual_portfolio(
    request: VirtualPortfolioCreateRequest,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> VirtualPortfolio:
    portfolio = vp_service.create(
        profile_id=profile_id,
        name=request.name,
        description=request.description,
        strategy_notes=request.strategy_notes,
        repo=repo,
    )
    if portfolio is None:
        raise HTTPException(status_code=409, detail=f"A portfolio named '{request.name}' already exists.")
    return portfolio


@router.get("/{portfolio_id}", response_model=VirtualPortfolioWithHoldings)
def get_virtual_portfolio(
    portfolio_id: int,
    repo: AppRepository = Depends(get_repository),
) -> VirtualPortfolioWithHoldings:
    result = vp_service.get_with_holdings(portfolio_id, repo)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")
    return result


@router.delete("/{portfolio_id}", status_code=204)
def delete_virtual_portfolio(
    portfolio_id: int,
    repo: AppRepository = Depends(get_repository),
) -> None:
    deleted = repo.soft_delete_virtual_portfolio(portfolio_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")


@router.get("/{portfolio_id}/holdings", response_model=list[VirtualHolding])
def list_holdings(
    portfolio_id: int,
    repo: AppRepository = Depends(get_repository),
) -> list[VirtualHolding]:
    if repo.get_virtual_portfolio(portfolio_id) is None:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")
    return repo.get_virtual_holdings(portfolio_id)


@router.post("/{portfolio_id}/holdings", response_model=VirtualHolding, status_code=201)
def add_holding(
    portfolio_id: int,
    request: VirtualHoldingAddRequest,
    repo: AppRepository = Depends(get_repository),
) -> VirtualHolding:
    if repo.get_virtual_portfolio(portfolio_id) is None:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")
    holding = repo.add_virtual_holding(
        portfolio_id=portfolio_id,
        symbol=request.symbol,
        name=request.name,
        asset_type=request.asset_type,
        quantity=request.quantity,
        entry_price=request.entry_price,
        regions=request.regions,
        sectors=request.sectors,
        themes=request.themes,
        entry_date=request.entry_date,
        currency=request.currency,
    )
    if holding is None:
        raise HTTPException(status_code=409, detail=f"{request.symbol} already exists in this portfolio.")
    return holding


@router.put("/{portfolio_id}/holdings/{holding_id}", response_model=VirtualHolding)
def update_holding(
    portfolio_id: int,
    holding_id: int,
    request: VirtualHoldingUpdateRequest,
    repo: AppRepository = Depends(get_repository),
) -> VirtualHolding:
    holding = repo.update_virtual_holding(
        holding_id=holding_id,
        name=request.name,
        quantity=request.quantity,
        entry_price=request.entry_price,
        entry_date=request.entry_date,
        currency=request.currency,
        regions=request.regions,
        sectors=request.sectors,
        themes=request.themes,
    )
    if holding is None:
        raise HTTPException(status_code=404, detail=f"Holding {holding_id} not found.")
    return holding


@router.delete("/{portfolio_id}/holdings/{holding_id}", status_code=204)
def remove_holding(
    portfolio_id: int,
    holding_id: int,
    repo: AppRepository = Depends(get_repository),
) -> None:
    removed = repo.remove_virtual_holding(holding_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Holding {holding_id} not found.")


@router.post("/clone-from-real", response_model=VirtualPortfolioWithHoldings, status_code=201)
def clone_from_real(
    request: CloneFromRealRequest,
    profile_id: str = DEFAULT_PROFILE_ID,
    repo: AppRepository = Depends(get_repository),
) -> VirtualPortfolioWithHoldings:
    result = vp_service.clone_from_real(
        profile_id=profile_id,
        name=request.name,
        description=request.description,
        strategy_notes=request.strategy_notes,
        repo=repo,
    )
    if result is None:
        raise HTTPException(status_code=409, detail=f"A portfolio named '{request.name}' already exists.")
    return result


@router.get("/{portfolio_id}/performance", response_model=SimulationResult)
def portfolio_performance(
    portfolio_id: int,
    start_date: str,
    end_date: str | None = None,
    repo: AppRepository = Depends(get_repository),
) -> SimulationResult:
    """Lightweight performance view using only existing price snapshots (no external fetch)."""
    if repo.get_virtual_portfolio(portfolio_id) is None:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")
    return sim_service.simulate_portfolio(
        portfolio_id=portfolio_id,
        start_date=start_date,
        end_date=end_date,
        repo=repo,
        fetch_missing=False,
    )


@router.get("/{portfolio_id}/simulate", response_model=SimulationResult)
def simulate_portfolio(
    portfolio_id: int,
    start_date: str,
    end_date: str | None = None,
    repo: AppRepository = Depends(get_repository),
) -> SimulationResult:
    """Full simulation — backfills missing price history from Yahoo Finance."""
    if repo.get_virtual_portfolio(portfolio_id) is None:
        raise HTTPException(status_code=404, detail=f"Portfolio {portfolio_id} not found.")
    return sim_service.simulate_portfolio(
        portfolio_id=portfolio_id,
        start_date=start_date,
        end_date=end_date,
        repo=repo,
        fetch_missing=True,
    )


@router.post("/what-if", response_model=SimulationResult, status_code=200)
def what_if_simulation(
    request: WhatIfRequest,
    repo: AppRepository = Depends(get_repository),
) -> SimulationResult:
    """Ad-hoc simulation for a hypothetical portfolio without saving it."""
    from datetime import date

    holdings = [
        VirtualHolding(
            holding_id=-1,
            portfolio_id=-1,
            symbol=a.symbol.upper(),
            name=a.name,
            asset_type=a.asset_type,
            regions=a.regions,
            sectors=a.sectors,
            themes=a.themes,
            quantity=a.quantity,
            entry_price=a.entry_price,
            entry_date=a.entry_date,
            currency=a.currency,
        )
        for a in request.assets
    ]
    end = request.end_date or date.today().isoformat()
    return sim_service.simulate(
        holdings=holdings,
        start_date=request.start_date,
        end_date=end,
        repo=repo,
        portfolio_id=None,
        portfolio_name=request.name,
    )
