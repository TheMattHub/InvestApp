"""The connection for another AI assistant: `/mcp` for the assistant, `/api/connection` for the person."""
import json

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from investapp.auth import MCP_PATH
from investapp.services.assistant import connection
from investapp.storage import AppRepository

router = APIRouter(tags=["connection"])

_MAX_BODY = 64 * 1024


def get_repository() -> AppRepository:
    return AppRepository()


@router.get("/api/connection")
def state(repo: AppRepository = Depends(get_repository)) -> dict:
    return {"since": connection.created_on(repo)}


@router.post("/api/connection")
def create(repo: AppRepository = Depends(get_repository)) -> JSONResponse:
    """A new key. It is in this answer only; an older one stops working."""
    key = connection.create_key(repo)
    return JSONResponse({"since": connection.created_on(repo), "key": key}, headers={"Cache-Control": "no-store"})


@router.delete("/api/connection")
def turn_off(repo: AppRepository = Depends(get_repository)) -> dict:
    connection.turn_off(repo)
    return {"since": None}


# The sign-in lets this path through, so the key is checked here, before the message is read.
@router.api_route(MCP_PATH, methods=["GET", "POST", "DELETE"], include_in_schema=False)
async def mcp(request: Request, repo: AppRepository = Depends(get_repository)) -> Response:
    if not await run_in_threadpool(connection.created_on, repo):
        return PlainTextResponse("Not found", status_code=404)
    if not await run_in_threadpool(connection.key_fits, repo, request.headers.get("authorization", "")):
        return PlainTextResponse("This key does not work", status_code=401, headers={"WWW-Authenticate": "Bearer"})
    if request.method != "POST":  # no streams and no sessions
        return PlainTextResponse("Method not allowed", status_code=405, headers={"Allow": "POST"})
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > _MAX_BODY:
            return PlainTextResponse("Request too large", status_code=413)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return JSONResponse(connection.parse_error(), status_code=400)
    status, found = await run_in_threadpool(connection.answer, repo, body, request.headers)
    return Response(status_code=status) if found is None else JSONResponse(found, status_code=status)
