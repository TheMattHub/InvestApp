"""Tests for Wikipedia and SEC EDGAR scrapers — no network required."""
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

FIXTURES = Path(__file__).parent / "fixtures"

from scrape_wikipedia_indices import (
    _parse_ftse_mib,
    _parse_ftse_100,
    _parse_dax,
    _parse_euro_stoxx_50,
    _parse_nikkei_225,
    _parse_hang_seng,
    _parse_wikitable,
    _clean,
)
from scrape_sec_edgar import _parse_edgar_json


def test_wikitable_parser_and_clean() -> None:
    """_parse_wikitable extracts rows; _clean strips footnotes; missing table → empty."""
    html = (FIXTURES / "wikipedia_ftse_mib.html").read_text(encoding="utf-8")
    assert len(_parse_wikitable(html)) == 4  # header + 3 data rows

    assert _clean("ENI[1]") == "ENI"
    assert _clean("  HSBC [12]  ") == "HSBC"

    no_table_html = "<html><body><table><tr><td>plain</td></tr></table></body></html>"
    assert _parse_wikitable(no_table_html) == []


def test_ftse_mib_parser() -> None:
    html = (FIXTURES / "wikipedia_ftse_mib.html").read_text(encoding="utf-8")
    results = _parse_ftse_mib(html)

    assert len(results) == 3
    symbols = [c.symbol for c, _ in results]
    assert all(s.endswith(".MI") for s in symbols)
    assert "ENI.MI" in symbols
    assert all(code == "FTSE_MIB" for _, code in results)

    eni = next(c for c, _ in results if c.symbol == "ENI.MI")
    assert eni.isin == "IT0003132476"
    for c, _ in results:
        assert "Italy" in c.regions


def test_ftse_100_parser() -> None:
    html = (FIXTURES / "wikipedia_ftse_100.html").read_text(encoding="utf-8")
    results = _parse_ftse_100(html)

    assert len(results) == 2
    symbols = [c.symbol for c, _ in results]
    assert all(s.endswith(".L") for s in symbols)
    assert "HSBA.L" in symbols
    assert all(code == "FTSE_100" for _, code in results)


def test_dax_parser() -> None:
    html = (FIXTURES / "wikipedia_dax.html").read_text(encoding="utf-8")
    results = _parse_dax(html)

    assert len(results) == 2
    symbols = [c.symbol for c, _ in results]
    assert all(s.endswith(".DE") for s in symbols)
    assert "ADS.DE" in symbols


def test_euro_stoxx_50_parser() -> None:
    """Only rows already carrying an exchange suffix are kept."""
    html = (FIXTURES / "wikipedia_euro_stoxx_50.html").read_text(encoding="utf-8")
    results = _parse_euro_stoxx_50(html)

    assert len(results) == 2  # "NOSUFFIX" skipped
    symbols = {c.symbol for c, _ in results}
    assert "MC.PA" in symbols
    assert "SAP.DE" in symbols


def test_nikkei_225_parser() -> None:
    html = (FIXTURES / "wikipedia_nikkei_225.html").read_text(encoding="utf-8")
    results = _parse_nikkei_225(html)

    assert len(results) == 2  # non-numeric rows skipped
    symbols = [c.symbol for c, _ in results]
    assert all(s.endswith(".T") for s in symbols)
    assert "7203.T" in symbols


def test_hang_seng_parser() -> None:
    """Codes are zero-padded; invalid rows skipped."""
    html = (FIXTURES / "wikipedia_hang_seng.html").read_text(encoding="utf-8")
    results = _parse_hang_seng(html)

    assert len(results) == 2  # "invalid" row skipped
    symbols = [c.symbol for c, _ in results]
    assert all(s.endswith(".HK") for s in symbols)
    assert "0005.HK" in {c.symbol for c, _ in results}  # zero-padded


def test_sec_edgar_parser() -> None:
    """Valid tickers parsed with region=US, asset_type=stock; bad rows filtered."""
    data = json.loads((FIXTURES / "sec_edgar_tickers.json").read_text(encoding="utf-8"))
    results = _parse_edgar_json(data)
    symbols = {c.symbol for c in results}

    # Valid tickers present.
    assert {"AAPL", "MSFT", "TSLA", "GOOGL"} <= symbols
    # Empty + over-long tickers filtered.
    assert "" not in symbols
    assert not any(len(s) > 10 for s in symbols)

    # All rows have US region, stock asset_type, and CIK in notes.
    for c in results:
        assert "United States" in c.regions
        assert c.asset_type == "stock"

    aapl = next(c for c in results if c.symbol == "AAPL")
    assert "320193" in aapl.notes
