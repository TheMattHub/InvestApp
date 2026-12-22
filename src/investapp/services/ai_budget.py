"""Hard monthly AI spend cap: pricing, tier shares and in-flight reservations."""
import threading
import uuid
from datetime import UTC, datetime

from investapp.models import AiUsage
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

# USD per million tokens: (input, output). Local models are not priced here; callers skip the ledger.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
_CACHE_READ_FACTOR = 0.1
_CACHE_WRITE_FACTOR = 1.25
_BATCH_FACTOR = 0.5

class BudgetExceeded(Exception):
    pass


class UnknownModelPrice(Exception):
    pass


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    batch: bool = False,
) -> float:
    """Full-precision cost. An unpriced model raises: never silently priced at 0."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        raise UnknownModelPrice(f"No price known for model {model!r}")
    in_price, out_price = prices
    total = (
        input_tokens * in_price
        + output_tokens * out_price
        + cache_read_tokens * in_price * _CACHE_READ_FACTOR
        + cache_write_tokens * in_price * _CACHE_WRITE_FACTOR
    ) / 1_000_000
    return total * _BATCH_FACTOR if batch else total


def worst_case_cost_usd(
    input_tokens: int, output_tokens: int, cache_read_tokens: int = 0, cache_write_tokens: int = 0,
    batch: bool = False,
) -> float:
    """Cost at the highest known input and output prices, for usage on a model with no price."""
    in_price = max(p[0] for p in PRICES_PER_MTOK.values())
    out_price = max(p[1] for p in PRICES_PER_MTOK.values())
    total = (
        input_tokens * in_price
        + output_tokens * out_price
        + cache_read_tokens * in_price * _CACHE_READ_FACTOR
        + cache_write_tokens * in_price * _CACHE_WRITE_FACTOR
    ) / 1_000_000
    return total * _BATCH_FACTOR if batch else total


# Reservations are process-wide on purpose: two AiBudget instances (or threads) in one process
# must not both spend the last dollars. reservation_id -> (tier, amount_usd).
_lock = threading.Lock()
_reservations: dict[str, tuple[int, float]] = {}


def _month_start_iso() -> str:
    now = datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()


class AiBudget:
    def __init__(self, repo: AppRepository, settings: AppSettingsService) -> None:
        self._repo = repo
        self._settings = settings

    def monthly_cap(self) -> float:
        return max(0.0, self._settings.get_float("ai_monthly_budget_usd"))

    @staticmethod
    def _check_tier(tier: int) -> None:
        # Only tiers 2 and 3 have a budget pot; any other number would draw on a separate,
        # uncapped pot and let total spend exceed the monthly cap.
        if tier not in (2, 3):
            raise ValueError(f"Unknown AI tier {tier!r}: only tiers 2 and 3 are budgeted")

    def tier_cap(self, tier: int) -> float:
        self._check_tier(tier)
        share = min(100.0, max(0.0, self._settings.get_float("ai_tier3_share_pct"))) / 100
        tier3 = self.monthly_cap() * share
        return tier3 if tier == 3 else self.monthly_cap() - tier3

    def _remaining_unlocked(self, tier: int) -> float:
        spent = self._repo.sum_ai_cost(_month_start_iso(), tier=tier)
        reserved = sum(amount for t, amount in _reservations.values() if t == tier)
        return max(0.0, self.tier_cap(tier) - spent - reserved)

    def remaining(self, tier: int) -> float:
        self._check_tier(tier)
        with _lock:
            return self._remaining_unlocked(tier)

    def reserve(self, tier: int, estimate_usd: float, hold: str | None = None) -> str:
        """Hold estimate_usd against the tier's remaining budget until settle() or release().

        `hold` is an earlier reservation, same tier, made for a run of several calls: the amount
        is moved out of it first, so the run's later calls cannot lose their money to another job.
        Release the hold when the run ends."""
        self._check_tier(tier)
        # `not (x >= 0)` also rejects NaN. A negative estimate would shrink the reserved sum.
        if not (estimate_usd >= 0):
            raise ValueError(f"Reservation estimate must be a non-negative number, got {estimate_usd!r}")
        with _lock:
            held = _reservations.get(hold, (tier, 0.0))[1] if hold else 0.0
            remaining = self._remaining_unlocked(tier) + held
            if estimate_usd > remaining:
                raise BudgetExceeded(
                    f"AI budget exhausted for tier {tier}: need ${estimate_usd:.4f}, "
                    f"${remaining:.4f} left this month (cap ${self.tier_cap(tier):.2f})"
                )
            if hold in _reservations:
                _reservations[hold] = (tier, max(0.0, held - estimate_usd))
            reservation_id = uuid.uuid4().hex
            _reservations[reservation_id] = (tier, estimate_usd)
            return reservation_id

    def settle(self, reservation_id: str, usage: AiUsage) -> None:
        """Record the actual usage and free the reservation. Insert first, release second, both
        under the lock, so there is never a moment when the money counts as neither.

        Fail-safe: if the insert raises, the reservation is deliberately kept so the money stays
        counted against the cap. Callers must wrap the call in try/finally and call release()
        only when no usage was incurred (e.g. the API call itself failed)."""
        with _lock:
            self._repo.insert_ai_usage(usage)
            _reservations.pop(reservation_id, None)

    def release(self, reservation_id: str) -> None:
        with _lock:
            _reservations.pop(reservation_id, None)

    def restore(self, reservation_id: str, tier: int, amount_usd: float) -> None:
        """Re-create a reservation lost with the process (an open batch after a restart). No cap
        check: the money was committed before the restart, so it must count whatever is left.
        Idempotent: an existing reservation with that id is kept."""
        self._check_tier(tier)
        with _lock:
            _reservations.setdefault(reservation_id, (tier, max(0.0, float(amount_usd))))

    def close_batch(self, reservation_id: str, batch_id: str, status: str,
                    usages: list[AiUsage]) -> None:
        """Close an open batch: record its usage and its final status in one transaction, then
        free its reservation. Same fail-safe as settle(): if the write raises, the reservation
        is kept. A batch already closed (another collector got there first) only frees it."""
        with _lock:
            self._repo.close_ai_batch(batch_id, status, usages)
            _reservations.pop(reservation_id, None)
