from investapp.models import VirtualHolding, VirtualPortfolio, VirtualPortfolioWithHoldings
from investapp.services.portfolio import PortfolioService
from investapp.storage import AppRepository

_portfolio_service = PortfolioService()


class VirtualPortfolioService:
    def create(
        self,
        profile_id: str,
        name: str,
        description: str,
        strategy_notes: str,
        repo: AppRepository,
    ) -> VirtualPortfolio | None:
        return repo.create_virtual_portfolio(
            profile_id=profile_id,
            name=name,
            description=description,
            strategy_notes=strategy_notes,
        )

    def get_with_holdings(
        self,
        portfolio_id: int,
        repo: AppRepository,
    ) -> VirtualPortfolioWithHoldings | None:
        portfolio = repo.get_virtual_portfolio(portfolio_id)
        if portfolio is None:
            return None
        holdings = repo.get_virtual_holdings(portfolio_id)
        return VirtualPortfolioWithHoldings(portfolio=portfolio, holdings=holdings)

    def clone_from_real(
        self,
        profile_id: str,
        name: str,
        description: str,
        strategy_notes: str,
        repo: AppRepository,
    ) -> VirtualPortfolioWithHoldings | None:
        enriched = _portfolio_service.get_enriched_holdings(profile_id, repo)
        holdings_with_quantity = [h for h in enriched if h.quantity > 0]

        portfolio = repo.create_virtual_portfolio(
            profile_id=profile_id,
            name=name,
            description=description,
            strategy_notes=strategy_notes,
        )
        if portfolio is None:
            return None

        created_holdings: list[VirtualHolding] = []
        for h in holdings_with_quantity:
            currency = h.price_currency or "EUR"
            # Resolve entry_price from entry_price field or fallback to 0
            entry_price = h.entry_price or 0.0

            vh = repo.add_virtual_holding(
                portfolio_id=portfolio.portfolio_id,
                symbol=h.symbol,
                name=h.name,
                asset_type=h.asset_type,
                quantity=h.quantity,
                entry_price=entry_price,
                regions=h.regions,
                sectors=h.sectors,
                themes=h.themes,
                entry_date=h.purchase_date,
                currency=currency,
            )
            if vh:
                created_holdings.append(vh)

        return VirtualPortfolioWithHoldings(portfolio=portfolio, holdings=created_holdings)
