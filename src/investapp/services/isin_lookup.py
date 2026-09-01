from functools import lru_cache

import httpx

from investapp.catalog import load_catalog
from investapp.models import AssetCandidate, IsinLookupResult


@lru_cache(maxsize=1)
def _catalog_by_isin() -> dict[str, AssetCandidate]:
    """Lazy ISIN → AssetCandidate index built from the full catalog."""
    return {a.isin.upper(): a for a in load_catalog() if a.isin}

# Bloomberg exchange codes used by OpenFIGI → InvestApp region labels.
_EXCH_TO_REGIONS: dict[str, list[str]] = {
    "US": ["United States"],   # NASDAQ
    "UN": ["United States"],   # NYSE
    "UA": ["United States"],   # NYSE American
    "UR": ["United States"],   # NYSE Arca
    "UF": ["United States"],   # OTC / Pink Sheets
    "LN": ["Europe"],          # London
    "FP": ["Europe"],          # Euronext Paris
    "GY": ["Europe"],          # Xetra (Germany)
    "IM": ["Europe"],          # Borsa Italiana (Milan)
    "SM": ["Europe"],          # Bolsa Madrid
    "NA": ["Europe"],          # Euronext Amsterdam
    "BB": ["Europe"],          # Euronext Brussels
    "SW": ["Europe"],          # SIX Swiss Exchange
    "AV": ["Europe"],          # Vienna
    "PW": ["Europe"],          # Warsaw
    "DC": ["Europe"],          # Copenhagen
    "HB": ["Europe"],          # Helsinki
    "NO": ["Europe"],          # Oslo
    "SS": ["Europe"],          # Stockholm
    "JP": ["Asia"],
    "HK": ["Asia"],
    "AU": ["Asia"],            # Australian Securities Exchange
    "SP": ["Asia"],            # Singapore
    "TW": ["Asia"],            # Taiwan
    "KS": ["Asia"],            # Korea
    "IS": ["Asia"],            # Bombay / NSE India
    "CF": ["Canada"],
    "CT": ["Canada"],
    "CN": ["Canada"],
}

# OpenFIGI security type strings → InvestApp asset_type values.
_TYPE_MAP: dict[str, str] = {
    "Common Stock": "stock",
    "Preferred Stock": "stock",
    "ETF": "etf",
    "ETP": "etf",
    "Exchange Traded Product": "etf",
    "Mutual Fund": "fund",
    "Open-End Fund": "fund",
    "Closed-End Fund": "fund",
    "Unit Investment Trust": "fund",
    "Corporate Bond": "bond",
    "Government Bond": "bond",
    "Bond": "bond",
    "Note": "bond",
}

_OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"


class IsinLookupService:
    def lookup(self, isin: str) -> IsinLookupResult:
        isin = isin.strip().upper()
        if not isin:
            return IsinLookupResult(isin=isin, found=False, source="not_found")

        # 1. Check our own catalog first — instant, no network.
        catalog = _catalog_by_isin()
        if isin in catalog:
            asset = catalog[isin]
            return IsinLookupResult(
                isin=isin,
                found=True,
                source="catalog",
                symbol=asset.symbol,
                name=asset.name,
                asset_type=asset.asset_type,
                regions=asset.regions,
                sectors=asset.sectors,
                themes=asset.themes,
                price_currency=asset.price_currency,
                confidence="high",
            )

        # 2. Fall back to OpenFIGI for ISINs outside our catalog.
        try:
            result = self._openfigi_lookup(isin)
            if result is not None:
                return result
        except Exception:
            pass

        return IsinLookupResult(isin=isin, found=False, source="not_found", confidence="low")

    def _openfigi_lookup(self, isin: str) -> IsinLookupResult | None:
        with httpx.Client(timeout=8.0) as client:
            response = client.post(
                _OPENFIGI_URL,
                json=[{"idType": "ID_ISIN", "idValue": isin}],
                headers={"Content-Type": "application/json"},
            )
        if response.status_code != 200:
            return None

        payload = response.json()
        if not payload or "data" not in payload[0] or not payload[0]["data"]:
            return None

        entry = payload[0]["data"][0]
        ticker: str | None = entry.get("ticker")
        name: str | None = entry.get("name")
        exch_code: str = entry.get("exchCode", "")
        security_type: str = entry.get("securityType", "")
        currency: str | None = entry.get("currency")

        asset_type = _TYPE_MAP.get(security_type, "stock")
        regions = _EXCH_TO_REGIONS.get(exch_code, [])

        # Build a composite symbol hint (e.g. "AAPL.US") when both parts are available.
        symbol_hint: str | None = None
        if ticker and exch_code:
            symbol_hint = f"{ticker}.{exch_code}"
        elif ticker:
            symbol_hint = ticker

        return IsinLookupResult(
            isin=isin,
            found=True,
            source="openfigi",
            symbol=symbol_hint,
            name=name,
            asset_type=asset_type,
            regions=regions,
            sectors=[],   # OpenFIGI does not provide sector data
            themes=[],
            price_currency=currency,
            confidence="medium",
            notes="Sector not available from ISIN lookup — select manually if needed for allocation tracking.",
        )
