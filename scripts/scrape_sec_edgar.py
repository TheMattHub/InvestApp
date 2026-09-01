"""SEC EDGAR company tickers scraper.

Downloads ``company_tickers.json`` from SEC EDGAR (free, no API key) and
converts it to a list of AssetCandidates for US-listed companies.

The SEC requires a meaningful User-Agent header — using a generic one is
against their terms. The header below follows their sample format.

Run standalone:
    .venv/Scripts/python.exe scripts/scrape_sec_edgar.py
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from investapp.models import AssetCandidate, RiskTolerance


_URL = "https://www.sec.gov/files/company_tickers.json"
_USER_AGENT = (
    "InvestApp/1.0 (+https://github.com/TheMattHub/InvestApp)"
)
_TIMEOUT = 60


def _parse_edgar_json(data: dict) -> list[AssetCandidate]:
    """Convert raw EDGAR JSON (dict of CIK-keyed entries) to AssetCandidates.

    Each entry has keys: ``cik_str``, ``ticker``, ``title``.
    Multi-class tickers (e.g. 'BRK-A', 'BRK-B') and tickers with non-ASCII
    or very short names are kept; CIK is stored in notes for traceability."""
    results: list[AssetCandidate] = []
    seen: set[str] = set()
    for entry in data.values():
        ticker = str(entry.get("ticker") or "").strip().upper()
        name = str(entry.get("title") or "").strip()
        cik = str(entry.get("cik_str") or "")
        if not ticker or not name or len(ticker) > 10:
            continue
        # Yahoo Finance uses '-' for BRK/A style tickers.
        yahoo_ticker = ticker.replace("/", "-")
        if yahoo_ticker in seen:
            continue
        seen.add(yahoo_ticker)
        results.append(
            AssetCandidate(
                asset_id=yahoo_ticker.lower(),
                symbol=yahoo_ticker,
                name=name[:200],
                asset_type="stock",
                regions=["United States"],
                sectors=["diversified"],
                risk_level=RiskTolerance.growth,
                notes=f"CIK:{cik}",
                data_source="sec_edgar",
            )
        )
    return results


def fetch_all() -> list[AssetCandidate]:
    """Download and parse the SEC EDGAR company tickers file."""
    import httpx
    resp = httpx.get(
        _URL,
        headers={"User-Agent": _USER_AGENT},
        timeout=_TIMEOUT,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return _parse_edgar_json(resp.json())


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    candidates = fetch_all()
    print(f"SEC EDGAR: {len(candidates)} companies parsed.")
