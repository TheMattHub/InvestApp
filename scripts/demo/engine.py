"""Runs InvestApp without a server, a second thread or a network.

In the online demo this is what answers the page: `worker.js` starts Python in the visitor's browser and
calls `start` once and `ask` for every request. `build_demo.py` uses the same functions to record the
first answers, so both give the same ones.
"""
import asyncio
import hashlib
import json
import os
import re
import threading
from collections.abc import Iterable
from concurrent import futures
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

PASSWORD = "alexdemo"  # Alex's trading password; the page says so where it is asked
_OWN = " It works in InvestApp on your own computer."
# What would need the world outside. Everything else is the real app at work.
_REFUSED = {
    ("POST", "/api/connection"): "Another AI assistant can't reach this demo." + _OWN,
    ("POST", "/api/ai/prices"): "The demo can't look up AI prices." + _OWN,
    ("POST", "/api/system/initialize-catalog"): "The demo keeps the lists it came with." + _OWN,
    ("POST", "/api/data/git-export"): "The demo has no way to GitHub." + _OWN,
    ("POST", "/api/data/git-import"): "The demo has no way to GitHub." + _OWN,
    ("POST", "/api/portfolio/look-through/refresh"): "The demo can't download fund contents." + _OWN,
}
_KEYS = "Please don't type keys or passwords here: the demo can't use them." + _OWN
_waiting: list["_Later"] = []


class _Later(threading.Thread):
    """A browser gives Python one thread. Work for the background waits until the answer is out."""

    def start(self) -> None:
        _waiting.append(self)

    def join(self, timeout: float | None = None) -> None:
        if self in _waiting:
            _waiting.remove(self)
            self.run()

    def is_alive(self) -> bool:
        return self in _waiting


class _Inline(futures.Executor):
    """Does the work at once instead of in other threads."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def submit(self, fn, /, *args, **kwargs) -> futures.Future:
        done = futures.Future()
        try:
            done.set_result(fn(*args, **kwargs))
        except Exception as error:
            done.set_exception(error)
        return done


def _scrypt(password: bytes, *, salt: bytes, n: int, r: int, p: int, maxmem: int = 0, dklen: int = 64) -> bytes:
    """Python in the browser has no scrypt. The demo's trading password is no secret, so anything repeatable will do."""
    return hashlib.shake_256(salt + password).digest(dklen)


def fit_browser() -> None:
    """What Python lacks in a browser. Before the app is imported."""
    import anyio.to_thread

    async def run_sync(func, *args, **kwargs):
        return func(*args)

    hashlib.scrypt = _scrypt
    threading.Thread, futures.ThreadPoolExecutor, anyio.to_thread.run_sync = _Later, _Inline, run_sync


def settle() -> None:
    """The work the app left for the background."""
    while _waiting:
        _waiting.pop(0).run()


def open_market(now: datetime):
    """The invented market, answering for every website from here on, and the assets' Yahoo symbols."""
    import market as invented
    from example import first_price

    from investapp.services.fx import normalize_currency
    from investapp.services.providers import _to_yahoo_symbol
    from investapp.storage import AppRepository

    market, yahoo = invented.Market(now), {}
    for asset in AppRepository().load_active_catalog():
        yahoo[asset.symbol] = _to_yahoo_symbol(asset.symbol)
        market.add(yahoo[asset.symbol], asset.name, asset.asset_type.split("|")[0],
                   normalize_currency(asset.price_currency) or "USD", first_price(asset.symbol))
        if asset.sectors[:1] == ["financials"]:
            market.banks.add(yahoo[asset.symbol])
    market.unknown = lambda symbol: _listed(market, symbol)
    invented.install(market)
    return market, yahoo


def _listed(market, symbol: str) -> None:
    """Something from the wide list gets an invented price once it is opened."""
    from example import first_price

    from investapp.services import listings
    from investapp.services.fx import normalize_currency

    if found := listings.get(symbol):
        market.add(symbol, found["name"], found["type"].split("|")[0],
                   normalize_currency(found["currency"]) or "USD", first_price(symbol))
        if found["sector"] == "financials":
            market.banks.add(symbol)


def add_wide_list(packed) -> None:
    from investapp.services import listings

    listings.FILE.write_bytes(packed.to_bytes() if hasattr(packed, "to_bytes") else packed)
    listings.prepare()


def pack_prices(rows: Iterable[tuple[str, str, float, str]]) -> str:
    """Daily closes as differences in the last digit: a twentieth of what they take in the database."""
    found: dict[str, tuple[str, list[str], list[float]]] = {}
    for symbol, day, price, currency in rows:  # in order of day
        _, days, closes = found.setdefault(symbol, (currency, [], []))
        days.append(day)
        closes.append(price)
    calendar = sorted({day for _, days, _ in found.values() for day in days})
    place = {day: i for i, day in enumerate(calendar)}
    packed = {}
    for symbol, (currency, days, closes) in found.items():
        start, digits = place[days[0]], max(len(repr(c).partition(".")[2]) for c in closes)
        if calendar[start:start + len(days)] != days:
            raise ValueError(f"The days of {symbol} have a gap")
        whole = [round(c * 10**digits) for c in closes]
        packed[symbol] = [currency, start, digits, whole[0], *(b - a for a, b in zip(whole, whole[1:]))]
    return json.dumps({"days": calendar, "closes": packed}, separators=(",", ":"))


def unpack_prices(text: str) -> Iterable[dict]:
    data = json.loads(text)
    for symbol, (currency, start, digits, *steps) in data["closes"].items():
        whole, before = 0, None
        for day, step in zip(data["days"][start:], steps):
            whole += step
            price = whole / 10**digits
            yield {"symbol": symbol, "recorded_at": day, "price": price, "price_currency": currency,
                   "change_percent": (price / before - 1) * 100 if before else None, "data_source": "yahoo_history"}
            before = price


_app = None


def start(folder: str, progress=lambda part: None) -> None:
    """The app on the example database in `folder`, as build_demo.py packed it."""
    global _app
    base = Path(folder)
    os.environ.update(INVESTAPP_DATABASE_PATH=str(base / "start.db"), INVESTAPP_BACKFILL_ENABLED="0",
                      INVESTAPP_MARKET_PROVIDER="yahoo")
    fit_browser()
    _app = create()
    progress(0.8)
    from investapp.storage import AppRepository

    open_market(datetime.fromisoformat((base / "now.txt").read_text()))
    AppRepository().bulk_save_price_snapshots(unpack_prices((base / "prices.json").read_text()))


def create():
    from investapp.app import create_app
    return create_app()  # without its start-up jobs


def _refusal(method: str, path: str, body: bytes) -> str | None:
    if (method, path) == ("POST", "/api/config/"):
        from investapp.services.app_settings import SECRET_KEYS
        values = json.loads(body or b"{}")
        if any(values.get(key) not in (None, "", "__set__") for key in SECRET_KEYS):
            return _KEYS
    return _REFUSED.get((method, path))


def _page(html: str) -> str:
    """The app's page, made to live in the demo's frame, in any folder of a website."""
    def swap(old: str, new: str) -> None:
        nonlocal html
        if html.count(old) != 1:
            raise RuntimeError(f"The page changed: {old!r} is there {html.count(old)} times. Adapt engine.py.")
        html = html.replace(old, new)

    html = re.sub(r"""(["'(])/static/""", r"\1static/", html)
    html = re.sub(r'\s*<link rel="manifest"[^>]*>', "", html)  # the demo is not to be installed as the app
    # Speech goes to the browser's maker in some browsers, and nothing may leave the demo.
    swap('<meta charset="UTF-8" />', '<meta charset="UTF-8" />\n  <script src="inside.js"></script>\n  '
         "<style>#as-mic { display: none; }</style>")
    swap("location.reload()", "parent.INVESTAPP_DEMO.page(location.hash)")
    swap('<input id="trade-pw" type="password"', f'<input id="trade-pw" type="text" placeholder="In this demo it is: {PASSWORD}"')
    return html


async def ask(method: str, url: str, body: bytes = b"", kind: str = "", app=None) -> tuple[int, dict[str, str], bytes]:
    """(status, headers, body) of the app's answer."""
    path, _, query = url.partition("?")
    body = body.to_bytes() if hasattr(body, "to_bytes") else body  # from JavaScript
    if refused := _refusal(method, path, body):
        return 403, {"content-type": "application/json"}, json.dumps({"detail": refused}).encode()
    status, headers, parts, heard = 0, {}, [], False

    async def receive() -> dict:
        nonlocal heard
        if heard:  # the app listens for a visitor who leaves; this one stays
            await asyncio.Future()
        heard = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
            headers.update((k.decode().lower(), v.decode("latin-1")) for k, v in message["headers"])
        elif message["type"] == "http.response.body":
            parts.append(message.get("body", b""))

    await (app or _app)({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": unquote(path), "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
        "headers": [(b"host", b"localhost"), (b"content-type", kind.encode()), (b"content-length", str(len(body)).encode())],
        "client": ("127.0.0.1", 1), "server": ("localhost", 80), "state": {},
    }, receive, send)
    headers.pop("content-length", None)
    answer = b"".join(parts)
    if path == "/" and status == 200:
        answer = _page(answer.decode()).encode()
    if path == "/api/assistant/message" and status == 200:
        reply = json.loads(answer)
        if reply["text"].startswith("I didn't understand"):
            reply["text"] = ("Without an AI I only read short requests like these. InvestApp can use one, such as Claude or a "
                             "model on your own computer, and then answers open questions too. This demo has none.")
            answer = json.dumps(reply).encode()
    if path == "/api/news/" and status == 200:  # no real source may stand under an invented headline
        news = json.loads(answer)
        for item in (i for c in news["categories"] for i in c["items"]):
            item["source"] = "invented"
        answer = json.dumps(news).encode()
    return status, headers, answer
