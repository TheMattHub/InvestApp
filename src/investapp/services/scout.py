"""Alpha Vantage Scout — daily discovery scan for symbols outside the main universe.

Alpha Vantage's free tier (25 req/day, 5 req/min) is incompatible with the real-time
provider stack, so we use that budget here instead: each day we pull quotes for up to
20 curated symbols that are NOT already in the loaded universe, surfacing potential
additions the user can promote to the watchlist.

The scout reuses AlphaVantageQuoteProvider for the HTTP work (no provider duplication)
and persists results to the `scout_observations` table for the dashboard to render.
"""
from investapp.catalog import load_universe
from investapp.config import get_settings
from investapp.services.providers import AlphaVantageQuoteProvider
from investapp.storage import AppRepository

_SCOUT_UNIVERSE: list[str] = [
    "SMH",   # VanEck Semiconductor ETF
    "XLY",   # Consumer Discretionary Select Sector SPDR
    "XLP",   # Consumer Staples Select Sector SPDR
    "XLV",   # Health Care Select Sector SPDR
    "XLU",   # Utilities Select Sector SPDR
    "XLRE",  # Real Estate Select Sector SPDR
    "DIA",   # SPDR Dow Jones Industrial Average ETF
    "IWM",   # iShares Russell 2000 ETF
    "EFA",   # iShares MSCI EAFE ETF (developed ex-US/Canada)
    "VIG",   # Vanguard Dividend Appreciation ETF
    "VYM",   # Vanguard High Dividend Yield ETF
    "MTUM",  # iShares MSCI USA Momentum Factor ETF
    "USMV",  # iShares MSCI USA Min Vol Factor ETF
    "SLV",   # iShares Silver Trust
    "USO",   # United States Oil Fund
    "COST",  # Costco Wholesale Corp.
    "LLY",   # Eli Lilly & Co.
    "UNH",   # UnitedHealth Group Inc.
    "MA",    # Mastercard Inc.
    "BRK.B", # Berkshire Hathaway Class B
]


class AlphaVantageScoutService:
    """Daily scout that uses Alpha Vantage to fetch quotes for symbols outside the
    main universe."""

    def __init__(self, repository: AppRepository | None = None) -> None:
        self.repository = repository or AppRepository()

    def _scout_symbols(self) -> list[str]:
        """Return curated scout symbols that are not already in the loaded universe.

        Symbols are checked against the bare ticker (no exchange suffix) since the
        universe uses suffixes like '.US'."""
        catalog_symbols = {c.symbol.upper() for c in load_universe()}
        result: list[str] = []
        for symbol in _SCOUT_UNIVERSE:
            us_suffixed = f"{symbol}.US"
            if symbol.upper() in catalog_symbols:
                continue
            if us_suffixed.upper() in catalog_symbols:
                continue
            result.append(symbol)
        return result

    def run_scout(self) -> dict:
        settings = get_settings()
        if not settings.alpha_vantage_key:
            return {"status": "skipped", "reason": "no_api_key", "fetched": 0}

        symbols = self._scout_symbols()
        if not symbols:
            return {"status": "skipped", "reason": "no_symbols", "fetched": 0}

        provider = AlphaVantageQuoteProvider(settings.alpha_vantage_key)
        quotes = provider.fetch_quotes(symbols)

        saved = 0
        for symbol, quote in quotes.items():
            self.repository.save_scout_observation(
                symbol=symbol,
                price=quote.latest_price,
                price_currency=quote.price_currency,
                change_percent=quote.price_change_percent,
                data_source=quote.source,
            )
            saved += 1

        return {
            "status": "completed",
            "fetched": saved,
            "requested": len(symbols),
        }
