"""Loads the active asset universe from bundled CSV files in ``data/universes/``.

CSV columns (only ``symbol``, ``name``, ``asset_type`` are required):

    symbol, name, asset_type, regions, sectors, risk_level, themes,
    isin, ter_pct, price_currency, supported_platforms, notes

Multi-value fields (``regions``, ``sectors``, ``themes``, ``supported_platforms``)
are pipe-delimited within the cell, e.g. ``United States|Europe``.

Loader behavior:
  * One-shot lazy cache keyed by (path, mtimes) so tests can swap in fixtures.
  * Sensible defaults for missing fields (platform coverage inferred from
    asset_type + regions, risk_level defaults to "growth", etc.).
  * Dedupes by symbol (case-insensitive). First occurrence wins.
"""
from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path
from threading import Lock

from investapp.config import PROJECT_ROOT
from investapp.models import AssetCandidate, RiskTolerance

_BOND_COVERAGE = [
    "degiro", "interactive_brokers", "fineco", "trading_212",
    "scalable_capital", "directa", "euromobiliare", "moneyfarm",
]
_ETF_COVERAGE = [
    "degiro", "interactive_brokers", "fineco", "trading_212",
    "scalable_capital", "directa", "euromobiliare", "moneyfarm",
]
_US_STOCK_COVERAGE = [
    "interactive_brokers", "fineco", "trading_212", "etoro", "directa",
]
_WIDE_BROKER_COVERAGE = [
    "degiro", "interactive_brokers", "fineco", "trading_212",
    "scalable_capital", "directa", "euromobiliare",
]


_DEFAULT_RISK = RiskTolerance.growth
_RISK_BY_VALUE: dict[str, RiskTolerance] = {r.value: r for r in RiskTolerance}


def _split_multi(raw: str) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split("|") if part.strip()]


def _slugify(symbol: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", symbol.lower()).strip("-")


def _default_platforms(asset_type: str, regions: list[str]) -> list[str]:
    a = asset_type.lower()
    if a == "etf":
        return list(_ETF_COVERAGE)
    if a == "bond":
        return list(_BOND_COVERAGE)
    if a == "stock":
        if "United States" in regions:
            return list(_US_STOCK_COVERAGE)
        return list(_WIDE_BROKER_COVERAGE)
    return list(_WIDE_BROKER_COVERAGE)


def _parse_ter(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _row_to_candidate(row: dict[str, str]) -> AssetCandidate | None:
    symbol = (row.get("symbol") or "").strip()
    name = (row.get("name") or "").strip()
    raw_asset_type = (row.get("asset_type") or "").strip().lower()
    if not symbol or not name or not raw_asset_type:
        return None

    # Pipe-delimited asset_type: "bond|etf" → primary="bond", categories=["bond","etf"]
    asset_categories = [t.strip() for t in raw_asset_type.split("|") if t.strip()]
    asset_type = asset_categories[0]

    regions = _split_multi(row.get("regions") or "")
    sectors = _split_multi(row.get("sectors") or "") or ["diversified"]
    themes = _split_multi(row.get("themes") or "")
    platforms = _split_multi(row.get("supported_platforms") or "")
    if not platforms:
        platforms = _default_platforms(asset_type, regions)

    risk_raw = (row.get("risk_level") or "").strip().lower()
    risk = _RISK_BY_VALUE.get(risk_raw, _DEFAULT_RISK)

    return AssetCandidate(
        asset_id=_slugify(symbol),
        symbol=symbol,
        name=name,
        asset_type=asset_type,
        asset_categories=asset_categories,
        regions=regions or ["Global"],
        sectors=sectors,
        risk_level=risk,
        themes=themes,
        notes=(row.get("notes") or "").strip(),
        isin=(row.get("isin") or "").strip() or None,
        ter_pct=_parse_ter(row.get("ter_pct") or ""),
        price_currency=(row.get("price_currency") or "").strip() or None,
        data_source="yahoo",
        supported_platforms=platforms,
    )


class UniverseLoader:
    """Loads ``AssetCandidate`` entries from CSV files under ``data/universes/``."""

    DEFAULT_DIRECTORY = PROJECT_ROOT / "data" / "universes"

    _cache: list[AssetCandidate] | None = None
    _cache_signature: tuple[tuple[str, float], ...] | None = None
    _cache_lock: Lock = Lock()

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory is not None else self.DEFAULT_DIRECTORY

    def load(self) -> list[AssetCandidate]:
        signature = self._signature()
        with UniverseLoader._cache_lock:
            if UniverseLoader._cache is not None and UniverseLoader._cache_signature == signature:
                return list(UniverseLoader._cache)

            universe = self._load_uncached()
            UniverseLoader._cache = universe
            UniverseLoader._cache_signature = signature
            return list(universe)

    def _signature(self) -> tuple[tuple[str, float], ...]:
        if not self.directory.exists():
            return ()
        files = sorted(self.directory.glob("*.csv"))
        return tuple((f.name, f.stat().st_mtime) for f in files)

    def content_stamp(self) -> str:
        """Changes when the content of a list does, but not when a file is only copied or touched."""
        digest = hashlib.sha256()
        for path in sorted(self.directory.glob("*.csv")):
            digest.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
        return digest.hexdigest()[:16]

    def _load_uncached(self) -> list[AssetCandidate]:
        if not self.directory.exists():
            return []

        seen: set[str] = set()
        out: list[AssetCandidate] = []
        for path in sorted(self.directory.glob("*.csv")):
            if path.name.startswith("_"):
                continue  # skip helper files
            with path.open(encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    cand = _row_to_candidate(row)
                    if cand is None:
                        continue
                    key = cand.symbol.upper()
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(cand)
        return out


def load_universe() -> list[AssetCandidate]:
    """Convenience: load and return the current universe."""
    return UniverseLoader().load()
