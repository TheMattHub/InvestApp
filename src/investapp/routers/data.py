import json
import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask

from investapp.models import TransactionChange
from investapp.routers.transactions import after_save
from investapp.services import db_backup, listings
from investapp.services.git_backup import get_git_backup_service
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/data", tags=["data"])
_repository = AppRepository()

_SUPPORTED_VERSION = "2"


# ── Local file export / import ────────────────────────────────────────

@router.get("/export")
def export_data() -> Response:
    payload = _repository.export_data()
    filename = f"investapp-backup-{payload['exported_at'][:10]}.json"
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=True),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/full-copy")
def download_full_copy() -> FileResponse:
    """The whole database without keys or passwords. Leaves the nightly copies alone."""
    handle, name = tempfile.mkstemp(suffix=".db.gz")
    os.close(handle)
    path = Path(name)
    try:
        db_backup.write_copy(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return FileResponse(
        path,
        media_type="application/gzip",
        filename=db_backup.copy_name(),
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@router.post("/import")
async def import_data(tasks: BackgroundTasks, file: UploadFile = File(...)) -> JSONResponse:
    if not file.filename or not file.filename.lower().endswith(".json"):
        raise HTTPException(status_code=400, detail="Upload a .json backup file.")

    raw = await file.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Backup file must be a JSON object.")

    version = str(data.get("export_version", ""))
    if version != _SUPPORTED_VERSION:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported backup version '{version}'. Expected '{_SUPPORTED_VERSION}'.",
        )

    counts = _repository.import_data(data)
    tasks.add_task(_complete, data)
    return JSONResponse({"ok": True, "imported": counts, "warning": _lost_holdings(data)})


def _complete(data: dict) -> None:
    """What a backup leaves out because it can be found again: where each asset is listed and what it
    costs now. Without this, everything would stand at its purchase price until the next market check."""
    symbols = list(dict.fromkeys(row["symbol"] for row in data.get("watchlist_entries", [])))
    for symbol in symbols:
        listings.adopt(_repository, symbol)
    after_save(TransactionChange(symbols=symbols))


def _lost_holdings(data: dict) -> str | None:
    """Files exported before 22 December 2026 don't say which asset a holding belongs to."""
    entries = {row.get("entry_id") for row in data.get("watchlist_entries", [])}
    lost = sum(row.get("entry_id") not in entries for row in data.get("holding_metadata", []))
    if not lost:
        return None
    return (f"This file is from an older version and does not say which asset {lost} of your holdings "
            "belong to, so their share counts were not restored. If you still have the old copy, "
            "copy its data folder instead, or export again after updating it.")


# ── GitHub backup ─────────────────────────────────────────────────────

def _require_git():
    svc = get_git_backup_service()
    if not svc.is_configured():
        raise HTTPException(
            status_code=400,
            detail="Git backup not configured. Set INVESTAPP_GITHUB_TOKEN and INVESTAPP_GITHUB_REPO in .env.",
        )
    return svc


@router.post("/git-export")
def git_export() -> JSONResponse:
    svc = _require_git()
    try:
        data = _repository.export_data()
        commit_url = svc.push(data)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub error: {exc}") from exc
    return JSONResponse({"ok": True, "commit_url": commit_url, "username": svc.username})


@router.get("/git-backups")
def git_list_backups(username: str | None = None) -> JSONResponse:
    svc = _require_git()
    try:
        usernames = svc.list_usernames()
        files = svc.list_backups(username) if username else []
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub error: {exc}") from exc
    return JSONResponse({
        "usernames": usernames,
        "files": files,
        "current_username": svc.username,
    })


@router.post("/git-import")
def git_import(
    tasks: BackgroundTasks,
    username: Annotated[str, Body()],
    filename: Annotated[str, Body()],
) -> JSONResponse:
    svc = _require_git()
    if not username or not filename:
        raise HTTPException(status_code=400, detail="username and filename are required.")
    try:
        data = svc.pull(username, filename)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub error: {exc}") from exc

    version = str(data.get("export_version", ""))
    if version != _SUPPORTED_VERSION:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported backup version '{version}'.",
        )

    counts = _repository.import_data(data)
    tasks.add_task(_complete, data)
    return JSONResponse({"ok": True, "imported": counts, "warning": _lost_holdings(data)})
