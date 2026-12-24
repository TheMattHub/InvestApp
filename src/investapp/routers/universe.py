"""Universe search API: the catalog, then the wide list, then Yahoo's own search."""
import logging

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from investapp.catalog import canonical_symbol
from investapp.services import bonds, listings
from investapp.services.platforms import not_sold_to
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/universe", tags=["universe"])

# Human-readable labels for known index codes.
_INDEX_LABELS: dict[str, str] = {
    "SP500":        "S&P 500",
    "FTSE_MIB":     "FTSE MIB",
    "FTSE_100":     "FTSE 100",
    "DAX":          "DAX",
    "CAC_40":       "CAC 40",
    "AEX":          "AEX",
    "IBEX_35":      "IBEX 35",
    "SMI":          "SMI",
    "STOXX_50":     "Euro Stoxx 50",
    "STOXX_600":    "Euro Stoxx 600",
    "NIKKEI_225":   "Nikkei 225",
    "HANG_SENG":    "Hang Seng",
    "OMX_30":       "OMX 30",
    "BEL_20":       "BEL 20",
    "ETF_US":       "ETFs (US)",
    "ETF_UCITS":    "ETFs (UCITS)",
    "FUND":         "Funds",
    "BOND":         "Bonds",
    "EU_BLUE_CHIP": "EU Blue Chips",
}

# Asset-type display labels.
_TYPE_LABELS: dict[str, str] = {
    "stock": "Stocks",
    "etf":   "ETFs",
    "fund":  "Funds",
    "bond":  "Bonds",
}

# Regions offered as chips, in display order.
_REGION_CHIPS: list[tuple[str, str]] = [
    ("United States", "United States"),
    ("Europe",        "Europe"),
    ("Asia",          "Asia"),          # matches "Asia Pacific" too via LIKE
    ("Global",        "Global"),
    ("Emerging Markets", "Emerging Mkts"),
]


@router.get("/search")
def search_universe(
    q: str = Query("", description="Substring match on symbol, name, or ISIN"),
    limit: int = Query(50, ge=1, le=500),
    index: str | None = Query(None, description="Filter by index code, e.g. FTSE_MIB"),
    asset_type: str | None = Query(None, description="Filter by asset type, e.g. stock, etf"),
    region: str | None = Query(None, description="Filter by region substring, e.g. Europe"),
    sector: str | None = Query(None, description="Filter by sector substring, e.g. technology"),
    verified_only: bool = Query(True, description="Only checked catalog rows, without the wide list"),
    exchange: str | None = Query(None, description="Ticker suffix, e.g. MI for Milan, US for the United States"),
    online: bool = Query(False, description="Also ask Yahoo's search"),
) -> JSONResponse:
    repo = AppRepository()
    saved = repo.get_profile()
    home = listings.home_exchange(saved[0].country) if saved else None
    q = listings.typed_isin(q) or q.strip()
    exchange = exchange.upper() if exchange else None
    meant = listings.meanings(q)
    results: list[dict] = []
    for words in meant:
        have = {r["symbol"] for r in results}
        results += [r for r in repo.search_catalog(
            words,
            index_code=index or None,
            asset_type=asset_type or None,
            region=region or None,
            sector=sector or None,
            limit=limit,
            verified_only=verified_only,
            exchange=exchange,
        ) if r["symbol"] not in have][:limit - len(results)]
    online_failed = False
    # The wide list knows no indices.
    if not verified_only and not index:
        known = {r["symbol"].upper().removesuffix(".US") for r in results}
        found = listings.without_mistakes([f for words in meant for f in listings.search(
            words, asset_type=asset_type, region=region, sector=sector, exchange=exchange, home=home, limit=limit)])
        if online and q:
            try:
                found += [f for f in listings.search_online(q)
                          if (not asset_type or asset_type in f["type"].split("|"))
                          and (not exchange or f["suffix"] == ("" if exchange == "US" else exchange))]
            except Exception:
                logger.warning("Yahoo's search did not answer", exc_info=True)
                online_failed = True
        for f in found:
            if len(results) < limit and f["symbol"].upper() not in known:
                known.add(f["symbol"].upper())
                results.append(_listing_result(f))
    if q:
        results.sort(key=lambda r: _rank(r, q, home))
    for r in results:
        r["in_percent"] = bonds.in_percent(r["symbol"], r["asset_type"] or "other")
        if r["in_percent"]:
            bond = listings.get(r["symbol"]) or {}
            r["coupon"], r["maturity"] = bond.get("coupon"), bond.get("maturity")
        r["exchange"] = listings.exchange_name(r["symbol"])
        r["not_sold"] = saved is not None and not_sold_to(
            saved[0], r["symbol"], r["isin"], r["asset_categories"] or [r["asset_type"]])
    return JSONResponse({"total": len(results), "results": results, "online_failed": online_failed})


def _listing_result(listing: dict) -> dict:
    """A listing in the shape of a catalog row."""
    asset = listings.candidate(listing)
    return {
        "symbol": asset.symbol, "name": asset.name, "asset_id": asset.asset_id, "asset_type": asset.asset_type,
        "asset_categories": asset.asset_categories, "regions": asset.regions if listing["region"] else [],
        "sectors": asset.sectors if listing["sector"] else [], "risk_level": asset.risk_level.value,
        "isin": asset.isin, "ter_pct": None, "price_currency": asset.price_currency, "active": False, "tier": None,
        "index_memberships": [], "verified_at": None, "latest_price": None, "data_quality": listings.SOURCE,
    }


def _rank(r: dict, q: str, home: str | None) -> tuple:
    """The ticker or ISIN typed comes first. One fund is the same on every exchange, so the person's
    own exchange leads; a company's main listing has far more data than its copies abroad."""
    exact = q.upper() in (r["symbol"].upper(), r["symbol"].upper().split(".")[0], (r["isin"] or "").upper())
    fund = r["asset_type"] != "stock"
    at_home = home is not None and listings.suffix(r["symbol"]) == home
    if fund:
        return not exact, not at_home, not r["active"]
    main = bool(r["isin"]) and listings.suffix(r["symbol"]) == listings.home_exchange(r["isin"][:2])
    return not exact, not r["active"], not main, not at_home


@router.get("/indices")
def list_indices() -> JSONResponse:
    """Return total + grouped chip definitions: Type, Region, and Index groups."""
    repo = AppRepository()
    total = repo.catalog_searchable_count()

    # --- Type group ---
    type_chips = [
        {
            "kind":  "asset_type",
            "value": row["asset_type"],
            "label": _TYPE_LABELS.get(row["asset_type"], row["asset_type"].capitalize()),
            "count": row["count"],
        }
        for row in repo.catalog_type_counts()
    ]

    # --- Region group ---
    region_names = [r for r, _ in _REGION_CHIPS]
    region_label_map = dict(_REGION_CHIPS)
    region_counts = {r["region"]: r["count"] for r in repo.catalog_region_counts(region_names)}
    region_chips = [
        {
            "kind":  "region",
            "value": region,
            "label": region_label_map[region],
            "count": region_counts.get(region, 0),
        }
        for region in region_names
        if region_counts.get(region, 0) > 0
    ]

    # --- Index group ---
    index_chips = [
        {
            "kind":  "index",
            "value": c["code"],
            "label": _INDEX_LABELS.get(c["code"], c["code"].replace("_", " ")),
            "count": c["count"],
        }
        for c in repo.list_index_codes_with_counts()
    ]

    # --- Exchange group: the person's own first ---
    saved = repo.get_profile()
    home = listings.home_exchange(saved[0].country) if saved else None
    order = list(dict.fromkeys([*(["US" if home == "" else home] if home is not None else []),
                                *listings.EXCHANGE_CHIPS]))
    wide = listings.count_by_exchange()
    exchange_chips = [
        {"kind": "exchange", "value": code, "label": listings.EXCHANGES["" if code == "US" else code],
         "count": wide["" if code == "US" else code]}
        for code in order if wide.get("" if code == "US" else code)
    ]

    return JSONResponse({
        "total": max(total, sum(wide.values())),
        "groups": [
            {"label": "Type",   "chips": type_chips},
            {"label": "Region", "chips": region_chips},
            {"label": "Index",  "chips": index_chips},
            {"label": "Exchange", "chips": exchange_chips},
        ],
    })


@router.post("/viewed/{symbol}")
def mark_viewed(symbol: str) -> JSONResponse:
    """Record that the user viewed a catalog symbol (promotes it in next recompute)."""
    repo = AppRepository()
    listings.adopt(repo, symbol)
    repo.mark_catalog_viewed(canonical_symbol(symbol))
    return JSONResponse({"ok": True})
