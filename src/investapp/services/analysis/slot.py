"""The single AI job slot: weekly/monthly jobs and the segment run API share it so that two
AI batches never run at once (same pattern as routers/system.py `_build_active`)."""
import threading
from datetime import datetime, timezone

_lock = threading.Lock()
_job: dict | None = None


def try_acquire_ai_slot(kind: str) -> bool:
    """Take the slot for a job of `kind` (e.g. "weekly_ai_analysis"). False when busy."""
    global _job
    if not _lock.acquire(blocking=False):
        return False
    _job = {"kind": kind, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "done": 0, "total": 0}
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
