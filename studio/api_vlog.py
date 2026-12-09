"""Web API for vlog rough cuts (/api/vlogs/...): drafts, their clips, joining them into a subtitle project."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from . import vlog as V
from .i18n import req_lang, t
from .jobs import JOBS, new_job, run_job

router = APIRouter()


@router.get("/api/vlogs")
def api_vlogs():
    return V.list_vlogs()


@router.post("/api/vlogs")
async def api_vlog_new(request: Request):
    body = await request.json() if await request.body() else {}
    name = str(body.get("name") or "").strip() or t("vlog.defaultName", req_lang(request),
                                                     date=time.strftime("%Y-%m-%d %H:%M"))
    return V.create_vlog(name)


@router.get("/api/vlogs/{vid}")
def api_vlog(vid: str):
    v = V.load_vlog(vid)
    v["job"] = V.running_job(vid)
    if not V.project_exists(v["project"]):
        v["project"] = None   # the subtitle project was deleted
    on = [c for c in v["clips"] if c["on"]]
    v["canvas"] = V.canvas(on) if on else None   # [width, height, fps] the joined video will have
    return v


@router.put("/api/vlogs/{vid}")
async def api_vlog_save(vid: str, request: Request):
    """{name}, {order: [clip ids]}, {on: {clip id: bool}}, {sort: "time"}. Returns the saved draft."""
    return V.save_vlog(vid, await request.json())


@router.delete("/api/vlogs/{vid}")
def api_vlog_delete(vid: str):
    V.delete_vlog(vid)
    return {"ok": True}


@router.post("/api/vlogs/{vid}/clips")
async def api_vlog_upload(vid: str, request: Request, name: str, modified: str = ""):
    """The request body is the file. modified: the file's modified time in milliseconds (File.lastModified)."""
    d = V.vdir(vid)
    tmp = d / "clips" / f"upload_{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    # Reading the file's info and making the thumbnail run ffmpeg: keep that off the server's event loop
    try:
        mtime = float(modified) / 1000 if modified else None
    except ValueError:
        mtime = None
    return await run_in_threadpool(V.add_clip, vid, name, tmp, mtime)


@router.delete("/api/vlogs/{vid}/clips/{cid}")
def api_vlog_clip_delete(vid: str, cid: str):
    V.remove_clip(vid, cid)
    return {"ok": True}


@router.get("/api/vlogs/{vid}/clips/{cid}/thumb")
def api_vlog_thumb(vid: str, cid: str):
    return FileResponse(V.clip_file(vid, cid, "thumb"), headers={"Cache-Control": "max-age=86400"})


@router.post("/api/vlogs/{vid}/merge")
def api_vlog_merge(vid: str, request: Request):
    """Join the ticked clips in order into a new subtitle project (with recognized subtitles). Returns the job;
    when done, job.result is the project id and job.note a problem that didn't stop it."""
    jid = V.running_job(vid)
    if jid:
        return JOBS[jid]
    V.check_ready(vid)   # clear error now instead of a failed job
    job = new_job("vlog", vid, req_lang(request))
    job["note"] = None
    run_job(job, V.task_merge, vid)
    return job
