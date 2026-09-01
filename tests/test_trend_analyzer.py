"""Unit tests for TrendAnalyzer — signal computation from price history."""
from datetime import date, timedelta
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import TradingStyle, TrendSignal
from investapp.services.trend import TrendAnalyzer
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "trend.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _seed_prices(repo: AppRepository, symbol: str, prices: list[float]) -> None:
    """Insert one snapshot per day starting from N days ago."""
    n = len(prices)
    for i, price in enumerate(prices):
        day = (date.today() - timedelta(days=n - 1 - i)).isoformat()
        recorded_at = f"{day}T12:00:{i:02d}+00:00"
        from investapp.storage import get_connection
        with get_connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO asset_price_snapshots
                    (symbol, recorded_at, price, price_currency, change_percent, data_source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (symbol, recorded_at, price, "EUR", None, "test"),
            )


def test_analyze_with_zero_snapshots_returns_neutral(repo: AppRepository) -> None:
    analyzer = TrendAnalyzer()
    ctx = analyzer.analyze("GHOST", repo)
    assert ctx.signal == TrendSignal.neutral
    assert ctx.days_of_data == 0
    assert "Insufficient" in ctx.signal_reason


@pytest.mark.parametrize(
    "position_pct, expected_label",
    [
        (0.10, "near_low"),
        (0.35, "below_mid"),
        (0.50, "mid_range"),
        (0.65, "above_mid"),
        (0.90, "near_high"),
    ],
)
def test_position_label(position_pct: float, expected_label: str) -> None:
    assert TrendAnalyzer._position_label(position_pct) == expected_label


@pytest.mark.parametrize(
    "prices, expected_signals",
    [
        # Falling-then-recovering: near low in uptrend — buy_now or watch_wait or neutral.
        ([100.0, 98.0, 97.0, 96.0, 95.0, 96.0, 97.0, 98.0],
         {TrendSignal.buy_now, TrendSignal.watch_wait, TrendSignal.neutral}),
        # Strong uptrend near high — watch_wait.
        ([80.0, 82.0, 85.0, 88.0, 91.0, 94.0, 97.0, 100.0],
         {TrendSignal.watch_wait}),
    ],
)
def test_active_trader_signals(
    repo: AppRepository,
    prices: list[float],
    expected_signals: set[TrendSignal],
) -> None:
    _seed_prices(repo, "TST", prices)
    ctx = TrendAnalyzer().analyze("TST", repo, trading_style=TradingStyle.active_trader)
    assert ctx.signal in expected_signals
    if expected_signals == {TrendSignal.watch_wait}:
        assert ctx.position_in_cycle is not None and ctx.position_in_cycle > 0.75


def test_long_term_investor_near_high_is_neutral(repo: AppRepository) -> None:
    prices = [80.0, 82.0, 85.0, 88.0, 91.0, 94.0, 97.0, 100.0]
    _seed_prices(repo, "TST3", prices)
    ctx = TrendAnalyzer().analyze("TST3", repo, trading_style=TradingStyle.long_term_investor)
    assert ctx.signal == TrendSignal.neutral


def test_long_term_investor_near_low_sideways_is_buy(repo: AppRepository) -> None:
    prices = [100.0, 98.0, 97.0, 96.0, 97.0, 97.5, 97.0, 96.5]
    _seed_prices(repo, "TST4", prices)
    ctx = TrendAnalyzer().analyze("TST4", repo, trading_style=TradingStyle.long_term_investor)
    assert ctx.signal == TrendSignal.buy_now


def test_analyze_all_returns_keyed_by_uppercase_and_handles_multiple(repo: AppRepository) -> None:
    _seed_prices(repo, "vwce", [100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    _seed_prices(repo, "B", [200.0] * 6)
    result = TrendAnalyzer().analyze_all(["vwce", "B"], repo)
    assert set(result.keys()) == {"VWCE", "B"}
    assert result["VWCE"].symbol == "vwce"


def test_trend_detection_and_volatility(repo: AppRepository) -> None:
    _seed_prices(repo, "UP", [90.0, 92.0, 94.0, 96.0, 98.0, 100.0])
    assert TrendAnalyzer().analyze("UP", repo).trend == "uptrend"

    _seed_prices(repo, "DOWN", [100.0, 98.0, 96.0, 94.0, 92.0, 90.0])
    assert TrendAnalyzer().analyze("DOWN", repo).trend == "downtrend"

    _seed_prices(repo, "VOL", [100.0, 105.0, 95.0, 110.0, 90.0, 100.0])
    vol_ctx = TrendAnalyzer().analyze("VOL", repo)
    assert vol_ctx.volatility_pct is not None and vol_ctx.volatility_pct > 0


def test_flat_prices_no_division_error(repo: AppRepository) -> None:
    _seed_prices(repo, "FLAT", [100.0] * 8)
    ctx = TrendAnalyzer().analyze("FLAT", repo)
    assert ctx.position_in_cycle == 0.5
    assert ctx.trend == "sideways"
