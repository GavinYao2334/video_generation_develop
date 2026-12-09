"""Web API for AI proofreading and English translation of a project's subtitles."""
from __future__ import annotations

from fastapi import APIRouter, Request

from . import proofread as PR
from .i18n import AppError, req_lang
from .jobs import new_job, run_job
from .llm import text_config
from .projects import load_project, pdir

router = APIRouter()


async def _body(request: Request) -> dict:
    return await request.json() if await request.body() else {}


def _job_info(pid: str) -> dict | None:
    j = PR.running_job(pid)
    return {"id": j["id"], "kind": j["kind"]} if j else None


@router.get("/api/projects/{pid}/fixes")
def api_fixes(pid: str):
    """Saved proofreading suggestions (null when there are none) and the running proofread / translate job."""
    return {"fixes": PR.get_fixes(pid), "job": _job_info(pid)}


@router.delete("/api/projects/{pid}/fixes")
def api_fixes_clear(pid: str):
    pdir(pid)
    PR.clear_fixes(pid)
    return {"ok": True}


@router.post("/api/projects/{pid}/fixes/estimate")
async def api_fixes_estimate(pid: str, request: Request):
    """{lang: zh | en | both}: lines, roughly how many tokens and what it costs."""
    pdir(pid)
    return PR.estimate(pid, "fix", await _body(request), text_config())


@router.post("/api/projects/{pid}/fixes")
async def api_fixes_start(pid: str, request: Request):
    """{lang}: ask the text model for wrong characters (and translation mistakes). Returns the job."""
    pdir(pid)
    if PR.running_job(pid):
        raise AppError("subai.busy", status=409)
    cfg = text_config()
    lines = PR.lines_of(load_project(pid))
    if not lines:
        raise AppError("review.noLines")
    lang = PR.fix_lang(await _body(request), lines)
    job = new_job("fix", pid, req_lang(request))
    run_job(job, PR.task_fix, pid, lang, cfg)
    return job


@router.post("/api/projects/{pid}/translate/estimate")
async def api_translate_estimate(pid: str, request: Request):
    """{mode: missing | all}: how many lines would be translated, tokens and cost."""
    pdir(pid)
    return PR.estimate(pid, "translate", await _body(request), text_config())


@router.post("/api/projects/{pid}/translate")
async def api_translate(pid: str, request: Request):
    """{mode: missing | all}: translate the lines left in the cut into English. Returns the job; the
    translations are written into the lines (reload the project when it is done)."""
    pdir(pid)
    if PR.running_job(pid):
        raise AppError("subai.busy", status=409)
    cfg = text_config()
    mode = (await _body(request)).get("mode") or "missing"
    PR.to_translate(load_project(pid), mode)   # clear error now for a bad mode
    job = new_job("translate", pid, req_lang(request))
    job["note"] = None
    run_job(job, PR.task_translate, pid, mode, cfg)
    return job
