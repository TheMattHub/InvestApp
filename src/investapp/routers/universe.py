"""Universe search API — catalog-backed, index-filterable."""
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from investapp.services.platforms import not_sold_in
from investapp.storage import AppRepository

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
    verified_only: bool = Query(True, description="Hide unverified catalog rows"),
) -> JSONResponse:
    repo = AppRepository()
    results = repo.search_catalog(
        q.strip(),
        index_code=index or None,
        asset_type=asset_type or None,
        region=region or None,
        sector=sector or None,
        limit=limit,
        verified_only=verified_only,
    )
    saved = repo.get_profile()
    for r in results:
        r["not_sold"] = saved is not None and not_sold_in(
            saved[0].country, r["symbol"], r["isin"], r["asset_categories"] or [r["asset_type"]])
    return JSONResponse({"total": len(results), "results": results})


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

    return JSONResponse({
        "total": total,
        "groups": [
            {"label": "Type",   "chips": type_chips},
            {"label": "Region", "chips": region_chips},
            {"label": "Index",  "chips": index_chips},
        ],
    })


@router.post("/viewed/{symbol}")
def mark_viewed(symbol: str) -> JSONResponse:
    """Record that the user viewed a catalog symbol (promotes it in next recompute)."""
    AppRepository().mark_catalog_viewed(symbol)
    return JSONResponse({"ok": True})
