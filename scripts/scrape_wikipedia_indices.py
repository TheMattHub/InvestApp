"""Wikipedia index scrapers — one function per index.

Each ``fetch_<index>()`` function returns ``list[tuple[AssetCandidate, str]]``
where the second element is the index_code for asset_index_memberships.

All network I/O is isolated in ``_fetch()``. The ``_parse_*`` functions only
take HTML text so they can be tested with fixture files (no network needed).

Parsing strategy: each page may contain multiple wikitables (historical levels,
overviews, change logs, etc.). The constituents table is identified by header
signature — must contain a ticker-ish column ("Ticker"/"Symbol"/"EPIC"/"Code")
AND a name-ish column ("Company"/"Name"). Column positions are looked up by
header name rather than hard-coded indices, so parsers survive Wikipedia
column reordering.

Exchange suffix convention (Yahoo Finance):
  Italy  .MI   UK    .L    Germany  .DE   France  .PA
  NL     .AS   Spain .MC   Swiss    .SW   Sweden  .ST
  Japan  .T    HK    .HK   Belgium  .BR
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from html import unescape
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from investapp.models import AssetCandidate, RiskTolerance


_USER_AGENT = (
    "Mozilla/5.0 (compatible; InvestApp/1.0; "
    "+https://github.com/matteo-brunetti/investapp)"
)
_TIMEOUT = 30


# ---------------------------------------------------------------------------
# HTML table parser
# ---------------------------------------------------------------------------

class _WikiTableParser(HTMLParser):
    """Extract every wikitable's rows from a Wikipedia page."""

    def __init__(self) -> None:
        super().__init__()
        self._depth: int = 0
        self._in_target: bool = False
        self._in_row: bool = False
        self._in_cell: bool = False
        self._row_buf: list[str] = []
        self._cell_buf: str = ""
        self._cell_span: int = 1
        self._current_table: list[list[str]] = []
        self.tables: list[list[list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        adict = dict(attrs)
        if tag == "table":
            if not self._in_target and "wikitable" in adict.get("class", ""):
                self._in_target = True
                self._depth = 1
                self._current_table = []
            elif self._in_target:
                self._depth += 1
        elif self._in_target and self._depth == 1:
            if tag == "tr":
                self._in_row = True
                self._row_buf = []
            elif tag in ("td", "th") and self._in_row:
                self._in_cell = True
                self._cell_buf = ""
                self._cell_span = int(adict.get("colspan", 1))

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._in_target:
            self._depth -= 1
            if self._depth == 0:
                self._in_target = False
                if self._current_table:
                    self.tables.append(self._current_table)
                self._current_table = []
        elif self._in_target:
            if tag in ("td", "th") and self._in_cell:
                self._in_cell = False
                text = _clean(unescape(self._cell_buf))
                self._row_buf.append(text)
                for _ in range(self._cell_span - 1):
                    self._row_buf.append("")
            elif tag == "tr" and self._in_row:
                self._in_row = False
                if self._row_buf:
                    self._current_table.append(self._row_buf[:])

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf += data


def _parse_all_wikitables(html_text: str) -> list[list[list[str]]]:
    parser = _WikiTableParser()
    parser.feed(html_text)
    return parser.tables


def _parse_wikitable(html_text: str) -> list[list[str]]:
    """Return rows (including header) from the first wikitable in the page.

    Kept for backward compatibility with the unit test in tests/test_scrapers.py."""
    tables = _parse_all_wikitables(html_text)
    return tables[0] if tables else []


def _clean(text: str) -> str:
    """Strip footnotes like [1] and normalise whitespace."""
    text = re.sub(r"\[\d+\]", "", text)
    return " ".join(text.split())


def _sym(ticker: str, suffix: str) -> str:
    """Return ticker with exchange suffix, avoiding duplicates."""
    ticker = ticker.upper().strip()
    if not ticker:
        return ""
    if suffix and not ticker.endswith(suffix):
        ticker = ticker + suffix
    return ticker


def _candidate(
    symbol: str,
    name: str,
    regions: list[str],
    asset_type: str = "stock",
    isin: str | None = None,
    source: str = "wikipedia",
) -> AssetCandidate:
    return AssetCandidate(
        asset_id=symbol.lower().replace(".", "-"),
        symbol=symbol,
        name=name,
        asset_type=asset_type,
        regions=regions,
        sectors=["diversified"],
        risk_level=RiskTolerance.growth,
        notes="",
        isin=isin or None,
        data_source=source,
    )


# ---------------------------------------------------------------------------
# Header-driven table selection + column lookup
# ---------------------------------------------------------------------------

_TICKER_KEYS = ("ticker", "symbol", "epic", "code")
_NAME_KEYS = ("company", "name")
_ISIN_KEYS = ("isin",)


def _select_constituents_table(html_text: str) -> list[list[str]]:
    """Pick the first wikitable whose header has both a ticker-ish AND a name-ish column."""
    for table in _parse_all_wikitables(html_text):
        if not table:
            continue
        header_joined = " | ".join(c.lower() for c in table[0])
        has_ticker = any(k in header_joined for k in _TICKER_KEYS)
        has_name = any(k in header_joined for k in _NAME_KEYS)
        if has_ticker and has_name:
            return table
    return []


def _col_idx(header: list[str], candidates: tuple[str, ...]) -> int:
    """Index of the first header cell matching any candidate substring, or -1."""
    for i, cell in enumerate(header):
        low = cell.lower()
        if any(c in low for c in candidates):
            return i
    return -1


def _parse_index(
    html_text: str,
    *,
    index_code: str,
    suffix: str,
    regions: list[str],
    ticker_transform=None,
) -> list[tuple[AssetCandidate, str]]:
    """Generic parser: locate the constituents table, map columns by header, emit candidates.

    ``ticker_transform`` (optional) takes the raw ticker cell and returns a fully
    formed Yahoo symbol — used for indices whose Ticker column has exchange
    prefixes (e.g. "SEHK: 5", "Euronext Brussels: ABI") or pre-suffixed tickers.
    When omitted, the parser strips any "Exchange: TICKER" prefix and appends
    ``suffix``."""
    table = _select_constituents_table(html_text)
    if not table:
        return []
    header = table[0]
    t_col = _col_idx(header, _TICKER_KEYS)
    n_col = _col_idx(header, _NAME_KEYS)
    i_col = _col_idx(header, _ISIN_KEYS)
    if t_col < 0 or n_col < 0:
        return []
    max_idx = max(t_col, n_col, i_col)
    results: list[tuple[AssetCandidate, str]] = []
    for row in table[1:]:
        if len(row) <= max_idx:
            continue
        ticker_raw = row[t_col].strip()
        name = row[n_col].strip()
        if not ticker_raw or not name:
            continue
        isin = row[i_col].strip() if i_col >= 0 and len(row) > i_col else None
        if ticker_transform is not None:
            symbol = ticker_transform(ticker_raw)
        else:
            cleaned = ticker_raw.upper()
            # Strip "Exchange: TICKER" prefixes (e.g. "Euronext Brussels: ABI").
            if ":" in cleaned:
                cleaned = cleaned.split(":")[-1].strip()
            symbol = _sym(cleaned, suffix)
        if not symbol:
            continue
        results.append((_candidate(symbol, name, regions, isin=isin or None), index_code))
    return results


# ---------------------------------------------------------------------------
# Per-index parse functions (testable without network)
# ---------------------------------------------------------------------------

def _parse_ftse_mib(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="FTSE_MIB", suffix=".MI", regions=["Italy", "Europe"],
    )


def _parse_ftse_100(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="FTSE_100", suffix=".L", regions=["United Kingdom", "Europe"],
    )


def _parse_dax(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="DAX", suffix=".DE", regions=["Germany", "Europe"],
    )


def _parse_cac_40(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="CAC_40", suffix=".PA", regions=["France", "Europe"],
    )


def _parse_aex(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="AEX", suffix=".AS", regions=["Netherlands", "Europe"],
    )


def _parse_ibex_35(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="IBEX_35", suffix=".MC", regions=["Spain", "Europe"],
    )


def _parse_smi(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="SMI", suffix=".SW", regions=["Switzerland", "Europe"],
    )


def _parse_euro_stoxx_50(html_text: str) -> list[tuple[AssetCandidate, str]]:
    """STOXX_50 tickers in the constituents table already carry exchange suffixes."""
    def _keep_suffixed(raw: str) -> str:
        ticker = raw.upper().strip()
        if "." not in ticker:
            # No exchange suffix → not a valid Yahoo symbol.
            return ""
        return ticker
    return _parse_index(
        html_text, index_code="STOXX_50", suffix="", regions=["Europe"],
        ticker_transform=_keep_suffixed,
    )


def _parse_nikkei_225(html_text: str) -> list[tuple[AssetCandidate, str]]:
    """Nikkei codes are 4-digit numbers; Yahoo suffix is .T."""
    def _to_jp(raw: str) -> str:
        code = raw.strip()
        if ":" in code:
            code = code.split(":")[-1].strip()
        if not code.isdigit():
            return ""
        return code + ".T"
    return _parse_index(
        html_text, index_code="NIKKEI_225", suffix="", regions=["Japan", "Asia Pacific"],
        ticker_transform=_to_jp,
    )


def _parse_hang_seng(html_text: str) -> list[tuple[AssetCandidate, str]]:
    """Hang Seng tickers come as 'SEHK: 5' or '0005'; Yahoo wants zero-padded 4 digits + .HK."""
    def _to_hk(raw: str) -> str:
        code = raw.strip()
        if ":" in code:
            code = code.split(":")[-1].strip()
        # Allow only purely numeric cells (after stripping dots, e.g. "00.05" → "0005").
        numeric_only = code.replace(".", "")
        if not numeric_only.isdigit():
            return ""
        stripped = numeric_only.lstrip("0") or "0"
        return stripped.zfill(4) + ".HK"
    return _parse_index(
        html_text, index_code="HANG_SENG", suffix="", regions=["Hong Kong", "Asia Pacific"],
        ticker_transform=_to_hk,
    )


def _parse_omx_30(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="OMX_30", suffix=".ST", regions=["Sweden", "Europe"],
    )


def _parse_bel_20(html_text: str) -> list[tuple[AssetCandidate, str]]:
    return _parse_index(
        html_text, index_code="BEL_20", suffix=".BR", regions=["Belgium", "Europe"],
    )


# ---------------------------------------------------------------------------
# Network fetch helper
# ---------------------------------------------------------------------------

def _fetch(url: str) -> str:
    import httpx
    resp = httpx.get(
        url,
        headers={"User-Agent": _USER_AGENT},
        timeout=_TIMEOUT,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return resp.text


# ---------------------------------------------------------------------------
# Public fetch functions
# ---------------------------------------------------------------------------

_INDEX_CONFIGS = {
    "FTSE_MIB":   ("https://en.wikipedia.org/wiki/FTSE_MIB",           _parse_ftse_mib),
    "FTSE_100":   ("https://en.wikipedia.org/wiki/FTSE_100_Index",      _parse_ftse_100),
    "DAX":        ("https://en.wikipedia.org/wiki/DAX",                  _parse_dax),
    "CAC_40":     ("https://en.wikipedia.org/wiki/CAC_40",               _parse_cac_40),
    "AEX":        ("https://en.wikipedia.org/wiki/AEX_index",            _parse_aex),
    "IBEX_35":    ("https://en.wikipedia.org/wiki/IBEX_35",              _parse_ibex_35),
    "SMI":        ("https://en.wikipedia.org/wiki/Swiss_Market_Index",   _parse_smi),
    "STOXX_50":   ("https://en.wikipedia.org/wiki/EURO_STOXX_50",        _parse_euro_stoxx_50),
    "NIKKEI_225": ("https://en.wikipedia.org/wiki/Nikkei_225",           _parse_nikkei_225),
    "HANG_SENG":  ("https://en.wikipedia.org/wiki/Hang_Seng_Index",      _parse_hang_seng),
    "OMX_30":     ("https://en.wikipedia.org/wiki/OMX_Stockholm_30",     _parse_omx_30),
    "BEL_20":     ("https://en.wikipedia.org/wiki/BEL_20",               _parse_bel_20),
}


def fetch_all_indices() -> list[tuple[AssetCandidate, str]]:
    """Fetch all configured Wikipedia indices and return combined results.

    Failures for individual indices are logged and skipped so a single
    bad Wikipedia page does not abort the whole scrape."""
    import logging
    logger = logging.getLogger(__name__)
    results: list[tuple[AssetCandidate, str]] = []
    for index_code, (url, parse_fn) in _INDEX_CONFIGS.items():
        try:
            html_text = _fetch(url)
            rows = parse_fn(html_text)
            logger.info("wikipedia %s: %d entries", index_code, len(rows))
            results.extend(rows)
        except Exception as exc:
            logger.warning("wikipedia %s failed: %s", index_code, exc)
    return results


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    entries = fetch_all_indices()
    print(f"Total Wikipedia entries: {len(entries)}")
    for code in _INDEX_CONFIGS:
        count = sum(1 for _, c in entries if c == code)
        print(f"  {code}: {count}")
