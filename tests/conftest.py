import os
import tempfile
import threading

import pytest
from investapp.config import get_settings

# Nothing in a test may reach the app's own database, whatever path it forgot to set.
_FALLBACK_DIR = tempfile.TemporaryDirectory(prefix="investapp-tests-", ignore_cleanup_errors=True)
os.environ["INVESTAPP_DATABASE_PATH"] = os.path.join(_FALLBACK_DIR.name, "investapp.db")

_BACKGROUND = ("startup-cycle", "split-check", "industries", "practice-start")


@pytest.fixture(autouse=True)
def reset_settings_cache():
    """Clear the settings LRU cache before and after every test so monkeypatched
    env vars are always picked up cleanly by get_settings()."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def reset_catalog_caches():
    """Clear all lru_cache caches that are backed by the catalog or universe.

    Without this, a test that seeds the DB would pollute the in-memory cache
    seen by subsequent tests that expect a fresh (empty) catalog.
    """
    import investapp.catalog as _catalog
    import investapp.services.portfolio as _portfolio
    import investapp.services.isin_lookup as _isin
    import investapp.services.universe_loader as _ul

    _catalog._load_catalog_cached.cache_clear()
    _catalog._load_active_cached.cache_clear()
    _catalog._load_symbol_index_cached.cache_clear()
    _portfolio._catalog_index.cache_clear()
    _portfolio._catalog_by_symbol.cache_clear()
    _isin._catalog_by_isin.cache_clear()
    _ul.UniverseLoader._cache = None
    _ul.UniverseLoader._cache_signature = None

    yield

    _catalog._load_catalog_cached.cache_clear()
    _catalog._load_active_cached.cache_clear()
    _catalog._load_symbol_index_cached.cache_clear()
    _portfolio._catalog_index.cache_clear()
    _portfolio._catalog_by_symbol.cache_clear()
    _isin._catalog_by_isin.cache_clear()
    _ul.UniverseLoader._cache = None
    _ul.UniverseLoader._cache_signature = None


class _NoHistory:
    def fetch_historical_prices(self, *args, **kwargs) -> list[dict]:
        return []

    def fetch_intraday_prices(self, *args, **kwargs) -> list[dict]:
        return []


@pytest.fixture(autouse=True)
def _fast_test_defaults(request, monkeypatch):
    """Speed-up defaults applied to every non-integration test.

    The slow integration tests previously hit the real internet through three
    paths: the live quote provider stack (Yahoo + Stooq + Twelve Data), the
    FRED/ECB macro fetch, and the post-cycle Yahoo historical backfill thread.
    With these three doors closed, the full suite drops from ~9 min to seconds.

    Tests marked @pytest.mark.integration skip ALL stubs so they exercise the
    real upstream APIs (and validate that those contracts still hold). Those
    tests are excluded from the default `pytest` invocation via addopts in
    pyproject.toml — run them explicitly with `pytest -m integration`.

    Tests that exercise the stubbed paths intentionally (e.g. HistoryBackfillService
    unit tests, prices_endpoint backfill tests) override what they need via
    their own monkeypatch — pytest-local monkeypatch takes precedence.
    """
    if request.node.get_closest_marker("integration"):
        yield
        return

    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    monkeypatch.setenv("INVESTAPP_BACKFILL_ENABLED", "0")
    monkeypatch.setenv("INVESTAPP_FUNDAMENTALS_ENABLED", "0")
    from investapp.services import fx as _fx
    from investapp.services import macro as _macro
    from investapp.services import news as _news
    monkeypatch.setattr(_macro.MacroService, "get_context", lambda self: [])
    monkeypatch.setattr(_news.NewsService, "fetch_all", lambda self, symbols: [])
    monkeypatch.setattr(_fx.FxService, "_fetch_rates", lambda self, pairs: {})
    monkeypatch.setattr(_fx.FxService, "_fetch_history", lambda self, pair, start, end: [])
    monkeypatch.setattr(_fx, "_last_failed_at", None)  # a failed fetch in one test must not leak
    from investapp.services import yahoo_health as _yahoo_health
    from investapp.services.providers import YahooBatchedQuoteProvider as _Batched
    _yahoo_health.reset()  # a refusal in one test must not pause the next
    _Batched._fallback_cache.clear()
    # Saving a holding fetches its first price: no network, and no cooldown left from another test.
    from investapp.routers import prices as _prices
    monkeypatch.setattr(_prices, "_yahoo", _NoHistory())
    _prices._BACKFILL_COOLDOWN.clear()
    from investapp.services import portfolio as _portfolio_svc
    monkeypatch.setattr(_portfolio_svc, "backfill_entry_fx", lambda *a, **k: 0)
    from investapp.services import share_splits as _splits
    monkeypatch.setattr(_splits, "_fetch_splits", lambda symbol, start: {})
    monkeypatch.setattr(_splits, "_fetch_prices", lambda symbol, start, end: [])
    from investapp.services import exclusions as _exclusions
    monkeypatch.setattr(_exclusions, "_fetch_industry", lambda symbol: "")
    _exclusions._industries.cache_clear()
    # The weekly/monthly AI jobs must never fire from a test (it would build a real AiClient).
    from investapp.services.analysis import runner as _runner
    monkeypatch.setattr(_runner, "run_weekly_job", lambda *a, **k: None)
    monkeypatch.setattr(_runner, "collect_ai_batches", lambda *a, **k: 0)
    from investapp.services import ai_prices as _ai_prices
    monkeypatch.setattr(_ai_prices, "PRICES_URL", "http://127.0.0.1:9/prices")  # a missed stub fails at once
    from investapp.services import portfolio_assessment as _assessment
    monkeypatch.setattr(_assessment, "run_monthly_job", lambda *a, **k: None)
    from investapp.services.analysis import scorecard as _scorecard
    monkeypatch.setattr(_scorecard, "run_settlement_job", lambda *a, **k: None)
    from investapp.services.trading import controls as _trading_controls
    from investapp.services.trading import engine as _trading_engine
    from investapp.services.trading import practice as _practice
    monkeypatch.setattr(_trading_engine, "run_trading_check", lambda: None)
    monkeypatch.setattr(_practice, "run_value_job", lambda: None)
    _trading_controls._attempts.clear("trading")

    yield
    # Work left in the background would go on without these stubs, and could make the next test read
    # this one's settings, and so its database.
    for thread in threading.enumerate():
        if thread.name in _BACKGROUND:
            thread.join(timeout=30)
