import logging
import threading

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from investapp.services.ai_budget import AiBudget
from investapp.services.ai_client import AiClient
from investapp.services.app_settings import AppSettingsService
from investapp.services.assistant import chat
from investapp.services.assistant.changes import (
    FX_AT_ONCE,
    MODE_ASK,
    MODE_FULL,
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
from investapp.services.assistant.service import EXAMPLES, AssistantService, Reply
from investapp.services.assistant.setup import SetupAnswers, steps
from investapp.services.portfolio import backfill_entry_fx
from investapp.services.runtime import MonitoringWorkflow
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


def _after(found: ChangeSet | None, tasks: BackgroundTasks) -> None:
    if found and found.status in ("applied", "undone") \
            and any(c.kind in ("profile", "new_profile") for c in found.changes):
        tasks.add_task(refresh_ranking)
    if found and found.status == "applied" and len(found.changes) > FX_AT_ONCE \
            and any(c.kind == "asset" for c in found.changes):
        tasks.add_task(backfill_entry_fx)


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    spoken: bool = False
    conversation: str = Field(default="default", pattern=r"^[\w-]{1,64}$")


class ImportRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    answers: Answers = Field(default_factory=Answers)


class ModeRequest(BaseModel):
    mode: str = Field(pattern=f"^({MODE_ASK}|{MODE_FULL})$")


@router.get("/")
def state(repo: AppRepository = Depends(get_repository)) -> dict:
    service = AssistantService(repo)
    stored = repo.get_profile()
    return {
        "mode": service.log.mode(),
        "can_talk": _chat(repo).available(),
        "has_profile": stored is not None,
        "setup": steps(stored[0] if stored else None),
        "examples": EXAMPLES,
        "recent": service.log.recent(),
    }


@router.put("/mode")
def set_mode(request: ModeRequest, repo: AppRepository = Depends(get_repository)) -> dict:
    AppSettingsService(repo).save({"assistant_mode": request.mode})
    return {"mode": request.mode}


@router.post("/message")
def message(request: Message, tasks: BackgroundTasks,
            repo: AppRepository = Depends(get_repository)) -> Reply:
    talker = _chat(repo)
    talk = (lambda text: talker.say(text, request.conversation, request.spoken)) if talker.available() else None
    reply = AssistantService(repo, talk, spoken=request.spoken).handle(request.text)
    for part in (reply, *reply.also):
        _after(part.change_set, tasks)
    return reply


@router.delete("/conversations/{conversation}")
def forget(conversation: str) -> dict:
    chat.forget(conversation)
    return {"ok": True}


@router.post("/setup")
def setup(answers: SetupAnswers, tasks: BackgroundTasks,
          repo: AppRepository = Depends(get_repository)) -> Reply:
    try:
        reply = AssistantService(repo).run_setup(answers)
    except InvalidChange as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _after(reply.change_set, tasks)
    return reply


@router.post("/import")
def import_holdings(request: ImportRequest, repo: AppRepository = Depends(get_repository)) -> ImportReply:
    try:
        return HoldingsImport(repo).run(request.text, request.answers)
    except InvalidChange as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/changes/{set_id}/{action}")
def decide(set_id: int, action: str, tasks: BackgroundTasks, force: bool = False,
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
    return found
