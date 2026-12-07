"""Web API for the footage library (/api/libraries/...)."""
from __future__ import annotations

import re
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import library as L
from .i18n import AppError, req_lang, t
from .jobs import JOBS, new_job, run_job

router = APIRouter()


@router.get("/api/libraries")
def api_libraries():
    return L.list_libraries()


@router.post("/api/libraries")
async def api_library_new(request: Request):
    body = await request.json() if await request.body() else {}
    name = str(body.get("name") or "").strip() or t("library.defaultName", req_lang(request),
                                                     date=time.strftime("%Y-%m-%d %H:%M"))
    return L.create_library(name)


@router.get("/api/libraries/{lid}")
def api_library(lid: str):
    lib = L.load_library(lid)
    lib["job"] = L.running_job(lid)
    return lib


@router.put("/api/libraries/{lid}")
async def api_library_save(lid: str, request: Request):
    body = await request.json()

    def change(lib):
        if "name" in body and str(body["name"]).strip():
            lib["name"] = str(body["name"]).strip()
        if "asr" in body:
            lib["asr"] = bool(body["asr"])
    L.ldir(lid)
    L.update_library(lid, change)
    return {"ok": True}


@router.delete("/api/libraries/{lid}")
def api_library_delete(lid: str):
    L.delete_library(lid)
    return {"ok": True}


@router.post("/api/libraries/{lid}/files")
async def api_library_upload(lid: str, request: Request, name: str):
    d = L.ldir(lid)
    tmp = d / "src" / f"upload_{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return L.add_source(lid, name, tmp)


@router.delete("/api/libraries/{lid}/files/{sid}")
def api_library_remove(lid: str, sid: str):
    L.remove_source(lid, sid)
    return {"ok": True}


@router.post("/api/libraries/{lid}/analyze")
def api_library_analyze(lid: str, request: Request):
    """Start analyzing the files that haven't been yet (or return the job that's already running)."""
    L.ldir(lid)
    jid = L.running_job(lid)
    if jid:
        return JOBS[jid]
    job = new_job("library", lid, req_lang(request))
    run_job(job, L.task_analyze, lid)
    return job


@router.put("/api/libraries/{lid}/shots/{shot}")
async def api_shot_save(lid: str, shot: str, request: Request):
    body = await request.json()
    L.ldir(lid)
    L.set_shot_status(lid, shot, str(body.get("status")))
    return {"ok": True}


@router.get("/api/libraries/{lid}/media/{sid}")
def api_library_media(lid: str, sid: str):
    return FileResponse(L.media_file(lid, sid))


@router.get("/api/libraries/{lid}/kf/{name}")
def api_keyframe(lid: str, name: str):
    if not re.fullmatch(r"s\d{4,}_[abc]\.jpg", name):
        raise AppError("library.noShot", status=404)
    f = L.ldir(lid) / "kf" / name
    if not f.exists():
        raise AppError("library.noShot", status=404)
    # Keyframes never change once written, so the browser may keep them
    return FileResponse(f, headers={"Cache-Control": "max-age=86400"})
