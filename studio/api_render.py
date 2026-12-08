"""Web API for rendering an edit plan version into a video (-> a new subtitle project) and for the background
music files the renders can use (/api/music)."""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Request

from . import library as L
from . import render as R
from .i18n import AppError, req_lang
from .jobs import JOBS, new_job, run_job

router = APIRouter()


@router.post("/api/libraries/{lid}/plans/{pid}/versions/{v}/render")
async def api_render(lid: str, pid: str, v: int, request: Request):
    """Body: {fit: crop|blur, music: file name or null, music_volume: 0-1, duck: bool, overlay: bool}.
    Returns the job; when done, job.result is the id of the new subtitle project."""
    L.ldir(lid)
    jid = L.running_job(lid, "render")
    if jid:
        return JOBS[jid]
    if L.busy(lid):
        raise AppError("render.wait", status=409)
    opts = R.parse_options(await request.json() if await request.body() else {})
    R.check_ready(lid, pid, v)   # clear error now instead of a failed job
    job = new_job("render", lid, req_lang(request))
    run_job(job, R.task_render, lid, pid, v, opts)
    return job


@router.get("/api/music")
def api_music():
    return R.list_music()


@router.post("/api/music")
async def api_music_upload(request: Request, name: str):
    """Upload a background music file (the request body is the file). Same name = replaced."""
    final = R.MUSIC / R.music_name(name)
    tmp = R.MUSIC / (final.name + ".part")
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        if R.audio_duration(tmp) is None:
            raise AppError("music.unreadable")
        tmp.replace(final)
    finally:
        tmp.unlink(missing_ok=True)
    return {"name": final.name, "duration": R.audio_duration(final), "size": final.stat().st_size}


@router.delete("/api/music/{name}")
def api_music_delete(name: str):
    R.music_path(name).unlink()
    return {"ok": True}
