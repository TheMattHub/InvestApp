"""Portfolio value over time, and the watchlist rows that sit beside it (redesign, 2026-12)."""

from datetime import date, timedelta
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import AssetPriceSnapshot
from investapp.services.discovery import DiscoveryService
from investapp.services.macro import MacroService
from investapp.services.portfolio import PortfolioService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository


_real_get_context = MacroService.get_context  # conftest replaces it in every test


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()
    yield TestClient(create_app())
    get_settings.cache_clear()


def _add(client: TestClient, symbol: str, quantity: float | None = None, **extra) -> int:
    body = {"symbol": symbol, "name": symbol, "price_currency": "EUR", "quantity": quantity, **extra}
    return client.post("/api/watchlist/", json=body).status_code


def _closes(symbol: str, prices: dict[str, float]) -> list[AssetPriceSnapshot]:
    return [AssetPriceSnapshot(snapshot_id=0, symbol=symbol, price=p, price_currency="EUR",
                               data_source="test", recorded_at=f"{day}T00:00:00+00:00")
            for day, p in prices.items()]


def _history(prices: dict[str, dict[str, float]]):
    return PortfolioService().get_value_history(
        DEFAULT_PROFILE_ID, AppRepository(), lambda s: _closes(s, prices.get(s, {})))


def test_value_history_sums_holdings_and_carries_a_missing_day_forward(client) -> None:
    assert _add(client, "AAA", 2, entry_price=10) == 201
    assert _add(client, "BBB", 1, entry_price=10) == 201
    h = _history({"AAA": {"2026-01-05": 10, "2026-01-06": 11, "2026-01-07": 12},
                  "BBB": {"2026-01-05": 100, "2026-01-07": 90}})
    assert [(p.date, p.value) for p in h.points] == [
        ("2026-01-05", 120), ("2026-01-06", 122), ("2026-01-07", 114)]
    assert h.missing_symbols == []


def test_value_history_skips_a_one_day_data_error_but_keeps_real_moves(client) -> None:
    assert _add(client, "AAA", 1, entry_price=10) == 201
    assert _add(client, "BBB", 1, entry_price=10) == 201
    h = _history({"AAA": {"2026-01-05": 100, "2026-01-06": 129, "2026-01-07": 101},
                  "BBB": {"2026-01-05": 50, "2026-01-06": 40, "2026-01-07": 41}})
    assert [p.value for p in h.points] == [150, 140, 142]


def test_macro_outage_keeps_the_last_known_figures(monkeypatch) -> None:
    service = MacroService()
    monkeypatch.setattr(MacroService, "_cache", None)
    monkeypatch.setattr(service._ecb, "fetch", list)
    monkeypatch.setattr(service._fred, "fetch", lambda: ["rate"])
    assert _real_get_context(service) == ["rate"]
    MacroService._cache.fetched_at = 0  # stale
    monkeypatch.setattr(service._fred, "fetch", list)
    assert _real_get_context(service) == ["rate"]


def test_value_history_leaves_out_and_names_holdings_with_too_little_history(client) -> None:
    for s in ("OLD", "NEW", "NONE"):
        assert _add(client, s, 1, entry_price=10) == 201
    first = date(2026, 1, 1)
    old = {(first + timedelta(days=i)).isoformat(): 50.0 for i in range(100)}
    new = {d: 10.0 for d in list(old)[-5:]}
    h = _history({"OLD": old, "NEW": new})
    assert len(h.points) == 100 and {p.value for p in h.points} == {50.0}
    assert sorted(h.missing_symbols) == ["NEW", "NONE"]


def test_history_endpoint_without_holdings_and_with_a_bad_horizon(client) -> None:
    body = client.get("/api/portfolio/history").json()
    assert body["points"] == [] and body["missing_symbols"] == []
    assert client.get("/api/portfolio/history?horizon=2w").status_code == 422


def test_buying_a_watched_asset_makes_it_a_holding(client) -> None:
    assert _add(client, "AAA", entry_price=99) == 201
    # The price noted while watching is not what was paid.
    assert _add(client, "AAA", 3, entry_price=20) == 201
    holding = client.get("/api/portfolio/summary").json()["holdings"][0]
    assert (holding["symbol"], holding["quantity"], holding["entry_price"]) == ("AAA", 3, 20)
    assert _add(client, "AAA", 1) == 409  # owned already
    assert _add(client, "AAA") == 409


def test_watchlist_page_lists_only_what_is_not_owned(client) -> None:
    _add(client, "WATCHED")
    _add(client, "OWNED", 1, entry_price=5)
    page = client.get("/").text.split('<section id="page-watchlist"')[1].split("</section>")[0]
    assert 'data-symbol="WATCHED"' in page and 'data-symbol="OWNED"' not in page
    assert "The 1 you own is in your" in page


def test_page_load_uses_stored_prices_and_never_waits_for_quotes_or_macro(client, monkeypatch) -> None:
    seen = {}
    real = DiscoveryService.get_summary

    def spy(self, *args, **kwargs):
        seen.update(kwargs)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(DiscoveryService, "get_summary", spy)
    monkeypatch.setattr(MacroService, "latest", lambda self: seen.setdefault("macro", []))
    assert client.get("/").status_code == 200
    assert seen["live_tiers"] == set() and seen["repo"] is not None and "macro" in seen


def test_an_old_stored_move_is_not_shown_as_todays(client) -> None:
    repo = AppRepository()
    day = lambda n: (date.today() - timedelta(days=n)).isoformat()  # noqa: E731
    repo.bulk_save_price_snapshots([
        {"symbol": s, "recorded_at": day(n), "price": 10.0, "price_currency": "EUR",
         "change_percent": 9.0, "data_source": "test"} for s, n in (("VWCE.DE", 0), ("SXR8.DE", 9))])
    summary = DiscoveryService().get_summary(repo=repo, live_tiers=set())
    moves = {c.symbol: (c.latest_price, c.price_change_percent) for c in summary.candidates}
    known = {s: moves[s] for s in ("VWCE.DE", "SXR8.DE") if s in moves}
    assert known, "neither sample asset is in the universe"
    assert known.get("VWCE.DE", (10.0, 9.0)) == (10.0, 9.0)
    assert known.get("SXR8.DE", (10.0, None)) == (10.0, None)


class _Balanced(HTMLParser):
    void = {"meta", "link", "br", "hr", "input", "img", "circle", "use", "path", "rect", "line", "ellipse",
            "polyline", "polygon"}

    def __init__(self) -> None:
        super().__init__()
        self.open: list[str] = []
        self.ids: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.ids += [v for k, v in attrs if k == "id"]
        if tag not in self.void:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag not in self.void:
            assert self.open.pop() == tag, f"</{tag}> closes the wrong element at {self.getpos()}"


def test_page_markup_is_balanced_and_ids_are_unique(client) -> None:
    """The page is assembled from partials: a stray </div> in one would swallow the next."""
    parser = _Balanced()
    parser.feed(client.get("/").text)
    assert parser.open == []
    assert len(parser.ids) == len(set(parser.ids))


def test_profile_tabs_and_their_panes_share_one_container(client) -> None:
    """The tab script looks for the panes inside [data-form-tabs]."""
    page = client.get("/").text
    form = page.split('id="page-profile"')[1].split("data-form-tabs>")[1].split("</form>")[0]
    assert form.count('class="form-tab-pane') == 4 and form.count("data-form-tab=") == 4
