"""Web API for style templates (/api/templates/...) and for making one from a reference video.

Reference videos themselves are libraries of kind "reference" and use the library API (api_library.py)
for uploading, analysis, keyframes and playback.
"""
from __future__ import annotations

import threading

from fastapi import APIRouter, Request

from . import library as L
from . import templates as T
from . import understand as U
from .i18n import AppError, req_lang
from .jobs import JOBS, new_job, run_job
from .llm import text_config, vision_config

router = APIRouter()


@router.get("/api/templates")
def api_templates():
    return T.list_templates()


@router.get("/api/templates/{tid}")
def api_template(tid: str):
    return T.get_template(tid)


@router.put("/api/templates/{tid}")
async def api_template_save(tid: str, request: Request):
    return T.edit_template(tid, await request.json())


@router.delete("/api/templates/{tid}")
def api_template_delete(tid: str):
    T.delete_template(tid)
    return {"ok": True}


@router.get("/api/libraries/{lid}/template/estimate")
def api_template_estimate(lid: str, request: Request):
    """Shots still to look at, summary size, tokens and cost. Fails early if the video isn't analyzed
    or no model/key is configured."""
    L.ldir(lid)
    return T.estimate(lid, req_lang(request))


@router.post("/api/libraries/{lid}/template")
def api_template_make(lid: str, request: Request):
    """Make (or remake) the reference video's template. Returns the job; when it is done, job.result is the
    template id. Stop it with /api/libraries/{lid}/understand/stop."""
    L.ldir(lid)
    jid = L.running_job(lid, "template")
    if jid:
        return JOBS[jid]
    if L.running_job(lid, "understand"):
        raise AppError("ref.waitAnalysis", status=409)
    T.check_ready(L.load_library(lid))
    vcfg, tcfg = vision_config(), text_config()   # clear errors now if a model or key isn't configured
    job = new_job("template", lid, req_lang(request))
    U.STOPS[job["id"]] = threading.Event()
    run_job(job, T.task_template, lid, vcfg, tcfg)
    return job
