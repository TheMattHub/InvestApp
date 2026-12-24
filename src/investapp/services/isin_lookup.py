"""An ISIN -> the product and every exchange it trades on."""
import logging

import httpx

from investapp.catalog import load_catalog
from investapp.models import AssetCandidate, IsinListing, IsinLookupResult
from investapp.services import listings

logger = logging.getLogger(__name__)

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

# Bloomberg exchange codes -> the suffix Yahoo, and so InvestApp, uses. A ticker on an exchange that is
# not here would never get a price.
_EXCH_TO_SUFFIX = {
    "US": "", "UN": "", "UW": "", "UQ": "", "UR": "", "UA": "", "UP": "", "IM": ".MI", "GY": ".DE", "GF": ".F",
    "FP": ".PA", "NA": ".AS", "BB": ".BR", "PL": ".LS", "ID": ".IR", "LN": ".L", "SE": ".SW", "SW": ".SW",
    "SM": ".MC", "AV": ".VI", "SS": ".ST", "DC": ".CO", "FH": ".HE", "NO": ".OL", "PW": ".WA", "CT": ".TO",
    "AT": ".AX", "JT": ".T", "HK": ".HK", "SP": ".SI",
}

_OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"


class IsinLookupService:
    def lookup(self, isin: str, home: str | None = None) -> IsinLookupResult:
        """`home` is the ticker suffix of the exchange the person usually buys on."""
        isin = listings.typed_isin(isin) or isin.strip().upper()
        if not isin:
            return IsinLookupResult(isin=isin, found=False, source="not_found")

        known = [a for a in load_catalog() if (a.isin or "").upper() == isin]
        have = {a.symbol.upper().removesuffix(".US") for a in known}
        wide = [listings.candidate(r) for r in listings.by_isin(isin, home)]
        found = known + [a for a in wide if a.symbol.upper() not in have]
        source, confidence = "catalog" if known else "listing", "high"
        if not found:
            source, confidence = "yahoo", "medium"
            try:
                found = [listings.candidate(r) for r in listings.search_online(isin)]
            except Exception:
                logger.warning("Yahoo's search did not answer", exc_info=True)
        if found:
            return self._result(isin, found, source, confidence, home)

        try:
            result = self._openfigi_lookup(isin, home)
            if result is not None:
                return result
        except Exception:
            logger.warning("OpenFIGI did not answer", exc_info=True)
        return IsinLookupResult(isin=isin, found=False, source="not_found", confidence="low")

    @staticmethod
    def _result(isin: str, found: list[AssetCandidate], source: str, confidence: str,
                home: str | None) -> IsinLookupResult:
        # The app's own entry describes the product best (sectors, themes). The exchange is the person's.
        about = found[0]
        if about.asset_type == "stock" and listings.suffix(about.symbol) == "" and source == "catalog":
            home = ""  # an American company followed here: its copies abroad are rarely the ones bought
        found = sorted(found, key=lambda a: listings.suffix(a.symbol) != home)
        return IsinLookupResult(
            isin=isin, found=True, source=source, symbol=found[0].symbol, name=about.name,
            asset_type=about.asset_type, regions=about.regions, sectors=about.sectors, themes=about.themes,
            price_currency=found[0].price_currency, confidence=confidence,
            listings=[IsinListing(symbol=a.symbol, exchange=listings.exchange_name(a.symbol),
                                  price_currency=a.price_currency) for a in found])

    def _openfigi_lookup(self, isin: str, home: str | None = None) -> IsinLookupResult | None:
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

        entries = payload[0]["data"]
        suffixes = {e.get("exchCode"): _EXCH_TO_SUFFIX[e["exchCode"]] for e in entries
                    if e.get("exchCode") in _EXCH_TO_SUFFIX and e.get("ticker")}
        usable = [e for e in entries if e.get("exchCode") in suffixes]
        usable.sort(key=lambda e: suffixes[e["exchCode"]].lstrip(".") != home)
        entry = (usable or entries)[0]
        ticker: str | None = entry.get("ticker")
        name: str | None = entry.get("name")
        exch_code: str = entry.get("exchCode", "")
        security_type: str = entry.get("securityType", "")
        currency: str | None = entry.get("currency")

        asset_type = _TYPE_MAP.get(security_type, "stock")
        regions = _EXCH_TO_REGIONS.get(exch_code, [])

        def yahoo(e: dict) -> str:
            base = e["ticker"].rstrip("/").replace("/", "-").replace(" ", "-")
            if suffixes[e["exchCode"]] == ".HK":
                base = base.zfill(4)
            return base + suffixes[e["exchCode"]]

        symbols = list(dict.fromkeys(yahoo(e) for e in usable))

        return IsinLookupResult(
            isin=isin,
            found=True,
            source="openfigi",
            symbol=symbols[0] if symbols else ticker,
            listings=[IsinListing(symbol=x, exchange=listings.exchange_name(x)) for x in symbols],
            name=name,
            asset_type=asset_type,
            regions=regions,
            sectors=[],   # OpenFIGI does not provide sector data
            themes=[],
            price_currency=currency,
            confidence="medium",
            notes="Only the name and ticker are known. Check them, and add the sector if you want it counted.",
        )
