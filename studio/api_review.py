"""Web API for edit suggestions on a subtitle project (/api/projects/{pid}/review...)."""
from __future__ import annotations

from fastapi import APIRouter, Request

from . import review as RV
from .i18n import AppError, req_lang
from .jobs import JOBS, new_job, run_job
from .llm import text_config
from .projects import load_project, pdir

router = APIRouter()


async def _body(request: Request) -> dict:
    return await request.json() if await request.body() else {}


@router.get("/api/projects/{pid}/review")
def api_review(pid: str):
    """The saved suggestions (null when there are none) and the running model job, if any."""
    return {"review": RV.get_review(pid), "job": RV.running_job(pid)}


@router.delete("/api/projects/{pid}/review")
def api_review_clear(pid: str):
    pdir(pid)
    RV.clear(pid)
    return {"ok": True}


@router.post("/api/projects/{pid}/review/local")
def api_review_local(pid: str):
    """Free check with the local rules (fillers, stutters). Returns the review and how many the rules found."""
    pdir(pid)
    rv, found = RV.local_check(pid)
    return {"review": rv, "found": found}


@router.post("/api/projects/{pid}/review/estimate")
async def api_review_estimate(pid: str, request: Request):
    """{mode: trim|best, note, target}: how many lines, roughly how many tokens and what it costs.
    Fails early when the text model or its key isn't configured."""
    pdir(pid)
    return RV.estimate(pid, await _body(request), text_config())


@router.post("/api/projects/{pid}/review/refine")
async def api_review_refine(pid: str, request: Request):
    """{text}: one follow-up request ("把开头打招呼也删了"). Returns the job; the suggestions it makes replace those
    of the previous request."""
    pdir(pid)
    if RV.running_job(pid):
        raise AppError("review.busy", status=409)
    cfg = text_config()
    text = RV.clean_request((await _body(request)).get("text"))
    if not RV.lines_of(load_project(pid)):
        raise AppError("review.noLines")
    job = new_job("review", pid, req_lang(request))
    run_job(job, RV.task_refine, pid, text, cfg)
    return job


@router.post("/api/projects/{pid}/review")
async def api_review_start(pid: str, request: Request):
    """Ask the text model. Returns the job; when done the suggestions are in GET .../review."""
    pdir(pid)
    jid = RV.running_job(pid)
    if jid:
        return JOBS[jid]
    cfg = text_config()   # clear error now if the model or key isn't configured
    p = load_project(pid)
    if not RV.lines_of(p):
        raise AppError("review.noLines")
    opts = RV.parse_options(await _body(request), p)
    job = new_job("review", pid, req_lang(request))
    run_job(job, RV.task_review, pid, opts, cfg)
    return job
