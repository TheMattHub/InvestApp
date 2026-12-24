"""Build data/universes/_bonds.csv.gz: the bonds that private investors can trade on the Italian
markets (MOT, ExtraMOT, EuroTLX), with ISIN, coupon and maturity. No prices.

Source: ESMA's Financial Instruments Reference Data System, whose legal notice allows reuse when the
source is named (see THIRD_PARTY_NOTICES.md). About 50 MB are downloaded. Run it again before a release:
    .venv/Scripts/python.exe scripts/build_bonds.py

Left out: certificates, credit-linked notes and securitisations. They are filed as debt too, but are
mostly quoted per piece and not in percent, so their value would come out wrong.
"""
from __future__ import annotations

import re
import sys
import tempfile
import zipfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from xml.etree.ElementTree import iterparse

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

_FILES = "https://registers.esma.europa.eu/solr/esma_registers_firds_files/select"
VENUES = {"MOTX", "XMOT", "ETLX"}
# ISO 10962 groups: bonds, convertibles, medium-term notes, money market, municipal.
KINDS = {"DB", "DC", "DT", "DY", "DN"}
COLUMNS = ("isin", "name", "currency", "coupon", "maturity", "region", "risk", "words")
_FIELDS = {"FullNm", "ShrtNm", "ClssfctnTp", "NtnlCcy", "MtrtyDt", "Fxd"}
_EMERGING = {"AR", "BR", "CL", "CN", "CO", "EG", "ID", "IN", "MA", "MX", "PE", "PH", "TR", "ZA"}
_EMERGING_NAMES = re.compile(
    r"^(ARGENTINA|BRAZIL|CHILE|COLOMBIA|EGYPT|INDONESIA|INDIA|MEXICO|MOROCCO|PERU|PHILIPPINES|SOUTH AFRICA|TURKEY)\b")
_NOT_ISSUER = {"XS", "EU"}  # international numbers say nothing about the issuer's country


def _download(folder: Path) -> list[Path]:
    import httpx

    since = (date.today() - timedelta(days=21)).isoformat()
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        answer = client.get(_FILES, params={
            "q": "file_name:FULINS_D*", "fq": f"publication_date:[{since}T00:00:00Z TO *]",
            "sort": "publication_date desc", "rows": 100, "wt": "json"})
        answer.raise_for_status()
        files = {d["file_name"]: d["download_link"] for d in answer.json()["response"]["docs"]}
        latest = max(name.split("_")[2] for name in files)
        chosen = {name: link for name, link in files.items() if name.split("_")[2] == latest}
        parts = int(next(iter(chosen)).split("of")[1][:2])
        if len(chosen) != parts:
            raise SystemExit(f"ESMA's list of {latest} has {len(chosen)} of {parts} files. Try again later.")
        out = []
        for name, link in chosen.items():
            got = client.get(link)
            got.raise_for_status()
            out.append(folder / Path(name).name)
            out[-1].write_bytes(got.content)
    return out


def read(path: Path) -> list[dict[str, str]]:
    """The debt instruments of one file that trade on the Italian markets."""
    with zipfile.ZipFile(path) as packed, packed.open(packed.namelist()[0]) as xml:
        return list(_read(xml))


def _read(xml) -> Iterator[dict[str, str]]:
    events = iterparse(xml, events=("start", "end"))
    _, root = next(events)
    for event, e in events:
        if event != "end" or not e.tag.endswith("}RefData"):
            continue
        found: dict[str, str] = {}
        for x in e.iter():
            tag = x.tag.rpartition("}")[2]
            if tag == "FinInstrmGnlAttrbts":
                found["isin"] = next((c.text or "" for c in x if c.tag.endswith("}Id")), "")
            elif tag == "TradgVnRltdAttrbts":
                found["venue"] = next((c.text or "" for c in x if c.tag.endswith("}Id")), "")
            elif tag in _FIELDS and tag not in found:
                found[tag] = (x.text or "").strip()
        root.clear()
        if found.get("venue") in VENUES and found.get("ClssfctnTp", "")[:2] in KINDS:
            yield found


def _row(found: dict[str, str]) -> dict[str, str]:
    from investapp.services.assistant.changes import day_text
    from investapp.services.listings import home_exchange

    isin, currency, maturity = found["isin"], found.get("NtnlCcy", ""), found.get("MtrtyDt", "")[:10]
    market_name = re.sub(rf"\s+{currency}$", "", " ".join(found.get("FullNm", "").split()))
    country = isin[:2]
    emerging = country in _EMERGING or _EMERGING_NAMES.match(market_name) is not None
    region = ("Emerging Markets" if emerging else "United States" if country == "US" else
              "Europe" if country == "EU" or country not in _NOT_ISSUER and home_exchange(country) not in
              (None, "", "TO", "AX", "T", "HK", "SI") else "")
    government = found["ClssfctnTp"][3:4] == "T"
    coupon = found.get("Fxd", "")
    return {
        "isin": isin, "name": f"{market_name}, due {day_text(maturity)}" if maturity else market_name,
        "currency": currency, "coupon": f"{float(coupon):g}" if coupon else "", "maturity": maturity,
        "region": region, "risk": "conservative" if government and not emerging and currency == "EUR" else "balanced",
        "words": f"{found.get('ShrtNm', '').split('/')[0]} {maturity[:4]}".strip()}


def build(found: list[dict[str, str]], today: date) -> list[dict[str, str]]:
    from investapp.services.listings import valid_isin

    rows = {f["isin"]: _row(f) for f in found if valid_isin(f.get("isin", "")) and f.get("FullNm")}
    return [rows[i] for i in sorted(rows) if not rows[i]["maturity"] or rows[i]["maturity"] >= today.isoformat()]


if __name__ == "__main__":
    from build_listings import write

    from investapp.services.listings import BONDS_FILE

    with tempfile.TemporaryDirectory() as folder, ProcessPoolExecutor(4) as pool:
        everything = [r for part in pool.map(read, _download(Path(folder))) for r in part]
    bonds = build(everything, date.today())
    write(bonds, BONDS_FILE, COLUMNS)
    print(f"{len(bonds)} bonds, {BONDS_FILE.stat().st_size / 1e3:.0f} kB")
