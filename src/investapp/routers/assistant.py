import logging
import threading
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from investapp.routers.prices import ensure_price
from investapp.services import portfolio as portfolio_service
from investapp.services.ai_budget import AiBudget
from investapp.services.ai_client import AiClient
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import chat, checkup, reminders, screenshot
from investapp.services.assistant.changes import (
    FX_AT_ONCE,
    MODE_ASK,
    ChangeConflict,
    ChangeNotFound,
    ChangeSet,
    InvalidChange,
)
from investapp.services.assistant.holdings_import import (
    MAX_TEXT,
    Answers,
    HoldingsImport,
    ImportReply,
)
from investapp.services.assistant.service import (
    EXAMPLES,
    AssistantService,
    Reply,
    outcome,
    status_text,
)
from investapp.services.assistant.setup import SetupAnswers, steps
from investapp.services.runtime import MonitoringWorkflow
from investapp.services.trading import agent
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/assistant", tags=["assistant"])

_ranking = threading.Lock()


def get_repository() -> AppRepository:
    return AppRepository()


def _make_client(repo: AppRepository, settings: AppSettingsService) -> AiClient:
    return AiClient(repo, settings, AiBudget(repo, settings))


def _chat(repo: AppRepository) -> chat.Chat:
    settings = AppSettingsService(repo)
    return chat.Chat(repo, settings, _make_client(repo, settings))


def refresh_ranking() -> None:
    """Rank again after a profile change, as saving the profile form does. One at a time: a change
    made during a run is picked up by the next scheduled check."""
    if not _ranking.acquire(blocking=False):
        return
    try:
        MonitoringWorkflow().run_monitoring_cycle()
    except Exception:
        logger.warning("Ranking after an assistant change failed", exc_info=True)
    finally:
        _ranking.release()


def _ensure_prices(symbols: list[str]) -> None:
    """A new holding gets a price now instead of at the next scheduled check."""
    for symbol in symbols:
        ensure_price(symbol)


def _after(found: ChangeSet | None, tasks: BackgroundTasks) -> None:
    if found and found.status in ("applied", "undone") \
            and any(c.kind in ("profile", "new_profile") for c in found.changes):
        tasks.add_task(refresh_ranking)
    if found and found.status == "applied":
        symbols = [c.target for c in found.changes if c.kind == "asset" and c.after]
        if len(symbols) > FX_AT_ONCE:  # a long list is not worth waiting for
            tasks.add_task(portfolio_service.backfill_entry_fx)
            tasks.add_task(_ensure_prices, symbols)
        else:
            _ensure_prices(symbols)


ConversationId = Annotated[str, StringConstraints(pattern=r"^[\w-]{1,64}$")]


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    spoken: bool = False
    ask: bool = False  # review first at every level: it goes back to a connected assistant's request
    conversation: ConversationId = "default"


class WeeklyRequest(BaseModel):
    on: bool


class ImportRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    answers: Answers = Field(default_factory=Answers)


class ScreenshotRequest(BaseModel):
    words: list[screenshot.Word] = Field(max_length=screenshot.MAX_WORDS)


@router.get("/")
def state(repo: AppRepository = Depends(get_repository)) -> dict:
    service = AssistantService(repo)
    stored = repo.get_profile()
    return {
        "level": agent.automation_level(),
        "had_full_mode": service.log.had_full_mode(),
        "can_talk": _chat(repo).available(),
        "has_profile": stored is not None,
        "setup": steps(stored[0] if stored else None),
        "examples": EXAMPLES,
        "recent": service.log.recent(),
    }


@router.delete("/old-mode")
def forget_old_mode(repo: AppRepository = Depends(get_repository)) -> dict:
    """The person has seen that the automation level replaced "Do it at once"."""
    AppSettingsService(repo).save({"assistant_mode": MODE_ASK})
    return {"ok": True}


@router.get("/upkeep")
def upkeep(repo: AppRepository = Depends(get_repository)) -> dict:
    """What is worth a look, and the reminders. Apart from the page's state: it values the portfolio."""
    return {
        "findings": checkup.check(repo),
        "reminders": [{"id": r["reminder_id"], "text": r["text"], "when": reminders.describe(r)}
                      for r in repo.list_reminders()],
        "requests": [{"id": r["request_id"], "text": r["text"], "created_at": r["created_at"]}
                     for r in repo.list_assistant_requests()],
        "weekly": AppSettingsService(repo).get("assistant_weekly_checkup") != "0",
    }


@router.put("/weekly")
def set_weekly(request: WeeklyRequest, repo: AppRepository = Depends(get_repository)) -> dict:
    AppSettingsService(repo).save({"assistant_weekly_checkup": "1" if request.on else "0"})
    return {"weekly": request.on}


@router.delete("/reminders/{reminder_id}")
def remove_reminder(reminder_id: int, conversation: ConversationId = "default",
                    repo: AppRepository = Depends(get_repository)) -> ChangeSet:
    row = next((r for r in repo.list_reminders() if r["reminder_id"] == reminder_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="This reminder is gone already.")
    service = AssistantService(repo)
    found = service.remove_reminders([row]).change_set
    if found.status == "proposed":  # the button is the yes
        found = service.log.apply(found.set_id)
    _chat(repo).note(conversation, f"The person pressed a button. {status_text(found)}")
    return found


@router.post("/requests/{request_id}/review")
def review_request(request_id: int, repo: AppRepository = Depends(get_repository)) -> Reply:
    """What a connected assistant asked for, read like a typed request. Always proposed, never applied."""
    return AssistantService(repo, from_ai=True, always_ask=True).handle(_take(repo, request_id))


@router.delete("/requests/{request_id}")
def dismiss_request(request_id: int, repo: AppRepository = Depends(get_repository)) -> dict:
    _take(repo, request_id)
    return {"ok": True}


def _take(repo: AppRepository, request_id: int) -> str:
    text = repo.take_assistant_request(request_id)
    if text is None:
        raise HTTPException(status_code=404, detail="This request was already handled.")
    return text


@router.post("/message")
def message(request: Message, tasks: BackgroundTasks,
            repo: AppRepository = Depends(get_repository)) -> Reply:
    talker = _chat(repo)
    asked_ai = []

    def talk(text: str) -> Reply:
        asked_ai.append(text)
        return talker.say(text, request.conversation, request.spoken)

    reply = AssistantService(repo, talk if talker.available() else None, always_ask=request.ask,
                             spoken=request.spoken).handle(request.text)
    if not asked_ai and (happened := outcome(reply)):
        talker.note(request.conversation, f"The person wrote “{request.text[:300]}”. {happened}")
    for part in (reply, *reply.also):
        _after(part.change_set, tasks)
    return reply


@router.delete("/conversations/{conversation}")
def forget(conversation: str) -> dict:
    chat.forget(conversation)
    return {"ok": True}


@router.post("/setup")
def setup(answers: SetupAnswers, tasks: BackgroundTasks, conversation: ConversationId = "default",
          repo: AppRepository = Depends(get_repository)) -> Reply:
    try:
        reply = AssistantService(repo).run_setup(answers)
    except InvalidChange as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _after(reply.change_set, tasks)
    if reply.change_set:
        _chat(repo).note(conversation, f"The person answered the setup questions. {status_text(reply.change_set)}")
    return reply


@router.post("/screenshot")
def read_screenshot(request: ScreenshotRequest) -> screenshot.Reading:
    """Rows for the person to check, from the words the browser read. The picture stays there."""
    return screenshot.read(request.words)


@router.post("/import")
def import_holdings(request: ImportRequest, repo: AppRepository = Depends(get_repository)) -> ImportReply:
    try:
        return HoldingsImport(repo).run(request.text, request.answers)
    except InvalidChange as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/changes/{set_id}/{action}")
def decide(set_id: int, action: str, tasks: BackgroundTasks, force: bool = False,
           conversation: ConversationId = "default",
           repo: AppRepository = Depends(get_repository)) -> ChangeSet:
    log = AssistantService(repo).log
    try:
        if action == "apply":
            found = log.apply(set_id)
        elif action == "dismiss":
            found = log.dismiss(set_id)
        elif action == "undo":
            found = log.undo(set_id, force)
        else:
            raise HTTPException(status_code=404, detail="Unknown action")
    except ChangeNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ChangeConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _after(found, tasks)
    _chat(repo).note(conversation, f"The person pressed a button. {status_text(found)}")
    return found
