"""Builds the online demo: InvestApp running in the visitor's browser, with invented data and no server.

    python scripts/build_demo.py [--out dist/demo]

It fills a temporary database with an invented person (`demo/example.py`) and invented prices
(`demo/market.py`), and packs it with the app and a Python that runs in a browser (Pyodide). It also
saves the first page and its answers, so that visitors see the app at once while it starts. The app's
own database and `.env` are never touched. The network is used once, for Pyodide and the packages in
`demo/packages.txt`, whose hashes are checked; they are kept in `dist/.demo-engine`.

See docs/demo.md for what works in the demo and how to put it on a website.
"""
import argparse
import asyncio
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent / "demo"
CACHE = ROOT / "dist/.demo-engine"
WIDE_LIST = ROOT / "data/universes/_listings.csv.gz"  # loaded after the app has started

PYODIDE = "314.0.8"
PYODIDE_SHA256 = "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb"
PYODIDE_FILES = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip"]
PLATFORM = "pyemscripten_2026_0_wasm32"  # belongs to the Pyodide version, as Python 3.14 does

HORIZONS = ["1m", "3m", "6m", "1a", "3a", "5a", "ytd", "max"]
# Shown before the app has started: what the pages load by themselves. Anything else waits for the app.
READS = [
    "/api/ai/assessment/latest", "/api/ai/caps", "/api/ai/deep-dive/suggestions", "/api/ai/jobs/current",
    "/api/ai/scorecard", "/api/ai/status", "/api/assistant/", "/api/assistant/upkeep", "/api/config/",
    "/api/connection", "/api/news/", "/api/portfolio/allocation", "/api/portfolio/goal",
    "/api/portfolio/look-through", "/api/portfolio/returns", "/api/portfolio/split", "/api/portfolio/summary",
    "/api/system/catalog-status", "/api/trading/practice", "/api/trading/state", "/api/transactions/",
    "/api/transactions/splits", "/api/universe/indices",
    *(f"/api/portfolio/history?horizon={h}" for h in HORIZONS),
]


def _isolate(folder: Path) -> None:
    """Before the app is imported: no setting of this computer may reach the public demo."""
    if any(name.split(".")[0] == "investapp" for name in sys.modules):
        raise RuntimeError("Build the demo in a process of its own.")
    for key in [k for k in os.environ if k.startswith("INVESTAPP_")]:
        del os.environ[key]
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False
    os.environ.update(INVESTAPP_DATABASE_PATH=str(folder / "base.db"), INVESTAPP_BACKFILL_ENABLED="0",
                      INVESTAPP_MARKET_PROVIDER="yahoo")
    sys.path[:0] = [str(ROOT / "src"), str(HERE), str(HERE.parent)]
    import engine
    engine.fit_browser()


def _fill(now: datetime) -> None:
    """The example person, in the database that is in use."""
    import engine
    import example
    from build_catalog import build

    from investapp.services.macro import MacroService
    from investapp.services.runtime import MonitoringWorkflow
    from investapp.storage import AppRepository, get_connection, init_db

    init_db()
    repo, workflow = AppRepository(), MonitoringWorkflow()
    build(repo, include_web=False)
    workflow.recompute_active_universe()
    market, yahoo = engine.open_market(now)
    recent, followed = now.date() - timedelta(days=400), {b[0] for b in example._BUYS} | {w[0] for w in example._WATCHED}
    repo.bulk_save_price_snapshots([row for s in yahoo for row in market.history(
        yahoo[s], s, market.days[0] if s in followed else recent)])

    repo.save_profile(example.profile())
    example.fundamentals(repo)
    repo.save_industries({a.symbol: market.industry(yahoo[a.symbol])
                          for a in repo.load_active_catalog() if a.asset_type == "stock"})
    example.fund_contents(repo, now.date())
    example.practice_portfolios(repo, market)
    with get_connection() as conn:  # the practice past fetched rates with an older clock
        conn.execute("DELETE FROM fx_rates")
        # ... and stored old prices as today's
        conn.execute("DELETE FROM asset_price_snapshots WHERE recorded_at >= ?", (now.date().isoformat(),))
    repo.bulk_save_price_snapshots([row for s in yahoo for row in market.history(
        yahoo[s], s, market.days[-3])])
    example.records(repo, now.date())
    MacroService().get_context()
    engine.settle()
    workflow.run_monitoring_cycle()
    engine.settle()


def _record() -> tuple[str, dict[str, dict]]:
    """(the first page, the answers to READS), from the real app."""
    import engine

    app = engine.create()

    def read(url: str) -> tuple[int, bytes]:
        status, _, body = asyncio.run(engine.ask("GET", url, app=app))
        engine.settle()
        return status, body

    page = read("/")[1].decode()
    return page, {url: {"status": (got := read(url))[0], "body": json.loads(got[1])} for url in READS}


def _download_engine() -> tuple[Path, Path]:
    """(Pyodide's files, the packages), downloaded once and checked against the hashes in the repository."""
    wanted = hashlib.sha256((HERE / "packages.txt").read_bytes() + PYODIDE_SHA256.encode()).hexdigest()[:16]
    done = CACHE / wanted
    if not done.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as name:
            work = Path(name) / "engine"
            (work / "pyodide").mkdir(parents=True)
            url = f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz"
            with urllib.request.urlopen(url, timeout=120) as answer:
                packed = answer.read()
            if hashlib.sha256(packed).hexdigest() != PYODIDE_SHA256:
                raise SystemExit(f"{url} is not the file this demo was made with.")
            with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
                for file in PYODIDE_FILES:
                    (work / "pyodide" / file).write_bytes(archive.extractfile(f"package/{file}").read())
            subprocess.run([sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check", "--no-deps",
                            "--require-hashes", "--platform", PLATFORM, "--platform", "any", "--python-version", "314",
                            "--implementation", "cp", "--abi", "cp314", "--abi", "none",
                            "-r", str(HERE / "packages.txt"), "-d", str(work / "packages")], check=True)
            work.rename(done)
    return done / "pyodide", done / "packages"


def _pack_app(target: Path, folder: Path, now: datetime, packages: Path | None) -> None:
    """Everything Python needs in the browser, in one file."""
    import engine

    slim = folder / "start.db"
    with sqlite3.connect(folder / "base.db") as conn:
        prices = engine.pack_prices(conn.execute(
            "SELECT symbol, recorded_at, price, price_currency FROM asset_price_snapshots "
            "WHERE data_source = 'yahoo_history' ORDER BY symbol, recorded_at"))
        conn.execute("DELETE FROM asset_price_snapshots WHERE data_source = 'yahoo_history'")
        conn.commit()
        conn.execute("VACUUM INTO ?", (str(slim),))
    conn.close()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as out:
        out.write(slim, "start.db")
        out.writestr("prices.json", prices)
        out.writestr("now.txt", now.isoformat())
        out.writestr("src/investapp/static/empty.txt", "")  # the website serves these; the app wants the folder
        for name in ("engine.py", "market.py", "example.py"):
            out.write(HERE / name, name)
        for top, skip in ((ROOT / "src/investapp", "static"), (ROOT / "data/universes", None)):
            for file in sorted(top.rglob("*")):
                inside = file.relative_to(ROOT)
                big_list = top.name == "universes" and file.name.startswith("_")
                if (file.is_file() and not big_list and "__pycache__" not in inside.parts
                        and file.relative_to(top).parts[0] != skip):
                    out.write(file, inside.as_posix())
        for file in sorted(packages.iterdir()) if packages else []:
            if file.suffix == ".whl":
                with zipfile.ZipFile(file) as wheel:
                    for name in wheel.namelist():
                        out.writestr(f"packages/{name}", wheel.read(name))
            else:  # MarkupSafe has no wheel for the browser; its plain Python is enough
                with tarfile.open(file) as archive:
                    for part in archive.getmembers():
                        inside = part.name.split("/", 1)[-1]
                        if part.isfile() and (inside.startswith("src/markupsafe/") and inside.endswith(".py")):
                            out.writestr(f"packages/{inside.removeprefix('src/')}", archive.extractfile(part).read())
                        elif inside == "LICENSE.txt":
                            out.writestr("packages/markupsafe/LICENSE.txt", archive.extractfile(part).read())


def build_demo(out: Path, now: datetime | None = None, with_python: bool = True) -> None:
    now = now or datetime.now(UTC).replace(microsecond=0)
    if out.exists() and any(out.iterdir()) and not (out / "demo.js").exists():
        raise SystemExit(f"{out} holds something else. Choose an empty folder.")
    pyodide, packages = _download_engine() if with_python else (None, None)
    with tempfile.TemporaryDirectory(prefix="investapp-demo-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        _isolate(folder)
        _fill(now)
        page, answers = _record()
        from market import dumps

        from investapp.config import SOURCE_URL

        shutil.rmtree(out, ignore_errors=True)
        (out / "engine").mkdir(parents=True)
        shell = (HERE / "shell.html").read_text(encoding="utf-8").replace("@SOURCE@", SOURCE_URL)
        for file, text in {"index.html": shell, "page.html": page,
                           "answers.json": dumps({"built": now.isoformat(), "answers": answers})}.items():
            (out / file).write_text(text, encoding="utf-8", newline="\n")
        for file in ("demo.js", "inside.js", "shell.css"):
            shutil.copyfile(HERE / file, out / file)
        shutil.copyfile(HERE / "worker.js", out / "engine/worker.js")
        shutil.copyfile(HERE / "README.txt", out / "README.txt")
        shutil.copytree(ROOT / "src/investapp/static", out / "static", ignore=shutil.ignore_patterns("manifest.webmanifest"))
        for file in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            shutil.copyfile(ROOT / file, out / file)
        if pyodide:
            shutil.copytree(pyodide, out / "engine/pyodide")
        _pack_app(out / "engine/app.zip", folder, now, packages)
        shutil.copyfile(WIDE_LIST, out / "engine/listings.bin")  # not .gz: some websites unpack that on the way


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the online demo as files for a website.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist/demo")
    parser.add_argument("--without-python", action="store_true", help="download nothing; the app can't start in the browser then (for the tests)")
    args = parser.parse_args()
    out = args.out.resolve()
    build_demo(out, with_python=not args.without_python)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"The demo is in {out} ({size / 1e6:.1f} MB). Try it: python -m http.server -d {json.dumps(str(out))}")


if __name__ == "__main__":
    main()
