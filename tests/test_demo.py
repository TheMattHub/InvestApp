"""The online demo (scripts/build_demo.py): built from the app as it is now, in a process of its own."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src/investapp/templates"


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo") / "site"
    env = {**os.environ, "PYTHONUTF8": "1", "INVESTAPP_ANTHROPIC_API_KEY": "sk-from-this-computer",
           "INVESTAPP_AUTH_USERNAME": "owner-of-this-computer", "INVESTAPP_AUTH_PASSWORD": "pass-of-this-computer"}
    done = subprocess.run([sys.executable, str(ROOT / "scripts/build_demo.py"), "--quick", "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", timeout=300, env=env)
    assert done.returncode == 0, done.stderr[-3000:]
    return out


def _read(demo: Path, name: str):
    return json.loads((demo / "data" / f"{name}.json").read_text(encoding="utf-8"))


def test_every_address_the_page_loads_is_answered(demo):
    script = "".join(p.read_text(encoding="utf-8") for p in TEMPLATES.glob("_script*.html"))
    loaded = set(re.findall(r"""fetch\('(/api/[^'?]*)'\)""", script)) - {"/api/data/git-backups"}  # needs a GitHub token
    assert len(loaded) > 10
    reads = _read(demo, "reads")
    assert not loaded - set(reads), "add these to READS in scripts/build_demo.py"
    assert {url for url, a in reads.items() if a["status"] != 200} == set()


def test_nothing_of_this_computer_gets_in(demo):
    for file in demo.rglob("*"):
        if file.suffix in (".json", ".html"):
            text = file.read_text(encoding="utf-8")
            assert "of-this-computer" not in text and "sk-from-this-computer" not in text, file
            assert str(Path.home()) not in text and str(ROOT) not in text, file


def test_the_page_works_from_any_folder(demo):
    page = (demo / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"""(src|href)=["']/static/|url\(["']?/static/""", page)
    assert page.index("demo.js") < page.index("window.fetch")  # before the app's script takes fetch
    for name in re.findall(r"""(?:src|href)=["'](static/[^"'?#]+|demo\.\w+)""", page):
        assert (demo / name).is_file(), name
    assert "Source code" in page and (demo / "LICENSE").is_file()


def test_a_change_brings_its_own_answers_and_pages(demo):
    actions = _read(demo, "actions")
    change = actions["talk"]["watch apple"]["change_set"]
    entry = actions["sets"][str(change["set_id"])]
    assert (entry["apply"]["status"], entry["undo"]["status"]) == ("applied", "undone")
    state = _read(demo, f"states/{entry['state']}")
    assert "AAPL.US" in state["pages"]["page-watchlist"]
    assert not actions["import"]["reply"]["left_out"]
    assert actions["orders"]
    for order in actions["orders"].values():
        assert set(order) == {"approve", "decline"}


def test_charts_end_at_the_shown_price(demo):
    assets = {a["symbol"]: a for a in _read(demo, "assets")}
    where = _read(demo, "price-files")
    for symbol in ("VWCE.DE", "MSFT.US", "ULVR.L"):
        part = _read(demo, f"prices/{where[symbol]}")
        assert len(part["days"]) == len(part["closes"][symbol])
        assert part["closes"][symbol][-1] == pytest.approx(assets[symbol]["latest_price"], rel=1e-3)
