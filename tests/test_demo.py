"""The online demo (scripts/build_demo.py): built from the app as it is now, in a process of its own.

The demo's Python for the browser is not downloaded here. `engine.py`, which runs the app in it, is plain
Python too, so it is tried with this one: packed, unpacked and asked as the browser does.
"""

import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# What a visitor does, in a process of its own. Prints one JSON line.
_VISIT = """
import asyncio, json, sys
from urllib.parse import urlencode
folder = sys.argv[1]
sys.path[:0] = [folder + "/src", folder]
import engine
engine.start(folder)

def ask(method, url, body=None, form=None):
    sent = urlencode(form, doseq=True).encode() if form else json.dumps(body).encode() if body is not None else b""
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    status, headers, answer = asyncio.run(engine.ask(method, url, sent, kind))
    engine.settle()
    return {"status": status, "to": headers.get("location"),
            "body": json.loads(answer) if answer and headers.get("content-type") == "application/json" else len(answer)}

def top():
    from investapp.storage import AppRepository
    return [r.candidate.symbol for r in AppRepository().get_latest_snapshot().recommendations[:5]]

out = {"top": top(), "summary": ask("GET", "/api/portfolio/summary")}
out["bought"] = ask("POST", "/api/transactions/", [{"symbol": "NVDA.US", "kind": "buy", "traded_at": "2026-11-02",
                    "quantity": 3, "price": 170, "currency": "USD", "name": "NVIDIA"}])
out["after"] = ask("GET", "/api/portfolio/summary")
out["careful"] = ask("POST", "/dashboard/profile", form={"display_name": "Alex", "age_range": "35-44", "country": "Germany",
                     "base_currency": "EUR", "risk_tolerance": "conservative", "investment_horizon": "long"})
out["top_careful"] = top()
out["unknown"] = ask("POST", "/api/assistant/message", {"text": "how do you do", "conversation": "x"})
out["said"] = ask("POST", "/api/assistant/message", {"text": "I bought 5 MSFT yesterday at 480", "conversation": "x"})
out["without_password"] = ask("POST", "/api/trading/controls", {"changes": {"level": 4}})
out["with_password"] = ask("POST", "/api/trading/controls", {"changes": {"level": 4}, "password": engine.PASSWORD})
out["key"] = ask("POST", "/api/config/", {"anthropic_api_key": "sk-of-a-visitor"})
out["connection"] = ask("POST", "/api/connection", {"accepted": True})
out["chart"] = ask("GET", "/api/prices/RACE.MI?horizon=max")
out["hours"] = ask("GET", "/api/prices/RACE.MI?horizon=1d")
out["checks"] = [ask("GET", f"/api/companies/{s}/checks") for s in ("RACE.MI", "JPM.US", "VWCE.DE")]
out["copy"] = ask("GET", "/api/data/full-copy")
out["news"] = ask("GET", "/api/news/")
engine.add_wide_list(open(sys.argv[2], "rb").read())
out["found"] = ask("GET", "/api/universe/search?q=IT0003121677&verified_only=false")
out["online"] = ask("GET", "/api/universe/search?q=zzzqqq&verified_only=false&online=true")
out["opened"] = ask("POST", "/api/universe/viewed/CE.MI")
out["opened_chart"] = ask("GET", "/api/prices/CE.MI?horizon=1a")
out["opened_bank"] = ask("GET", "/api/companies/CE.MI/checks")
bonds = ask("GET", "/api/universe/search?q=btp&verified_only=false")["body"]["results"]
bond = next(b["symbol"] for b in bonds if b["symbol"] == b["isin"])
out["bond_price"] = ask("PUT", "/api/prices/" + bond, {"price": 101.5})
print("\\n" + json.dumps(out))
"""


def _run(*command: str, **settings: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("INVESTAPP_")} | {"PYTHONUTF8": "1"} | settings
    done = subprocess.run([sys.executable, *command], capture_output=True, text=True, encoding="utf-8", timeout=300, env=env)
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo") / "site"
    _run(str(ROOT / "scripts/build_demo.py"), "--without-python", "--out", str(out),
         INVESTAPP_ANTHROPIC_API_KEY="sk-from-this-computer", INVESTAPP_AUTH_USERNAME="owner-of-this-computer",
         INVESTAPP_AUTH_PASSWORD="pass-of-this-computer")
    return out


@pytest.fixture(scope="module")
def visit(demo, tmp_path_factory) -> dict:
    folder = tmp_path_factory.mktemp("browser")
    with zipfile.ZipFile(demo / "engine/app.zip") as packed:
        packed.extractall(folder)
    return json.loads(_run("-c", _VISIT, str(folder), str(demo / "engine/listings.bin")).strip().splitlines()[-1])


def test_the_first_answers_are_recorded(demo):
    answers = json.loads((demo / "answers.json").read_text(encoding="utf-8"))["answers"]
    assert len(answers) > 20
    assert {url for url, a in answers.items() if a["status"] != 200} == set()


def test_nothing_of_this_computer_gets_in(demo):
    texts = {f.name: f.read_bytes() for f in demo.rglob("*") if f.suffix in (".json", ".html", ".js", ".txt")}
    with zipfile.ZipFile(demo / "engine/app.zip") as packed:
        texts |= {name: packed.read(name) for name in packed.namelist()}
    assert {"page.html", "answers.json", "start.db", "prices.json"} <= set(texts)
    for name, text in texts.items():
        for private in ("of-this-computer", "sk-from-this-computer", str(Path.home()), str(ROOT)):
            assert private.encode() not in text, name


def test_the_page_works_from_any_folder(demo):
    page = (demo / "page.html").read_text(encoding="utf-8")
    assert not re.search(r"""["'(]/static/""", page)
    assert "location.reload" not in page
    assert page.index("inside.js") < page.index("window.fetch")  # before the app's script takes fetch
    shell = (demo / "index.html").read_text(encoding="utf-8")
    assert "@SOURCE@" not in shell
    for name in re.findall(r"""(?:src|href)=["']((?!https?:|#|/|data:|\$)[^"'?#{}]+\.\w+)""", page + shell):
        assert (demo / name).is_file(), name
    assert "Source code" in page and (demo / "LICENSE").is_file()


def test_the_folder_explains_itself(demo):
    for name in ("README.txt", "index.html"):
        text = (demo / name).read_text(encoding="utf-8")
        assert "not the app" in text and "InvestApp#install" in text, name


def test_a_visitor_changes_things_for_real(visit):
    assert visit["summary"]["status"] == 200 and visit["bought"]["status"] == 201
    before, after = visit["summary"]["body"], visit["after"]["body"]
    assert after["holdings_count"] == before["holdings_count"] + 1
    assert after["total_current_value"] > before["total_current_value"]
    assert visit["careful"]["status"] == 303 and visit["careful"]["to"].startswith("/?message=")
    assert visit["top_careful"] != visit["top"]
    assert visit["said"]["body"]["change_set"] and "This demo has none" in visit["unknown"]["body"]["text"]


def test_the_trading_password_works(visit):
    assert (visit["without_password"]["status"], visit["with_password"]["status"]) == (403, 200)


def test_what_needs_the_outside_is_refused_with_a_reason(visit):
    for name in ("key", "connection"):
        assert visit[name]["status"] == 403 and "own computer" in visit[name]["body"]["detail"]
    assert {i["source"] for c in visit["news"]["body"]["categories"] for i in c["items"]} == {"invented"}


def test_charts_and_downloads_answer(visit):
    assert len(visit["chart"]["body"]["points"]) > 1000
    assert len(visit["hours"]["body"]["points"]) == 9
    assert visit["copy"]["status"] == 200 and visit["copy"]["body"] > 100_000


def test_company_checks_run_on_invented_statements(visit):
    company, bank, fund = [c["body"] for c in visit["checks"]]
    assert company["status"] == "ok" and company["earnings"]["points"] and company["growth"]["assumed_pct"] is not None
    assert (bank["status"], fund["status"]) == ("not_suited", "not_a_company")


def test_the_wide_list_is_searched_and_gets_invented_prices(visit):
    assert "CE.MI" in [r["symbol"] for r in visit["found"]["body"]["results"]]
    assert visit["online"]["status"] == 200 and visit["online"]["body"]["online_failed"]
    assert visit["opened"]["status"] == 200 and len(visit["opened_chart"]["body"]["points"]) > 200
    assert visit["opened_bank"]["body"]["status"] == "not_suited"  # its invented statements are a bank's
    assert visit["bond_price"]["status"] == 204, visit["bond_price"]


def test_packed_prices_come_back_exactly():
    code = """
import json, sys
sys.path.insert(0, sys.argv[1])
import engine
rows = [("A", "2026-01-01", 10.0, "EUR"), ("A", "2026-01-02", 10.25, "EUR"), ("A", "2026-01-05", 9.8, "EUR"),
        ("B", "2026-01-02", 41234.0, "JPY"), ("B", "2026-01-05", 0.00123, "JPY")]
back = list(engine.unpack_prices(engine.pack_prices(rows)))
assert [(r["symbol"], r["recorded_at"], r["price"], r["price_currency"]) for r in back] == rows
assert back[0]["change_percent"] is None and round(back[1]["change_percent"], 6) == 2.5
"""
    _run("-c", code, str(ROOT / "scripts/demo"))


def test_the_browser_gets_every_package_the_app_needs():
    listed = {line.split("==")[0] for line in (ROOT / "scripts/demo/packages.txt").read_text().splitlines() if "==" in line}
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    needed = set(re.findall(r'^    "([\w-]+)', project[project.index("dependencies = ["):project.index("\n]")], re.M))
    assert needed - {"uvicorn"} <= listed  # no server runs in a browser
