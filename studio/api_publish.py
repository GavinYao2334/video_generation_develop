"""Web API for a video's titles and descriptions (publish.py): a Bilibili version and a YouTube version (Chinese and
English), written by the text model and kept in the project for publishing."""
from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from . import publish as PB
from .i18n import AppError, req_lang
from .llm import text_config
from .projects import pdir

router = APIRouter()


async def _body(request: Request) -> dict:
    b = await request.json() if await request.body() else {}
    return b if isinstance(b, dict) else {}


@router.get("/api/projects/{pid}/publish")
def api_publish(pid: str, request: Request):
    """Both versions ({bili, yt}), and roughly what one more ask costs per platform (estimate is null and note says
    why when it can't be asked: no subtitles left, or no text model in config.toml)."""
    pdir(pid)
    est = note = None
    try:
        est = PB.estimate(pid, text_config())
    except AppError as e:
        note = e.text(req_lang(request))
    return {"publish": PB.load(pid), "estimate": est, "note": note}


@router.put("/api/projects/{pid}/publish")
async def api_publish_save(pid: str, request: Request):
    """{bili: {...}, yt: {...}}: what the page edits by hand (titles, descriptions, requests; titles=[] clears the
    candidates)."""
    pdir(pid)
    return {"publish": PB.save_fields(pid, await _body(request))}


@router.post("/api/projects/{pid}/publish/titles")
async def api_publish_titles(pid: str, request: Request):
    """{platform: bili | yt, prompt, more}: ask for new title candidates; more=true keeps the earlier ones and avoids
    repeating them."""
    pdir(pid)
    b = await _body(request)
    return await run_in_threadpool(PB.gen_titles, pid, text_config(), str(b.get("platform") or ""),
                                   str(b.get("prompt") or ""), bool(b.get("more")))


@router.post("/api/projects/{pid}/publish/description")
async def api_publish_description(pid: str, request: Request):
    """{platform, prompt, title}: write the description (YouTube: Chinese and English); replaces the saved one."""
    pdir(pid)
    b = await _body(request)
    return await run_in_threadpool(PB.gen_description, pid, text_config(), str(b.get("platform") or ""),
                                   str(b.get("prompt") or ""), str(b.get("title") or ""))


@router.post("/api/projects/{pid}/publish/translate")
async def api_publish_translate(pid: str, request: Request):
    """{zh, tags}: YouTube's description and tags in English, from the Chinese ones; replaces the saved ones."""
    pdir(pid)
    b = await _body(request)
    return await run_in_threadpool(PB.translate_yt, pid, text_config(), str(b.get("zh") or ""), b.get("tags") or [])
