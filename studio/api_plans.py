"""Web API for edit plans (/api/libraries/{id}/plans/...): make them, read them with their checks, edit, rewrite
one segment, delete."""
from __future__ import annotations

import threading

from fastapi import APIRouter, Request

from . import director as D
from . import library as L
from . import understand as U
from .i18n import AppError, req_lang
from .jobs import JOBS, new_job, run_job
from .llm import text_config

router = APIRouter()


@router.get("/api/libraries/{lid}/plans")
def api_plans(lid: str):
    return D.list_plans(lid)


@router.post("/api/libraries/{lid}/plans/estimate")
async def api_plan_estimate(lid: str, request: Request):
    """Body: the brief {template, duration, platform, highlights, tone, versions}. Tokens and cost of making it."""
    L.ldir(lid)
    return D.estimate(lid, await request.json(), text_config())


@router.post("/api/libraries/{lid}/plans")
async def api_plan_make(lid: str, request: Request):
    """Make the versions of a new plan. Returns the job; when done, job.result is the plan id.
    Stop it with /api/libraries/{lid}/understand/stop."""
    L.ldir(lid)
    jid = L.running_job(lid, "plan")
    if jid:
        return JOBS[jid]
    brief = D.parse_brief(await request.json())
    D.check_ready(lid, brief)
    cfg = text_config()   # clear error now if the model or key isn't configured
    job = new_job("plan", lid, req_lang(request))
    U.STOPS[job["id"]] = threading.Event()
    run_job(job, D.task_plan, lid, brief, cfg)
    return job


@router.get("/api/libraries/{lid}/plans/{pid}")
def api_plan(lid: str, pid: str, request: Request):
    return D.get_plan(lid, pid, req_lang(request))


@router.delete("/api/libraries/{lid}/plans/{pid}")
def api_plan_delete(lid: str, pid: str):
    D.delete_plan(lid, pid)
    return {"ok": True}


@router.put("/api/libraries/{lid}/plans/{pid}/versions/{v}")
async def api_plan_version_save(lid: str, pid: str, v: int, request: Request):
    """{title, hashtags, segments}: edits from the storyboard. Returns the version with its checks."""
    return D.save_version(lid, pid, v, await request.json(), req_lang(request))


@router.post("/api/libraries/{lid}/plans/{pid}/versions/{v}/segments/{k}/regen")
async def api_plan_regen(lid: str, pid: str, v: int, k: int, request: Request):
    """Ask the model for a new segment k ({hint} optional). One request; waits for the answer."""
    body = await request.json() if await request.body() else {}
    if L.running_job(lid, "plan"):
        raise AppError("plan.wait", status=409)
    return D.regen_segment(lid, pid, v, k, str(body.get("hint") or "")[:100], text_config(), req_lang(request))
