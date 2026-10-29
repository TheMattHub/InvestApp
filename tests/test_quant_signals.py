import math

from investapp.models import FundamentalsSnapshot, QuantSignal, QuantSignalSet
from investapp.services.quant_signals import (
    composite_of,
    compute_quant_signals,
    momentum_signal,
    quality_signal,
    value_signal,
)


def _snap(symbol="AAA", kind="stock", sector="Energy", **metrics):
    return FundamentalsSnapshot(
        symbol=symbol, fetched_at="2026-10-29T00:00:00Z", kind=kind, sector=sector, metrics=metrics
    )


def test_momentum_rising_series():
    # prices[-22] / prices[-148] == 1.30
    prices = [100.0] * 23 + [130.0] * 147
    assert prices[-22] / prices[-148] == 1.3
    sig = momentum_signal(prices)
    assert math.isclose(sig.conviction, math.tanh(1.5))
    assert sig.reason == "6-month momentum +30%"


def test_momentum_abstains_with_too_few_prices():
    assert momentum_signal([100.0] * 100).conviction is None


def test_quality_all_good_and_abstain():
    good = _snap(roe=0.2, operating_margin=0.2, debt_to_equity=30.0)
    assert quality_signal(good).conviction == 1.0
    two_missing = _snap(roe=0.2)
    assert quality_signal(two_missing).conviction is None
    assert quality_signal(_snap(kind="fund", roe=0.2, operating_margin=0.2)).conviction is None


def test_value_cheapest_of_six_and_too_few_peers():
    asset = _snap("A", pe_forward=5.0)
    peers = [_snap(f"P{i}", pe_trailing=10.0 + i) for i in range(5)]
    sig = value_signal(asset, [asset, *peers])  # asset in list must be excluded
    assert sig.conviction == 1.0
    assert "Energy" in sig.reason
    assert value_signal(asset, peers[:4]).conviction is None


def test_composite_ignores_abstentions():
    sigs = [
        QuantSignal(name="momentum", conviction=1.0, reason=""),
        QuantSignal(name="quality", conviction=None, reason=""),
        QuantSignal(name="value", conviction=-0.5, reason=""),
    ]
    assert composite_of(sigs) == 0.25
    assert composite_of(sigs[1:2]) is None


class _Snap:
    def __init__(self, price):
        self.price = price


class _Repo:
    def __init__(self, fundamentals, history):
        self._f, self._h = fundamentals, history

    def get_price_history_bulk(self, symbols, start, end):
        return {s: [_Snap(p) for p in self._h.get(s, [])] for s in symbols}

    def get_fundamentals(self, symbols):
        return {s: self._f[s] for s in symbols if s in self._f}

    def get_fundamentals_by_sector(self, sector):
        return [f for f in self._f.values() if f.sector == sector]


def test_compute_fund_gets_momentum_only():
    repo = _Repo({"FND": _snap("FND", kind="fund")}, {"FND": [100.0] * 160})
    out = compute_quant_signals(["FND"], repo)
    assert isinstance(out["FND"], QuantSignalSet)
    assert [s.name for s in out["FND"].signals] == ["momentum"]


def test_compute_stock_has_all_three_and_missing_fundamentals_momentum_only():
    stock = _snap("STK", roe=0.2, operating_margin=0.2, debt_to_equity=10.0, pe_forward=5.0)
    peers = {f"P{i}": _snap(f"P{i}", pe_trailing=10.0 + i) for i in range(5)}
    repo = _Repo({"STK": stock, **peers}, {"STK": [100.0] * 160, "NOF": [100.0] * 160})
    out = compute_quant_signals(["STK", "NOF"], repo)
    assert [s.name for s in out["STK"].signals] == ["momentum", "quality", "value"]
    assert [s.name for s in out["NOF"].signals] == ["momentum"]


def test_compute_queries_stored_case_and_keys_by_upper():
    """A13: the repository matches symbols case-sensitively, so look up the original spelling."""
    repo = _Repo({"abc.l": _snap("abc.l", kind="fund")}, {"abc.l": [100.0] * 160})
    out = compute_quant_signals(["abc.l"], repo)
    assert list(out) == ["ABC.L"]
    assert out["ABC.L"].signals[0].conviction is not None
