from datetime import date, timedelta
from statistics import mean

from investapp.models import AssetPriceSnapshot, TradingStyle, TrendContext, TrendSignal
from investapp.storage import AppRepository


class TrendAnalyzer:
    """Compute medium-term trend and value-cycle context from accumulated price snapshots."""

    def analyze(
        self,
        symbol: str,
        repo: AppRepository,
        days: int = 20,
        trading_style: TradingStyle | None = None,
    ) -> TrendContext:
        today = date.today()
        start = (today - timedelta(days=days)).isoformat()
        end = today.isoformat()

        snapshots = repo.get_price_history(symbol, start, end)
        return self._analyze_from_snapshots(symbol, snapshots, days, trading_style)

    def analyze_all(
        self,
        symbols: list[str],
        repo: AppRepository,
        days: int = 20,
        trading_style: TradingStyle | None = None,
    ) -> dict[str, TrendContext]:
        """Bulk variant: one DB query for all symbols, then in-memory per-symbol analytics."""
        if not symbols:
            return {}
        today = date.today()
        start = (today - timedelta(days=days)).isoformat()
        end = today.isoformat()

        bulk = repo.get_price_history_bulk(symbols, start, end)
        out: dict[str, TrendContext] = {}
        for sym in symbols:
            snapshots = bulk.get(sym, [])
            out[sym.upper()] = self._analyze_from_snapshots(sym, snapshots, days, trading_style)
        return out

    def _analyze_from_snapshots(
        self,
        symbol: str,
        snapshots: list[AssetPriceSnapshot],
        days: int,
        trading_style: TradingStyle | None,
    ) -> TrendContext:
        n = len(snapshots)

        if n < 5:
            return TrendContext(
                symbol=symbol,
                days_of_data=n,
                signal=TrendSignal.neutral,
                signal_reason=(
                    "Insufficient price history — trend signal will improve as daily data accumulates."
                    if n == 0
                    else f"Only {n} day(s) of price history — need at least 5 for a reliable signal."
                ),
            )

        prices = [s.price for s in snapshots]  # already sorted ASC by recorded_at
        current = prices[-1]

        # Position in cycle: where is the current price within the N-day range?
        low_n  = min(prices)
        high_n = max(prices)
        price_range = high_n - low_n
        if price_range == 0:
            position = 0.5
        else:
            position = (current - low_n) / price_range

        position_label = self._position_label(position)

        # Trend direction via moving-average crossover.
        ma5 = mean(prices[-5:])
        ma_long = mean(prices)
        if ma5 > ma_long * 1.01:
            trend = "uptrend"
        elif ma5 < ma_long * 0.99:
            trend = "downtrend"
        else:
            trend = "sideways"

        # Short momentum: 5-day price change.
        short_momentum: float | None = None
        if n >= 6 and prices[-6] != 0:
            short_momentum = (prices[-1] - prices[-6]) / prices[-6] * 100

        # Volatility: coefficient of variation (std_dev / mean * 100).
        mean_price = mean(prices)
        std_dev = (sum((p - mean_price) ** 2 for p in prices) / n) ** 0.5
        volatility_pct = round((std_dev / mean_price * 100), 2) if mean_price else None

        signal, signal_reason = self._compute_signal(position, trend, n, trading_style)

        return TrendContext(
            symbol=symbol,
            days_of_data=n,
            position_in_cycle=round(position, 4),
            position_label=position_label,
            trend=trend,
            short_momentum=round(short_momentum, 2) if short_momentum is not None else None,
            volatility_pct=volatility_pct,
            signal=signal,
            signal_reason=signal_reason,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _position_label(pos: float) -> str:
        if pos < 0.25:
            return "near_low"
        if pos < 0.45:
            return "below_mid"
        if pos < 0.55:
            return "mid_range"
        if pos < 0.75:
            return "above_mid"
        return "near_high"

    @staticmethod
    def _compute_signal(
        pos: float,
        trend: str,
        days_of_data: int,
        trading_style: TradingStyle | None = None,
    ) -> tuple[TrendSignal, str]:
        near_low  = pos < 0.30
        near_high = pos > 0.75

        if trading_style == TradingStyle.long_term_investor:
            # Long-term: entry timing at 20-day high is noise — skip near_high penalty.
            # Focus instead on structural downtrend health.
            if near_low and trend != "downtrend":
                return (
                    TrendSignal.buy_now,
                    f"Price near its {days_of_data}-day low ({pos:.0%} of range) "
                    f"— potentially good accumulation point for a long-term position.",
                )
            if near_low and trend == "downtrend":
                return (
                    TrendSignal.neutral,
                    f"Price near its {days_of_data}-day low ({pos:.0%} of range) "
                    f"but still falling — accumulate with caution via PAC rather than lump sum.",
                )
            if trend == "downtrend" and pos > 0.40:
                return (
                    TrendSignal.watch_wait,
                    f"Sustained downtrend not near a cycle low ({pos:.0%} of {days_of_data}-day range) "
                    f"— may signal structural weakness. Consider waiting for trend reversal before committing capital.",
                )
            if near_high:
                return (
                    TrendSignal.neutral,
                    f"Near recent high ({pos:.0%} of {days_of_data}-day range) — over a long horizon "
                    f"entry timing has minimal impact. Consider PAC to smooth cost basis.",
                )
            return (
                TrendSignal.neutral,
                f"No strong structural signal from {days_of_data}-day price history "
                f"(cycle position {pos:.0%}, trend: {trend}).",
            )

        # Active trader (default): precise cycle-timing signals.
        if near_low and trend != "downtrend":
            return (
                TrendSignal.buy_now,
                f"Price near its {days_of_data}-day low ({pos:.0%} of range) "
                f"and not in a confirmed downtrend — potentially attractive entry.",
            )
        if near_low and trend == "downtrend":
            if pos < 0.15:
                return (
                    TrendSignal.watch_wait,
                    f"Price near its {days_of_data}-day low ({pos:.0%} of range) "
                    f"but still in a confirmed downtrend — possible falling knife. "
                    f"Wait for reversal confirmation before entering.",
                )
            return (
                TrendSignal.watch_wait,
                f"Price near its {days_of_data}-day low ({pos:.0%} of range) "
                f"but still in a downtrend — wait for stabilisation before entering.",
            )
        if near_high:
            if pos > 0.80 and trend == "uptrend":
                return (
                    TrendSignal.watch_wait,
                    f"Price near its {days_of_data}-day high ({pos:.0%} of range) "
                    f"in an extended uptrend — elevated reversal risk. Patience may yield a better entry.",
                )
            extra = " The uptrend is extended, raising short-term reversal risk." if trend == "uptrend" else ""
            return (
                TrendSignal.watch_wait,
                f"Price near its {days_of_data}-day high ({pos:.0%} of range) "
                f"— patience may yield a better entry point.{extra}",
            )
        return (
            TrendSignal.neutral,
            f"No strong entry or exit signal from {days_of_data}-day price history "
            f"(cycle position {pos:.0%}, trend: {trend}).",
        )
