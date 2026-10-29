"""Free, math-only signals (momentum, quality, value) used by the fast ranking."""
import math
from datetime import date, timedelta

from investapp.models import FundamentalsSnapshot, QuantSignal, QuantSignalSet
from investapp.storage import AppRepository

# 148 trading days ~ 7 months; 300 calendar days leaves room for holidays and gaps.
_HISTORY_DAYS = 300
_MIN_PEERS = 5


def _clamp(x: float) -> float:
    return max(-1.0, min(1.0, x))


def momentum_signal(prices: list[float]) -> QuantSignal:
    """6-month return skipping the latest 21 trading days (avoids short-term reversal)."""
    if len(prices) < 148 or prices[-148] <= 0:
        return QuantSignal(name="momentum", conviction=None, reason="not enough price history")
    r = prices[-22] / prices[-148] - 1
    return QuantSignal(
        name="momentum", conviction=_clamp(math.tanh(r / 0.20)), reason=f"6-month momentum {r:+.0%}"
    )


def quality_signal(s: FundamentalsSnapshot) -> QuantSignal:
    if s.kind != "stock":
        return QuantSignal(name="quality", conviction=None, reason="not a stock")
    m = s.metrics
    parts: list[float] = []
    for key in ("roe", "operating_margin"):
        v = m.get(key)
        if v is not None:
            parts.append(1.0 if v >= 0.15 else -1.0 if v < 0.05 else 0.0)
    # Yahoo reports debtToEquity as a percentage (45.2 = 45%).
    de = m.get("debt_to_equity")
    if de is not None:
        parts.append(1.0 if de < 50 else -1.0 if de > 150 else 0.0)
    if len(parts) < 2:
        return QuantSignal(name="quality", conviction=None, reason="not enough fundamentals")
    c = sum(parts) / len(parts)
    return QuantSignal(name="quality", conviction=_clamp(c), reason=f"quality score {c:+.2f} from {len(parts)} metrics")


def _pe(s: FundamentalsSnapshot) -> float | None:
    for key in ("pe_forward", "pe_trailing"):
        v = s.metrics.get(key)
        if v is not None and v > 0:
            return v
    return None


def value_signal(s: FundamentalsSnapshot, peers: list[FundamentalsSnapshot]) -> QuantSignal:
    pe = _pe(s)
    if pe is None or not s.sector:
        return QuantSignal(name="value", conviction=None, reason="no P/E or sector")
    peer_pes = [
        p_pe for p in peers
        if p.symbol != s.symbol and p.sector == s.sector and (p_pe := _pe(p)) is not None
    ]
    if len(peer_pes) < _MIN_PEERS:
        return QuantSignal(name="value", conviction=None, reason=f"fewer than {_MIN_PEERS} {s.sector} peers with a P/E")
    p = 100 * sum(1 for x in peer_pes if x < pe) / len(peer_pes)
    return QuantSignal(
        name="value",
        conviction=_clamp((50 - p) / 50),
        reason=f"P/E {pe:.1f} at percentile {p:.0f} of {len(peer_pes)} {s.sector} peers (low = cheap)",
    )


def composite_of(signals: list[QuantSignal]) -> float | None:
    vals = [s.conviction for s in signals if s.conviction is not None]
    return sum(vals) / len(vals) if vals else None


def compute_quant_signals(symbols: list[str], repo: AppRepository) -> dict[str, QuantSignalSet]:
    # The repository matches symbols case-sensitively: query with the spelling the caller has,
    # and only then key the results by upper case so lookups are uniform.
    originals = list(dict.fromkeys(symbols))
    upper = list(dict.fromkeys(s.upper() for s in symbols))
    end = date.today()
    raw_history = repo.get_price_history_bulk(
        originals, (end - timedelta(days=_HISTORY_DAYS)).isoformat(), end.isoformat()
    )
    history = {k.upper(): v for k, v in raw_history.items()}
    fundamentals = {k.upper(): v for k, v in repo.get_fundamentals(originals).items()}
    peers_by_sector: dict[str, list[FundamentalsSnapshot]] = {}
    out: dict[str, QuantSignalSet] = {}
    for sym in upper:
        signals = [momentum_signal([p.price for p in history.get(sym, [])])]
        snap = fundamentals.get(sym)
        if snap is not None and snap.kind == "stock":
            signals.append(quality_signal(snap))
            if snap.sector:
                if snap.sector not in peers_by_sector:
                    peers_by_sector[snap.sector] = repo.get_fundamentals_by_sector(snap.sector)
                signals.append(value_signal(snap, peers_by_sector[snap.sector]))
        out[sym] = QuantSignalSet(symbol=sym, signals=signals, composite=composite_of(signals))
    return out
