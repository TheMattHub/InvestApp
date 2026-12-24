"""Seed/refresh the asset_catalog table.

Phase 1 — curated CSV seed:  all data/universes/*.csv rows (source='curated').
Phase 3 — adds Wikipedia index constituents and SEC EDGAR company list.

Curated rows always win over Wikipedia/EDGAR: existing curated entries are
never overwritten by a lower-quality source.

Run from the project root with the venv activated:
    .venv/Scripts/python.exe scripts/build_catalog.py [--no-web]

Options:
  --no-web   Only seed from local CSVs; skip Wikipedia and SEC EDGAR fetches.

Safe to re-run (idempotent): existing curated rows are updated, not duplicated.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
DATA_DIR = PROJECT_ROOT / "data" / "universes"

# Map CSV filename → index_code inserted into asset_index_memberships.
# A single file can map to multiple index codes (pipe-separated).
_CSV_TO_INDEX: dict[str, list[str]] = {
    "sp500.csv":             ["SP500"],
    "ftse_mib.csv":          ["FTSE_MIB"],
    "europe_blue_chips.csv": ["EU_BLUE_CHIP"],
    "etfs_us.csv":           ["ETF_US"],
    "etfs_ucits.csv":        ["ETF_UCITS"],
    "funds.csv":             ["FUND"],
    "bonds.csv":             ["BOND"],
    "ftse100.csv":           ["FTSE_100"],
    "dax.csv":               ["DAX"],
    "cac40.csv":             ["CAC_40"],
    "aex.csv":               ["AEX"],
    "ibex35.csv":            ["IBEX_35"],
    "smi.csv":               ["SMI"],
    "eurostoxx50.csv":       ["STOXX_50"],
    "hang_seng.csv":         ["HANG_SENG"],
    "omx30.csv":             ["OMX_30"],
    "bel20.csv":             ["BEL_20"],
}

# Per-symbol extra index memberships for ETFs that track well-known baskets.
# These supplement whatever the CSV-level mapping already assigns.
_SYMBOL_EXTRA_INDICES: dict[str, list[str]] = {
    # STOXX 50 trackers
    "EXW1.DE":  ["STOXX_50"],
    "SXRT.DE":  ["STOXX_50"],
    "XESC.DE":  ["STOXX_50"],
    # STOXX 600 trackers
    "EXSA.DE":  ["STOXX_600"],
    "LYP6.DE":  ["STOXX_600"],
    "MEUD.PA":  ["STOXX_600"],
    # Members of a second index, listed once
    "AIR.PA":   ["DAX"],
    "MT.AS":    ["CAC_40"],
}


def _load_csv(path: Path):
    """Yield (AssetCandidate, source, index_codes) tuples from a single CSV."""
    # Import internal parser from universe_loader — same logic, same output.
    from investapp.services.universe_loader import _row_to_candidate

    base_codes = _CSV_TO_INDEX.get(path.name, [])
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        seen: set[str] = set()
        for row in reader:
            cand = _row_to_candidate(row)
            if cand is None:
                continue
            key = cand.symbol.upper()
            if key in seen:
                continue
            seen.add(key)
            extra = _SYMBOL_EXTRA_INDICES.get(cand.symbol, [])
            index_codes = list(dict.fromkeys(base_codes + extra))  # preserve order, no dupes
            yield cand, "curated", index_codes


def _load_wikipedia(verbose: bool = True) -> list[tuple]:
    """Fetch Wikipedia index constituents and return (candidate, 'wikipedia', [index_code]) tuples."""
    try:
        from scrape_wikipedia_indices import fetch_all_indices
        rows = fetch_all_indices()
        if verbose:
            print(f"  wikipedia: {len(rows)} entries across all indices")
        return [(cand, "wikipedia", [index_code]) for cand, index_code in rows]
    except Exception as exc:
        print(f"  [WARN] Wikipedia fetch failed: {exc}", file=sys.stderr)
        return []


def _load_sec_edgar(verbose: bool = True) -> list[tuple]:
    """Fetch SEC EDGAR company list and return (candidate, 'sec_edgar', []) tuples."""
    try:
        from scrape_sec_edgar import fetch_all
        candidates = fetch_all()
        if verbose:
            print(f"  sec_edgar: {len(candidates)} entries")
        return [(cand, "sec_edgar", []) for cand in candidates]
    except Exception as exc:
        print(f"  [WARN] SEC EDGAR fetch failed: {exc}", file=sys.stderr)
        return []


def build(repo, include_web: bool = True) -> int:
    """Seed the catalog from CSVs (+ Wikipedia/EDGAR when include_web=True).

    Returns the total number of rows upserted."""
    entries: list[tuple] = []

    # --- Curated CSVs (highest priority, always first) ---
    if not DATA_DIR.exists():
        print(f"[build_catalog] ERROR: universe directory not found: {DATA_DIR}", file=sys.stderr)
    else:
        csv_files = sorted(f for f in DATA_DIR.glob("*.csv") if not f.name.startswith("_"))
        for csv_path in csv_files:
            before = len(entries)
            for item in _load_csv(csv_path):
                entries.append(item)
            added = len(entries) - before
            print(f"  {csv_path.name}: {added} rows")

    # --- Wikipedia index scrapers ---
    if include_web:
        entries.extend(_load_wikipedia())

    # --- SEC EDGAR company list ---
    if include_web:
        entries.extend(_load_sec_edgar())

    if not entries:
        print("[build_catalog] No entries found — nothing to seed.", file=sys.stderr)
        return 0

    total = repo.bulk_upsert_catalog(entries)
    return total


if __name__ == "__main__":
    # Bootstrap the app environment before touching the DB.
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

    include_web = "--no-web" not in sys.argv

    from investapp.storage import AppRepository, init_db

    init_db()
    repo = AppRepository()

    mode = "CSVs + Wikipedia + SEC EDGAR" if include_web else "curated CSVs only"
    print(f"[build_catalog] Seeding asset_catalog ({mode})...")
    total = build(repo, include_web=include_web)

    verified, active = repo.catalog_size()
    print(f"[build_catalog] Done. Upserted {total} rows. "
          f"Catalog: {verified} verified, {active} active.")
