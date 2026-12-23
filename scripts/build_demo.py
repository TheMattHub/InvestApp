"""Builds the online demo: InvestApp as plain files, with invented data and no server.

    python scripts/build_demo.py [--out dist/demo]

It fills a temporary database with an invented person (`demo/example.py`) and invented prices
(`demo/market.py`), runs the real app on it, and saves the page and every answer the page asks for.
In the browser, `demo/demo.js` gives those answers back. So the demo follows the app by itself: build
it again after a change. The app's own database, `.env` and the network are never touched.

See docs/demo.md for what works in the demo and how to put it on a website.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent / "demo"

# Typed requests whose answers are recorded. The first ones are shown as examples.
REQUESTS = [
    "I bought 5 MSFT yesterday at 480",
    "Watch Apple and Enel",
    "Less risk",
    "Avoid tobacco",
    "I can invest 300 a month",
    "Check my records",
    "What can you do?",
    "Remind me every month to invest",
    "Show my reminders",
    "Watch Apple",
    "Watch Enel",
    "More risk",
    "Avoid weapons",
    "No more than 20% in one sector",
    "Stop watching SAP",
    "Sell half of my Nestle",
]
SHOWN = 6
IMPORT_LIST = "10 SAP at 190\n200 Enel at 6.5\n4 Apple at 210"
SPLIT_AMOUNTS = [100, 200, 250, 300, 400, 500, 600, 750, 800, 1000, 1500, 2000, 2500, 3000, 5000, 10000]
HORIZONS = ["1m", "3m", "6m", "1a", "3a", "5a", "ytd", "max"]
# What the page loads by itself, apart from the addresses with a symbol or a search in them.
READS = [
    "/api/ai/assessment/latest", "/api/ai/caps", "/api/ai/deep-dive/suggestions", "/api/ai/jobs/current",
    "/api/ai/scorecard", "/api/ai/status", "/api/assistant/", "/api/assistant/upkeep", "/api/config/",
    "/api/connection", "/api/news/", "/api/portfolio/allocation", "/api/portfolio/goal",
    "/api/portfolio/look-through", "/api/portfolio/returns", "/api/portfolio/split", "/api/portfolio/summary",
    "/api/system/catalog-status", "/api/trading/practice", "/api/trading/state", "/api/transactions/",
    "/api/transactions/splits", "/api/universe/indices",
    *(_SLOW := [f"/api/portfolio/history?horizon={h}" for h in HORIZONS]),  # changes only with the holdings
]
# Asked without an AI set up; the app says so and points to Settings.
AI_POSTS = {
    "/api/ai/test": None, "/api/ai/assessment/estimate": None, "/api/ai/segments/estimate": {"asset_type": "stock"},
    "/api/ai/deep-dive/estimate": {"symbol": "MSFT.US"}, "/api/ai/practice/estimate": {"portfolio": ""},
}
_PRICE_FILES = 32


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


def _use(database: Path) -> None:
    from investapp import catalog
    from investapp.config import get_settings
    from investapp.services import isin_lookup, portfolio
    from investapp.services.universe_loader import UniverseLoader

    os.environ["INVESTAPP_DATABASE_PATH"] = str(database)
    get_settings.cache_clear()
    for cached in (catalog._load_catalog_cached, catalog._load_active_cached, catalog._load_symbol_index_cached,
                   portfolio._catalog_index, portfolio._catalog_by_symbol, isin_lookup._catalog_by_isin):
        cached.cache_clear()
    UniverseLoader._cache = UniverseLoader._cache_signature = None


def _settle() -> None:
    """Wait for what the app does in the background after a request."""
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and thread.name in ("split-check", "industries", "macro-refresh"):
            thread.join(60)


def _fill(now: datetime):
    """The example person, in the database that is in use. Returns the market and the assets' Yahoo symbols."""
    import random

    import example
    import market as invented
    from build_catalog import build

    from investapp.services.fx import normalize_currency
    from investapp.services.macro import MacroService
    from investapp.services.providers import _to_yahoo_symbol
    from investapp.services.runtime import MonitoringWorkflow
    from investapp.storage import AppRepository, get_connection, init_db

    market = invented.Market(now)
    invented.install(market)
    init_db()
    repo, workflow = AppRepository(), MonitoringWorkflow()
    build(repo, include_web=False)
    workflow.recompute_active_universe()
    assets = {a.symbol: a for a in repo.load_active_catalog()}
    yahoo = {s: _to_yahoo_symbol(s) for s in assets}
    for symbol, asset in assets.items():
        price = example.PRICES.get(symbol) or float(f"{random.Random('price' + symbol).lognormvariate(4.2, 0.7):.4g}")
        kind = asset.asset_type.split("|")[0]
        market.add(yahoo[symbol], asset.name, kind, normalize_currency(asset.price_currency) or "USD", price)
    recent, followed = now.date() - timedelta(days=400), {b[0] for b in example._BUYS} | {w[0] for w in example._WATCHED}
    repo.bulk_save_price_snapshots([row for s in assets for row in market.history(
        yahoo[s], s, market.days[0] if s in followed else recent)])

    repo.save_profile(example.profile())
    example.fundamentals(repo)
    repo.save_industries({s: market.industry(yahoo[s]) for s, a in assets.items() if a.asset_type == "stock"})
    example.fund_contents(repo, now.date())
    example.practice_portfolios(repo, market)
    with get_connection() as conn:  # the practice past fetched rates with an older clock
        conn.execute("DELETE FROM fx_rates")
        # ... and stored old prices as today's
        conn.execute("DELETE FROM asset_price_snapshots WHERE recorded_at >= ?", (now.date().isoformat(),))
    repo.bulk_save_price_snapshots([row for s in assets for row in market.history(
        yahoo[s], s, market.days[-3])])
    example.records(repo, now.date())
    MacroService().get_context()
    workflow.run_monitoring_cycle()
    _settle()
    return market, yahoo


class Recorder:
    """Asks the real app, in this process, and keeps the answers."""

    def __init__(self, folder: Path) -> None:
        from fastapi.testclient import TestClient

        from investapp.app import create_app

        self.folder, self.base_db = folder, folder / "base.db"
        self.client = TestClient(create_app())  # without its start-up jobs
        self.states: dict[str, dict] = {}
        self.sets: dict[str, dict] = {}
        self.copies = 0
        self.base: dict[str, dict] | None = None

    def read(self, url: str) -> dict:
        r = self.client.get(url)
        body = r.json()
        if url == "/api/news/":  # no real source may stand under an invented headline
            for item in (i for c in body["categories"] for i in c["items"]):
                item["source"] = "invented"
        return {"status": r.status_code, "body": body}

    def everything(self) -> tuple[dict[str, dict], dict[str, str]]:
        """(answers by address, HTML by page id)."""
        reads = {url: self.read(url) for url in READS if url not in _SLOW}
        same = self.base is not None and reads["/api/transactions/"] == self.base["/api/transactions/"]
        reads |= {url: self.base[url] if same else self.read(url) for url in _SLOW}
        return reads, pages_of(self.client.get("/").text)

    def start(self) -> None:
        self.base, self.pages = self.everything()

    def copy(self) -> None:
        """Go on with a fresh copy of the example database."""
        self.copies += 1
        target = self.folder / f"copy-{self.copies}.db"
        with sqlite3.connect(self.base_db) as a, sqlite3.connect(target) as b:
            a.backup(b)
        a.close()
        b.close()
        _use(target)

    def state(self) -> str:
        """What the page shows now, as differences from the start."""
        _settle()
        reads, pages = self.everything()
        name = f"s{len(self.states) + 1}"
        self.states[name] = {
            "reads": {u: a for u, a in reads.items() if a != self.base[u] and u != "/api/news/"},
            "pages": {p: h for p, h in pages.items() if h != self.pages[p]},
        }
        return name

    def post(self, path: str, body: dict | None = None) -> dict:
        r = self.client.post(path, json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"{path} answered {r.status_code}: {r.text}")
        return r.json()

    # ── The assistant ─────────────────────────────────────────────────

    def ask(self, text: str, found: dict[str, dict]) -> None:
        """Record a request, the answers behind its choices, and its change with undo."""
        key = normal(text)
        if key in found:
            return
        self.copy()
        reply = found[key] = self.post("/api/assistant/message", {"text": text, "conversation": "demo"})
        if reply.get("done"):
            reply["state"] = self.state()
        self._change(reply)
        for choice in reply.get("choices") or []:
            self.ask(choice["send"], found)
        if reply.get("choices"):  # those that lead somewhere
            reply["choices"] = [c for c in reply["choices"] if found[normal(c["send"])].get("change_set")]

    def _change(self, reply: dict) -> None:
        change = reply.get("change_set")
        if not change:
            return
        real, shown = change["set_id"], 101 + len(self.sets)
        done = self.post(f"/api/assistant/changes/{real}/apply")
        entry = self.sets[str(shown)] = {"title": change["title"], "apply": done}
        self._rank_again(change)
        entry["state"] = self.state()
        entry["undo"] = self.post(f"/api/assistant/changes/{real}/undo")
        entry["dismiss"] = {**change, "status": "dismissed"}
        for part in (change, done, entry["undo"], entry["dismiss"]):
            part["set_id"] = shown
        for listed in self.states[entry["state"]]["reads"]["/api/assistant/"]["body"]["recent"]:
            listed["set_id"] = shown

    @staticmethod
    def _rank_again(change: dict) -> None:
        """The market check that follows within half an hour in the app."""
        if any("profile" in c["kind"] for c in change["changes"]):
            from investapp.services.runtime import MonitoringWorkflow
            _settle()
            MonitoringWorkflow().run_monitoring_cycle()

    def import_list(self) -> dict:
        self.copy()
        reply = self.post("/api/assistant/import", {"text": IMPORT_LIST, "answers": {}})
        if reply["questions"]:
            raise RuntimeError(f"The example list raises questions: {reply['questions']}")
        self._change(reply)
        return {"text": IMPORT_LIST, "reply": reply}

    def without_ai(self) -> dict:
        self.copy()
        answers = {}
        for path, body in AI_POSTS.items():
            r = self.client.post(path, json=body)
            answers[path] = {"status": r.status_code, "body": r.json()}
        return answers

    def waiting_orders(self) -> dict:
        """The AI's waiting request, approved and declined."""
        orders = {}
        for order in self.base["/api/trading/state"]["body"]["waiting"]:
            answers = orders[order["order_id"]] = {}
            for action in ("approve", "decline"):
                self.copy()
                body = {"fingerprint": order["fingerprint"]} if action == "approve" else None
                reply = self.post(f"/api/trading/orders/{order['order_id']}/{action}", body)
                answers[action] = {"reply": reply, "state": self.state()}
        return orders


def normal(text: str) -> str:
    """How demo.js compares what is typed; keep the two alike."""
    return re.sub(r"[\s.!?]+$", "", re.sub(r"\s+", " ", text.strip().lower()))


def pages_of(html: str) -> dict[str, str]:
    main = html[html.index('<main class="main-content">'):html.index("</main>")]
    parts = re.split(r'(?=<section id="page-)', main)[1:]
    return {re.match(r'<section id="([\w-]+)"', p)[1]: relative(p).strip() for p in parts}


def relative(html: str) -> str:
    """The demo may live in any folder of a site."""
    return re.sub(r"""(["'(])/static/""", r"\1static/", html)


def shell(html: str, now: datetime, source: str) -> str:
    """The app's page with the demo's script first, its banner, and links that work without a server."""
    def swap(old: str, new: str) -> None:
        nonlocal html
        if html.count(old) != 1:
            raise RuntimeError(f"The page changed: {old!r} is there {html.count(old)} times. Adapt build_demo.py.")
        html = html.replace(old, new)

    html = relative(html)
    swap('<meta charset="UTF-8" />', '<meta charset="UTF-8" />\n  '
         '<meta name="description" content="Look around InvestApp, an open-source investment tracker, with invented data. Nothing to install." />\n  '
         f'<script>window.INVESTAPP_DEMO = {{ built: "{now.isoformat()}" }};</script>\n  <script src="demo.js"></script>\n  '
         '<link rel="stylesheet" href="demo.css" />')
    html = re.sub(r"<title>.*?</title>", "<title>InvestApp demo</title>", html, count=1)
    html = re.sub(r'\s*<link rel="manifest"[^>]*>', "", html)  # the demo is not to be installed as the app
    swap('<main class="main-content">', f"""<main class="main-content">
  <aside class="demo-note" aria-label="About this demo">
    <p><strong>Demo with invented data.</strong> <span>Every price, figure, holding and headline is made up, and nothing you type leaves this page.</span></p>
    <button type="button" id="demo-reset" class="btn btn-ghost btn-sm" onclick="INVESTAPP_DEMO.reset()" hidden>Start again</button>
    <a class="btn btn-primary btn-sm" href="{source}#install" target="_blank" rel="noopener noreferrer">Get InvestApp</a>
  </aside>""")
    swap("</main>", "</main>\n  <script>INVESTAPP_DEMO.restorePages();</script>")
    return html


def build_demo(out: Path, now: datetime | None = None, requests: list[str] = REQUESTS) -> None:
    now = now or datetime.now(UTC).replace(microsecond=0)
    with tempfile.TemporaryDirectory(prefix="investapp-demo-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        _isolate(folder)
        market, yahoo = _fill(now)
        from market import dumps, prices_for_browser

        from investapp.config import SOURCE_URL
        from investapp.storage import AppRepository

        recorder = Recorder(folder)
        recorder.start()
        page = shell(recorder.client.get("/").text, now, SOURCE_URL)
        reads = recorder.base
        for amount in SPLIT_AMOUNTS:
            reads[f"/api/portfolio/split?amount={amount}"] = recorder.read(f"/api/portfolio/split?amount={amount}")
        found = []
        for kind in ("stock", "etf", "bond", "fund"):  # the search answers 500 at most
            for region in (None, "United States"):
                url = f"/api/universe/search?limit=500&verified_only=false&asset_type={kind}" + (
                    f"&region={quote(region)}" if region else "")
                found += recorder.read(url)["body"]["results"]
        assets = AppRepository().search_catalog("", limit=100_000, verified_only=False)
        not_sold = {a["symbol"]: a["not_sold"] for a in found}
        isins = {a["isin"]: recorder.read(f"/api/portfolio/isin/{a['isin']}")["body"] for a in assets if a["isin"]}
        talk: dict[str, dict] = {}
        for text in requests:
            recorder.ask(text, talk)
        example_import = recorder.import_list()
        orders = recorder.waiting_orders()
        reads["/api/assistant/"]["body"]["examples"] = requests[:SHOWN]
        for state in recorder.states.values():
            if "/api/assistant/" in state["reads"]:
                state["reads"]["/api/assistant/"]["body"]["examples"] = requests[:SHOWN]
        rates = {c: market.rates(f"{c}EUR=X")[-1] for c in {a["price_currency"] for a in assets} - {"EUR", None, ""}}
        _use(folder / "base.db")

        files = {
            "index.html": page,
            "data/reads.json": dumps(reads),
            "data/assets.json": dumps([{**a, "not_sold": not_sold.get(a["symbol"], False)} for a in assets]),
            "data/isins.json": dumps(isins),
            "data/actions.json": dumps({
                "posts": recorder.without_ai(), "talk": talk, "sets": recorder.sets, "import": example_import, "orders": orders,
                "examples": requests[:SHOWN], "split_amounts": SPLIT_AMOUNTS, "rates": {**rates, "EUR": 1}}),
            **{f"data/states/{k}.json": dumps(v) for k, v in recorder.states.items()},
        }
        symbols = sorted(yahoo)
        for i in range(_PRICE_FILES):
            part = prices_for_browser(market, {s: yahoo[s] for s in symbols[i::_PRICE_FILES]})
            files[f"data/prices/{i}.json"] = dumps(part)
        files["data/price-files.json"] = dumps({s: i % _PRICE_FILES for i, s in enumerate(symbols)})
        _write(out, files)


def _write(out: Path, files: dict[str, str]) -> None:
    if out.exists():
        if any(out.iterdir()) and not (out / "demo.js").exists():
            raise SystemExit(f"{out} holds something else. Choose an empty folder.")
        shutil.rmtree(out)
    for name, text in files.items():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    for name in ("demo.js", "demo.css"):
        shutil.copyfile(HERE / name, out / name)
    static = ROOT / "src/investapp/static"
    shutil.copytree(static, out / "static", ignore=shutil.ignore_patterns("ocr", "manifest.webmanifest"))
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / name, out / name)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the online demo as plain files.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist/demo")
    parser.add_argument("--quick", action="store_true", help="record two of the assistant's requests only (for the tests)")
    args = parser.parse_args()
    out = args.out.resolve()
    build_demo(out, requests=["Watch Apple", "Check my records"] if args.quick else REQUESTS)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"The demo is in {out} ({size / 1e6:.1f} MB). Try it: python -m http.server -d {json.dumps(str(out))}")


if __name__ == "__main__":
    main()
