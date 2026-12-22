"""The single AI job slot: weekly/monthly jobs and the segment run API share it so that two
AI batches never run at once (same pattern as routers/system.py `_build_active`).

It also keeps the outcome of the most recent job (`set_last` / `last`), which `/api/ai/jobs/current`
shows once nothing is running. Job kinds: "segment_analysis", "assessment", "weekly_ai_analysis",
"deep_dive" (its `subject` is the asset's symbol), "practice_trades" (the portfolio's id).
"""
import threading
from datetime import UTC, datetime

_lock = threading.Lock()
_job: dict | None = None
_last: dict | None = None


def try_acquire_ai_slot(kind: str, subject: str | None = None) -> bool:
    """Take the slot for a job of `kind` (e.g. "weekly_ai_analysis"). False when busy."""
    global _job
    if not _lock.acquire(blocking=False):
        return False
    _job = {"kind": kind, "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "done": 0, "total": 0, "subject": subject}
    return True


def release_ai_slot() -> None:
    global _job
    _job = None
    try:
        _lock.release()
    except RuntimeError:  # not held: releasing twice must not raise inside a finally
        pass


def set_progress(done: int, total: int) -> None:
    job = _job
    if job is not None:
        job["done"], job["total"] = done, total


def current_job() -> dict | None:
    job = _job
    return dict(job) if job is not None else None


def set_last(outcome: dict | None) -> None:
    """Record a finished job's outcome. Call it before `release_ai_slot`, so a poll never falls
    between the job ending and its outcome appearing."""
    global _last
    _last = dict(outcome) if outcome is not None else None


def last() -> dict | None:
    out = _last
    return dict(out) if out is not None else None
