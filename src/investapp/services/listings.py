"""The wide list: about 100,000 shares, ETFs and funds on the world's exchanges, with ISINs.

It is a reference to search in, not something to follow: the catalog keeps the assets the app ranks and
prices. `adopt()` copies one listing into the catalog when the person opens, watches or buys it.

The list ships as `data/universes/_listings.csv.gz` (made by scripts/build_listings.py) and is unpacked
once into `listings.db` beside the app's database, so it stays out of backups. What is in neither can be
looked up at Yahoo by name, ticker or ISIN (`search_online`).

Single bonds come from a second file, `_bonds.csv.gz` (scripts/build_bonds.py). Their symbol is their
ISIN; see services/bonds.py.
"""
from __future__ import annotations

import csv
import gzip
import logging
import os
import re
import sqlite3
import unicodedata
import zlib
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from threading import Lock

import httpx

from investapp.config import PROJECT_ROOT, get_settings, resolve_path
from investapp.models import AssetCandidate

logger = logging.getLogger(__name__)

FILE = PROJECT_ROOT / "data" / "universes" / "_listings.csv.gz"
BONDS_FILE = FILE.with_name("_bonds.csv.gz")
BOND = "BOND"  # stands for the ticker suffix a bond does not have
SOURCE = "listing"
_LAYOUT = 2  # raise it when the table below changes, so that existing copies are unpacked again
_SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
_ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")
_lock = Lock()
_found_online: dict[str, dict] = {}  # ticker -> what Yahoo said, so that a find can be watched or bought

# Ticker suffix at Yahoo -> the exchange as people know it.
EXCHANGES = {
    "": "United States", "MI": "Milan", "DE": "Xetra, Germany", "F": "Frankfurt", "SG": "Stuttgart",
    "BE": "Berlin", "MU": "Munich", "DU": "Düsseldorf", "HM": "Hamburg", "HA": "Hanover", "PA": "Paris",
    "AS": "Amsterdam", "BR": "Brussels", "LS": "Lisbon", "IR": "Dublin", "L": "London", "IL": "London (IOB)",
    "SW": "Switzerland", "MC": "Madrid", "VI": "Vienna", "ST": "Stockholm", "CO": "Copenhagen",
    "HE": "Helsinki", "OL": "Oslo", "IC": "Reykjavik", "WA": "Warsaw", "PR": "Prague", "BD": "Budapest",
    "AT": "Athens", "IS": "Istanbul", "TL": "Tallinn", "RG": "Riga", "VS": "Vilnius", "TO": "Toronto",
    "V": "TSX Venture", "CN": "Canadian Securities Exchange", "NE": "Cboe Canada", "MX": "Mexico",
    "SA": "São Paulo", "BA": "Buenos Aires", "SN": "Santiago", "T": "Tokyo", "HK": "Hong Kong",
    "SS": "Shanghai", "SZ": "Shenzhen", "KS": "Korea", "KQ": "KOSDAQ", "TW": "Taiwan", "TWO": "Taipei",
    "SI": "Singapore", "AX": "Australia", "NZ": "New Zealand", "NS": "India (NSE)", "BO": "Bombay",
    "JK": "Jakarta", "KL": "Kuala Lumpur", "BK": "Bangkok", "TA": "Tel Aviv", "SR": "Saudi Arabia",
    "QA": "Qatar", "JO": "Johannesburg", "TI": "EuroTLX, Italy", "XD": "Cboe Europe", "XC": "Cboe UK", BOND: "Italian bond market",
}
# Offered as filters, in this order after the person's own.
EXCHANGE_CHIPS = ("MI", "DE", "PA", "AS", "L", "SW", "MC", "US")
# Where people of a country usually buy. Names as they are typed in the profile.
_HOME = {
    "MI": "italy italia it", "DE": "germany deutschland de", "PA": "france fr", "AS": "netherlands nederland nl",
    "BR": "belgium belgique belgië be", "LS": "portugal pt", "IR": "ireland ie",
    "L": "united-kingdom great-britain england scotland wales uk gb", "SW": "switzerland schweiz suisse svizzera ch",
    "MC": "spain españa es", "VI": "austria österreich at", "ST": "sweden sverige se", "CO": "denmark danmark dk",
    "HE": "finland suomi fi", "OL": "norway norge no", "WA": "poland polska pl", "TO": "canada ca",
    "AX": "australia au", "T": "japan jp", "HK": "hong-kong hk", "SI": "singapore sg", "NS": "india in",
    "SA": "brazil brasil br", "": "united-states united-states-of-america usa us",
}
_HOME_OF = {name.replace("-", " "): suffix for suffix, names in _HOME.items() for name in names.split()}
_COMMON_WORDS = frozenset("inc corp plc spa group the company ltd holding holdings etf ucits fund".split())
_TYPES = {"EQUITY": "stock", "ETF": "etf", "MUTUALFUND": "fund"}


def valid_isin(text: str) -> bool:
    """Twelve characters whose check digit is right."""
    if not _ISIN_RE.fullmatch(text):
        return False
    digits = "".join(str(int(c, 36)) for c in text)
    total = sum(sum(divmod(int(d) * (2 if i % 2 else 1), 10)) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def typed_isin(text: str) -> str | None:
    """The ISIN in what someone typed or pasted, spaces and small letters allowed."""
    joined = re.sub(r"[\s-]", "", text).upper()
    return joined if _ISIN_RE.fullmatch(joined) else None


# What people call a company or an index -> the words the lists use for it.
_KNOWN_AS = {
    "credem": "credito emiliano", "tim": "telecom italia", "google": "alphabet", "facebook": "meta platforms",
    "sp500": "s&p 500", "s&p500": "s&p 500", "stm": "stmicroelectronics",
}
_ENDINGS = frozenset("spa sa ag nv plc inc corp ltd se".split())


def meanings(q: str) -> list[str]:
    """What to search for when someone types `q`: the name the lists use first, then the words as typed.
    "Eni Spa" is searched as "eni", because the lists write S.p.A."""
    words = q.split()
    short = " ".join(w for w in words if w.lower().replace(".", "") not in _ENDINGS) if len(words) > 1 else q
    known = _KNOWN_AS.get((short or q).strip().lower())
    return [known, short or q] if known else [short or q]


def typed_ticker(repo, typed: str, currency: str | None = None) -> str:
    """The listing meant by a ticker typed by hand. Without an ending such as ".MI" the app reads a US
    ticker; when there is none, or the price was in another currency, the person's own exchange is meant."""
    from investapp.catalog import symbol_index

    ticker = typed.strip().upper()
    stored = repo.get_profile()
    home = home_exchange(stored[0].country) if stored else None
    if "." in ticker or not home or valid_isin(ticker) or repo.get_asset_row(ticker) is not None:
        return ticker
    at_home = f"{ticker}.{home}"
    listed = symbol_index().get(at_home)
    traded_in = listed.price_currency if listed else (get(at_home) or {}).get("currency")
    if traded_in is None:
        return ticker
    abroad = ticker in symbol_index() or get(ticker) is not None
    return at_home if not abroad or (currency or "").strip().upper() == traded_in.upper() else ticker


def suffix(symbol: str) -> str:
    """"MI" for "SWDA.MI"; "" for a US listing, which the app's lists write "AAPL.US"; BOND for a bond."""
    if valid_isin(symbol.upper()):
        return BOND
    end = symbol.upper().rpartition(".")[2] if "." in symbol else ""
    return "" if end == "US" else end


def exchange_name(symbol: str) -> str:
    return EXCHANGES.get(suffix(symbol), suffix(symbol))


def home_exchange(country: str) -> str | None:
    """The suffix of the exchange people in this country usually buy on; None when unknown."""
    return _HOME_OF.get(" ".join(country.casefold().split()))


def fold(text: str) -> str:
    """Lower case without accents, so "L'Oreal" finds "L'Oréal"."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().replace("'", "")
    return (plain or text).lower()


# --- The unpacked list ---------------------------------------------------------------------------

def _path() -> Path:
    return resolve_path(get_settings().database_path).parent / "listings.db"


def _stamp() -> int:
    ends = bytes([_LAYOUT])
    for file in (FILE, BONDS_FILE):
        if file.exists():
            with file.open("rb") as packed:
                size = packed.seek(-8, os.SEEK_END)  # a gzip file ends with the checksum and size of its contents
                ends += packed.read() + str(size).encode()
    return zlib.crc32(ends) & 0x7FFFFFFF


def _version(path: Path) -> int:
    if not path.exists():
        return -1
    try:
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        return -1


def _packed(file: Path) -> Iterator[dict[str, str]]:
    if file.exists():
        with gzip.open(file, "rt", encoding="utf-8", newline="") as text:
            yield from csv.DictReader(text)


def _unpack(target: Path, stamp: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = target.with_suffix(".new")
    fresh.unlink(missing_ok=True)
    with closing(sqlite3.connect(fresh)) as conn:
        conn.execute("PRAGMA journal_mode = OFF")
        conn.execute(
            "CREATE TABLE listings (symbol TEXT PRIMARY KEY, name TEXT, isin TEXT, currency TEXT, type TEXT, "
            "region TEXT, sector TEXT, risk TEXT, size INTEGER, suffix TEXT, words TEXT, coupon TEXT, maturity TEXT) WITHOUT ROWID")
        conn.executemany(
            "INSERT OR IGNORE INTO listings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            ((r["symbol"], r["name"], r["isin"] or None, r["currency"], r["type"], r["region"], r["sector"],
              r["risk"], int(r["size"] or 0), suffix(r["symbol"]), fold(f"{r['symbol']} {r['name']}"))
             for r in _packed(FILE)))
        conn.executemany(
            "INSERT OR IGNORE INTO listings VALUES (?, ?, ?, ?, 'bond', ?, 'fixed-income', ?, 0, ?, ?, ?, ?)",
            ((r["isin"], r["name"], r["isin"], r["currency"], r["region"], r["risk"], BOND,
              fold(f"{r['isin']} {r['name']} {r['words']}"), r["coupon"] or None, r["maturity"] or None)
             for r in _packed(BONDS_FILE)))
        conn.execute("CREATE INDEX by_isin ON listings (isin)")
        conn.execute(f"PRAGMA user_version = {stamp}")
        conn.commit()
    os.replace(fresh, target)


def _ready() -> Path | None:
    """The unpacked list, made first when it is missing or older than the one shipped (a few seconds)."""
    if not FILE.exists():
        return None
    with _lock:
        path, stamp = _path(), _stamp()
        if _version(path) != stamp:
            try:
                _unpack(path, stamp)
            except (OSError, sqlite3.Error):  # Windows refuses to replace a file that is being read
                logger.warning("The wide list was not unpacked; the next search tries again", exc_info=True)
        return path if path.exists() else None


def _query(sql: str, params: Iterable[object] = ()) -> list[dict]:
    path = _ready()
    if path is None:
        return []
    try:
        with closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    except sqlite3.Error:
        logger.warning("The wide list can't be read", exc_info=True)
        return []


def prepare() -> None:
    """Unpack the list ahead of the first search. Never raises."""
    try:
        _ready()
    except Exception:
        logger.warning("The wide list is not ready", exc_info=True)


def count_by_exchange() -> dict[str, int]:
    """{ticker suffix: listings}"""
    return {r["suffix"]: r["n"] for r in _query("SELECT suffix, COUNT(*) AS n FROM listings GROUP BY suffix")}


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def search(q: str = "", *, asset_type: str | None = None, region: str | None = None, sector: str | None = None,
           exchange: str | None = None, home: str | None = None, limit: int = 50) -> list[dict]:
    """Listings with every word of `q`, or with that ISIN. Best first: the exact ticker, the person's
    own exchange, names that start with the words, bigger companies. Bonds that were paid back are left out."""
    where, params = ["(maturity IS NULL OR maturity >= DATE('now'))"], []
    isin, words = typed_isin(q), fold(q).split()
    if isin:
        where.append("isin = ?")
        params.append(isin)
    else:
        for word in words:
            where.append("(words LIKE ? ESCAPE '\\' OR isin LIKE ? ESCAPE '\\')")
            params += [_like(word), _like(word)[1:]]
    if asset_type:
        where.append("'|' || type || '|' LIKE ?")
        params.append(f"%|{asset_type}|%")
    for column, value in (("region", region), ("sector", sector)):
        if value:
            where.append(f"{column} LIKE ? ESCAPE '\\'")
            params.append(_like(value))
    if exchange is not None:
        where.append("suffix = ?")
        params.append("" if exchange.upper() == "US" else exchange.upper())
    ticker = q.strip().upper()
    order = [ticker, ticker + ".%" if ticker and "%" not in ticker else "-", home if home is not None else "-",
             _like(fold(q.strip()))[1:]]
    return _query(
        f"SELECT * FROM listings WHERE {' AND '.join(where)} "
        "ORDER BY symbol = ? OR symbol LIKE ? DESC, suffix = ? DESC, LOWER(name) LIKE ? ESCAPE '\\' DESC, "
        "size DESC, LENGTH(name), symbol LIMIT ?", [*params, *order, limit])


def by_isin(isin: str, home: str | None = None) -> list[dict]:
    """Every exchange one product trades on, the person's own first."""
    wanted = typed_isin(isin)
    return without_mistakes(search(wanted, home=home, limit=50)) if wanted else []


def at_home(assets: list[AssetCandidate], ours: set[str], home: str, currency: str,
            followed: set[str]) -> list[tuple[AssetCandidate, set[str]]]:
    """For each fund in the app's own lists (`ours`), its listing on the exchange at home, and the other listings of
    the same fund in `assets`. The listing takes the fund's facts from our list, which knows more of them than the
    wide one. Shares are left alone: each trades mainly in one place. So are funds not listed at home. A
    fund the person already follows on another exchange stays there."""
    from investapp.services.universe_loader import _slugify

    funds: dict[str, list[AssetCandidate]] = {}
    for asset in assets:
        if asset.isin and asset.asset_type != "stock" and asset.symbol.upper() != asset.isin.upper():
            funds.setdefault(asset.isin.upper(), []).append(asset)
    out = []
    for isin, same in funds.items():
        known = [a for a in same if a.symbol in ours]
        if not known:
            continue
        chosen = [a for a in same if a.symbol.upper() in followed]
        if chosen and not any(suffix(a.symbol) == home for a in chosen):
            out.append((chosen[0], {a.symbol for a in same} - {chosen[0].symbol}))
            continue
        there = [(a.symbol, a.price_currency) for a in known if suffix(a.symbol) == home] or [
            (f["symbol"], f["currency"]) for f in by_isin(isin, home) if f["suffix"] == home]
        if not there:
            continue
        symbol, traded_in = min(there, key=lambda t: t[1] != currency)  # London has some funds in two currencies
        best = min(known, key=lambda a: (a.symbol != symbol, a.ter_pct is None))
        if best.symbol != symbol:
            best = best.model_copy(update={"asset_id": _slugify(symbol), "symbol": symbol, "price_currency": traded_in})
        out.append((best, {a.symbol for a in same} - {symbol}))
    return out


def without_mistakes(found: list[dict]) -> list[dict]:
    """The wide list confuses the share classes of a few funds. Where the app's own lists have another
    ISIN for a ticker, they are right."""
    from investapp.catalog import symbol_index

    known = symbol_index()
    return [f for f in found if not f["isin"] or (asset := known.get(f["symbol"].upper())) is None
            or not asset.isin or asset.isin.upper() == f["isin"]]


def get(symbol: str) -> dict | None:
    wanted = symbol.strip().upper()
    if wanted in _found_online:
        return _found_online[wanted]
    return next(iter(_query("SELECT * FROM listings WHERE symbol IN (?, ?) LIMIT 1",
                            (wanted, wanted.removesuffix(".US")))), None)


# --- Yahoo's own search --------------------------------------------------------------------------

def search_online(q: str, transport: httpx.BaseTransport | None = None) -> list[dict]:
    """What Yahoo finds for a name, a ticker or an ISIN, in the shape of a listing. Raises
    httpx.HTTPError when Yahoo can't be asked."""
    isin = typed_isin(q)
    with httpx.Client(timeout=10.0, follow_redirects=True, transport=transport) as client:
        response = client.get(_SEARCH_URL, params={"q": isin or q.strip(), "quotesCount": 20, "newsCount": 0},
                              headers={"User-Agent": "Mozilla/5.0"})
        response.raise_for_status()
        quotes = response.json().get("quotes") or []
    out = []
    if len(_found_online) > 5000:
        _found_online.clear()
    for quote in quotes:
        kind = _TYPES.get(quote.get("quoteType") or "")
        symbol = quote.get("symbol") or ""
        if not kind or not symbol:
            continue
        known = get(symbol) or {}
        found = {
            "symbol": symbol, "name": quote.get("longname") or quote.get("shortname") or symbol,
            "isin": isin or known.get("isin"), "currency": known.get("currency") or "", "type": known.get("type") or kind,
            "region": known.get("region") or "", "sector": known.get("sector") or _yahoo_sector(quote.get("sector")),
            "risk": known.get("risk") or "growth", "size": known.get("size") or 0, "suffix": suffix(symbol)}
        _found_online[symbol.upper()] = found
        out.append(found)
    return out


def _yahoo_sector(name: str | None) -> str:
    return {"Financial Services": "financials", "Consumer Cyclical": "consumer", "Consumer Defensive": "consumer",
            "Basic Materials": "materials", "Communication Services": "communication"}.get(
                name or "", (name or "").lower().replace(" ", "-"))


# --- Into the catalog ----------------------------------------------------------------------------

def candidate(listing: dict) -> AssetCandidate:
    from investapp.services.universe_loader import _row_to_candidate

    row = {k: listing.get(v) or "" for k, v in (
        ("symbol", "symbol"), ("name", "name"), ("asset_type", "type"), ("regions", "region"),
        ("sectors", "sector"), ("risk_level", "risk"), ("isin", "isin"), ("price_currency", "currency"))}
    found = _row_to_candidate(row)
    assert found is not None  # a listing always has a ticker, a name and a type
    return found


def adopt(repo, symbol: str) -> None:
    """Put a listing in the catalog when it is not there yet, or only as a bare name from the SEC or
    Wikipedia, so that the rest of the app knows its type, region, sector and ISIN. An unknown ticker
    is left alone. Never raises."""
    from investapp import catalog

    try:
        entry = (repo.get_catalog_entry(catalog.canonical_symbol(symbol))
                 or repo.get_catalog_entry(symbol.strip().upper()))
        if entry is not None and entry["source"] in ("curated", SOURCE):
            return
        found = get(symbol)
        if found is None:
            return
        repo.bulk_upsert_catalog([(candidate(found), SOURCE, [])])
        # The person chose it, so it counts at once; the price check comes with its first price.
        repo.mark_catalog_verified(found["symbol"])
        if entry is not None and entry["active"]:
            repo.set_catalog_active_tier(found["symbol"], entry["tier"])
        catalog.clear_caches()
    except Exception:
        logger.warning("%s was not added to the catalog", symbol, exc_info=True)


def _same_name(a: str, b: str) -> bool:
    """A word in common, or the same start once spaces are gone ("Exxon Mobil", "ExxonMobil")."""
    first, second = (re.findall(r"[a-z0-9]+", fold(x)) for x in (a, b))
    shared = {w for w in set(first) & set(second) if len(w) > 2 and w not in _COMMON_WORDS}
    return bool(shared) or len("".join(first)) > 4 and "".join(first)[:5] == "".join(second)[:5]


def fill_isins(repo) -> int:
    """Give catalog rows without an ISIN the one from the wide list: same ticker, and a name that has
    a word in common, because tickers get reused. Never raises."""
    from investapp import catalog

    try:
        rows = repo.catalog_without_isin()
        found: dict[str, str] = {}
        for start in range(0, len(rows), 500):
            part = {r["symbol"].upper().removesuffix(".US"): r for r in rows[start:start + 500]}
            for hit in _query(f"SELECT symbol, name, isin FROM listings WHERE isin IS NOT NULL AND symbol IN "
                              f"({','.join('?' * len(part))})", part):
                row = part[hit["symbol"]]
                if _same_name(row["name"], hit["name"]):
                    found[row["symbol"]] = hit["isin"]
        if found:
            repo.set_catalog_isins(found)
            catalog.clear_caches()
        return len(found)
    except Exception:
        logger.warning("ISINs were not filled in", exc_info=True)
        return 0
