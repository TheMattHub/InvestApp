"""Reminders and the weekly check-up message, sent through the channels the person turned on.

`run_hourly` does both. It looks at what is due instead of at the clock, so nothing is lost when the
app was off at the usual time."""
import calendar
import logging
import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from investapp.config import get_settings
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import checkup
from investapp.services.assistant.changes import Change, Line, day_text
from investapp.services.notifications import NotificationService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

MAX_REMINDERS = 50
SEND_FROM_HOUR = 8
_CHECKUP_JOB = "assistant_checkup"
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
EVERY = {None: "", "day": ", then every day", "week": ", then every week", "month": ", then every month",
         "quarter": ", then every three months", "year": ", then every year"}


def next_due(due: date, repeat: str, day: int, after: date) -> date:
    """The first repetition later than `after`. `day` is the wanted day of the month: the 31st
    becomes the 30th in April and the 31st again in May."""
    while due <= after:
        if repeat in _MONTHS:
            index = due.year * 12 + due.month - 1 + _MONTHS[repeat]
            year, month = index // 12, index % 12 + 1
            due = date(year, month, min(day, calendar.monthrange(year, month)[1]))
        else:
            due += timedelta(days=7 if repeat == "week" else 1)
    return due


def describe(row: dict) -> str:
    return f"{day_text(row['due'])}{EVERY[row['repeat']]}"


def change(before: dict | None, after: dict | None) -> Change:
    """A reminder set (no `before`) or removed (no `after`), for the list of changes."""
    row = after or before
    return Change(kind="reminder", target=str(row.get("reminder_id") or ""), before=before, after=after,
                  lines=[Line(label=row["text"], before=describe(before) if before else "",
                              after=describe(after) if after else "Removed")])


def matching(rows: list[dict], words: list[str]) -> list[dict]:
    """Those that have every word in their text, date or repetition."""
    return [r for r in rows
            if set(words) <= set(re.findall(r"\w+", f"{r['text']} {describe(r)} {r['repeat']}".lower()))]


def run_hourly(repo: AppRepository | None = None, now: datetime | None = None) -> None:
    repo = repo or AppRepository()
    now = now or datetime.now(ZoneInfo(get_settings().timezone))
    if now.hour < SEND_FROM_HOUR:
        return
    for work in (_send_due, _weekly_checkup):
        try:
            work(repo, now)
        except Exception:
            logger.warning("Assistant job %s failed", work.__name__, exc_info=True)


def _send_due(repo: AppRepository, now: datetime) -> None:
    today = now.date()
    for row in repo.list_reminders():
        due = date.fromisoformat(row["due"])
        if due > today:
            continue
        # The alert's key holds the due date, so a retry after a failed send adds no second alert.
        repo.create_alert_if_new(
            profile_id=DEFAULT_PROFILE_ID, dedupe_key=f"reminder:{row['reminder_id']}:{row['due']}",
            title="Reminder", severity="info", message=row["text"], channels=[])
        sent = _send(repo, "InvestApp reminder", row["text"], "reminder")
        if sent is False and due == today:
            continue  # a channel is set up but did not take it: try again in an hour, today only
        if row["repeat"]:
            repo.move_reminder(row["reminder_id"], next_due(due, row["repeat"], row["day"], today).isoformat())
        else:
            repo.delete_reminder(row["reminder_id"])


def _send(repo: AppRepository, subject: str, body: str, kind: str) -> bool | None:
    """True when a channel took it, False when all failed, None without a channel."""
    stored = repo.get_profile()
    return NotificationService(repo).deliver_text(stored[0], subject, body, kind) if stored else None


def _weekly_checkup(repo: AppRepository, now: datetime) -> None:
    """Once a week from Monday. Writes only when something is new since the last time."""
    if AppSettingsService(repo).get("assistant_weekly_checkup") == "0" or repo.get_profile() is None:
        return
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    last = repo.get_last_job_run(_CHECKUP_JOB)
    if last and datetime.fromisoformat(last.started_at) >= monday.astimezone(UTC):
        return
    run_id = repo.start_job_run(_CHECKUP_JOB)
    try:
        found = checkup.check(repo)
        keys = [f.key for f in found]
        new = [f for f in found if f.key not in (last.result.get("keys", []) if last else [])]
        if new:
            body = "\n".join(["Your weekly check-up found something to look at:", "",
                              *(f"- {f.title}" for f in new), "", "Open the Assistant page to sort it out."])
            _send(repo, "InvestApp weekly check-up", body, "weekly_checkup")
        repo.finish_job_run(run_id, "completed", {"keys": keys, "new": len(new)})
    except Exception as exc:
        repo.finish_job_run(run_id, "failed", {"keys": last.result.get("keys", []) if last else []}, str(exc))
        raise
