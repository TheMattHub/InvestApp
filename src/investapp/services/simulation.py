from datetime import date

from investapp.models import SimulationDataPoint, SimulationResult, VirtualHolding
from investapp.services.providers import YahooQuoteProvider
from investapp.storage import AppRepository

_yahoo = YahooQuoteProvider()


def _today() -> str:
    return date.today().isoformat()


class SimulationService:
    def simulate(
        self,
        holdings: list[VirtualHolding],
        start_date: str,
        end_date: str | None,
        repo: AppRepository,
        portfolio_id: int | None = None,
        portfolio_name: str = "Portfolio",
    ) -> SimulationResult:
        end = end_date or _today()
        missing_symbols: list[str] = []
        notes: list[str] = []

        # Build per-symbol price series: {symbol: {date_str: price}}
        price_series: dict[str, dict[str, float]] = {}
        for h in holdings:
            history = repo.get_price_history(h.symbol, start_date, end)
            if len(history) < 3:
                # Try to backfill from Yahoo.
                fetched = _yahoo.fetch_historical_prices(h.symbol, start_date, end)
                if fetched:
                    repo.bulk_save_price_snapshots(fetched)
                    history = repo.get_price_history(h.symbol, start_date, end)
                    notes.append(f"Backfilled {len(fetched)} price points for {h.symbol} from Yahoo.")
                else:
                    missing_symbols.append(h.symbol)
                    notes.append(f"No price history available for {h.symbol} — excluded from simulation.")

            price_series[h.symbol] = {snap.recorded_at: snap.price for snap in history}

        # Union of all dates present across all symbols.
        all_dates = sorted(
            {d for series in price_series.values() for d in series}
        )

        if not all_dates:
            return SimulationResult(
                portfolio_id=portfolio_id,
                portfolio_name=portfolio_name,
                start_date=start_date,
                end_date=end,
                initial_cost_basis=0.0,
                final_value=0.0,
                total_return_pct=0.0,
                data_points=[],
                missing_price_symbols=missing_symbols,
                data_source_notes=notes,
            )

        total_cost_basis = sum(h.entry_price * h.quantity for h in holdings)
        active_holdings = [h for h in holdings if h.symbol not in missing_symbols]

        data_points: list[SimulationDataPoint] = []
        for day in all_dates:
            portfolio_value = 0.0
            for h in active_holdings:
                price = _last_known_price(price_series[h.symbol], day)
                if price is not None:
                    portfolio_value += price * h.quantity
                else:
                    # Fall back to cost basis for this holding.
                    portfolio_value += h.entry_price * h.quantity

            return_pct = (
                (portfolio_value - total_cost_basis) / total_cost_basis * 100
                if total_cost_basis > 0
                else 0.0
            )
            data_points.append(
                SimulationDataPoint(
                    date=day,
                    portfolio_value=round(portfolio_value, 2),
                    cost_basis=round(total_cost_basis, 2),
                    total_return_pct=round(return_pct, 2),
                )
            )

        final_value = data_points[-1].portfolio_value if data_points else total_cost_basis
        total_return = (
            (final_value - total_cost_basis) / total_cost_basis * 100
            if total_cost_basis > 0
            else 0.0
        )

        return SimulationResult(
            portfolio_id=portfolio_id,
            portfolio_name=portfolio_name,
            start_date=start_date,
            end_date=end,
            initial_cost_basis=round(total_cost_basis, 2),
            final_value=round(final_value, 2),
            total_return_pct=round(total_return, 2),
            data_points=data_points,
            missing_price_symbols=missing_symbols,
            data_source_notes=notes,
        )

    def simulate_portfolio(
        self,
        portfolio_id: int,
        start_date: str,
        end_date: str | None,
        repo: AppRepository,
        fetch_missing: bool = True,
    ) -> SimulationResult:
        portfolio = repo.get_virtual_portfolio(portfolio_id)
        if portfolio is None:
            return SimulationResult(
                portfolio_id=portfolio_id,
                portfolio_name="Unknown",
                start_date=start_date,
                end_date=end_date or _today(),
                initial_cost_basis=0.0,
                final_value=0.0,
                total_return_pct=0.0,
                data_points=[],
                missing_price_symbols=[],
                data_source_notes=["Portfolio not found."],
            )
        holdings = repo.get_virtual_holdings(portfolio_id)

        if not fetch_missing:
            # Performance mode: only use existing price snapshots, no Yahoo fetch.
            return self._simulate_offline(holdings, start_date, end_date or _today(), portfolio_id, portfolio.name, repo)

        return self.simulate(
            holdings=holdings,
            start_date=start_date,
            end_date=end_date,
            repo=repo,
            portfolio_id=portfolio_id,
            portfolio_name=portfolio.name,
        )

    def _simulate_offline(
        self,
        holdings: list[VirtualHolding],
        start_date: str,
        end_date: str,
        portfolio_id: int | None,
        portfolio_name: str,
        repo: AppRepository,
    ) -> SimulationResult:
        """Simulate using only existing SQLite price data — no external fetch."""
        price_series: dict[str, dict[str, float]] = {}
        missing: list[str] = []
        for h in holdings:
            history = repo.get_price_history(h.symbol, start_date, end_date)
            if history:
                price_series[h.symbol] = {snap.recorded_at: snap.price for snap in history}
            else:
                missing.append(h.symbol)

        all_dates = sorted({d for s in price_series.values() for d in s})
        active = [h for h in holdings if h.symbol not in missing]
        total_cost_basis = sum(h.entry_price * h.quantity for h in holdings)

        data_points: list[SimulationDataPoint] = []
        for day in all_dates:
            pv = 0.0
            for h in active:
                price = _last_known_price(price_series[h.symbol], day)
                pv += (price or h.entry_price) * h.quantity
            ret = (pv - total_cost_basis) / total_cost_basis * 100 if total_cost_basis > 0 else 0.0
            data_points.append(
                SimulationDataPoint(
                    date=day,
                    portfolio_value=round(pv, 2),
                    cost_basis=round(total_cost_basis, 2),
                    total_return_pct=round(ret, 2),
                )
            )

        final = data_points[-1].portfolio_value if data_points else total_cost_basis
        total_ret = (final - total_cost_basis) / total_cost_basis * 100 if total_cost_basis > 0 else 0.0
        return SimulationResult(
            portfolio_id=portfolio_id,
            portfolio_name=portfolio_name,
            start_date=start_date,
            end_date=end_date,
            initial_cost_basis=round(total_cost_basis, 2),
            final_value=round(final, 2),
            total_return_pct=round(total_ret, 2),
            data_points=data_points,
            missing_price_symbols=missing,
            data_source_notes=["Offline mode — only existing price snapshots used."] if missing else [],
        )


def _last_known_price(series: dict[str, float], target_date: str) -> float | None:
    """Return the most recent price on or before target_date using forward-fill."""
    best = None
    for d, price in series.items():
        if d <= target_date:
            if best is None or d > best[0]:
                best = (d, price)
    return best[1] if best else None
