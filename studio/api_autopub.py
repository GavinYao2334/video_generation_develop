"""Web API for publishing (autopub.py, youtube.py): sign-ins, what a project has to publish, and the publish jobs
(fill Bilibili's / Xiaohongshu's page in a browser window; upload to YouTube)."""
from __future__ import annotations

import html

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from . import autopub as AP
from . import publish as PB
from . import youtube as YT
from .i18n import AppError, req_lang, t
from .jobs import JOBS, new_job, run_job
from .projects import pdir

router = APIRouter()


async def _body(request: Request) -> dict:
    b = await request.json() if await request.body() else {}
    return b if isinstance(b, dict) else {}


@router.get("/api/autopub/accounts")
def api_accounts():
    """Per site: signed in, the account name, when it was last checked; YouTube: also whether the OAuth client file
    is there; busy: which sites have a window or upload running (site -> job id)."""
    return AP.accounts()


@router.post("/api/autopub/{platform}/login")
def api_login(platform: str, request: Request):
    """Open the site's sign-in page in its own browser window; the job ends when the user has signed in."""
    AP._platform(platform, browser=True)
    job = new_job("autopub", "", req_lang(request))
    AP.claim(platform, job["id"])
    run_job(job, AP.task_login, platform)
    return {"job": job["id"]}


@router.post("/api/autopub/{platform}/check")
async def api_check(platform: str):
    return await run_in_threadpool(AP.check, platform)


@router.post("/api/autopub/{platform}/logout")
async def api_logout(platform: str):
    return await run_in_threadpool(AP.logout, platform)


@router.post("/api/autopub/yt/client")
async def api_yt_client(request: Request):
    """The OAuth client JSON file from Google Cloud, sent as the request body."""
    raw = await request.body()
    if len(raw) > 64 * 1024:
        raise AppError("yt.badClient")
    return {**AP.accounts(), "yt": YT.save_client(raw)}


@router.get("/api/autopub/yt/auth")
def api_yt_auth(request: Request):
    """Google's consent page; the page opens it in a small window."""
    return {"url": YT.auth_url(str(request.base_url))}


@router.get(YT.CALLBACK, response_class=HTMLResponse)
async def api_yt_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    """Google sends the user back here; the small window tells the app's page and closes."""
    lang = req_lang(request)
    if error:
        ok, msg = False, t("yt.authDenied", lang, msg=error[:100])
    else:
        try:
            st = await run_in_threadpool(YT.finish_auth, state, code)
            ok, msg = True, t("yt.connected", lang, name=st.get("name") or "YouTube")
        except AppError as e:
            ok, msg = False, e.text(lang)
    color = "#1a7f37" if ok else "#b42318"
    return f"""<!doctype html><meta charset="utf-8"><title>YouTube</title>
<body style="font:15px system-ui,sans-serif;padding:32px;color:#222">
<p style="color:{color};font-weight:600">{html.escape(msg)}</p><p>{html.escape(t("yt.closeWindow", lang))}</p>
<script>
try {{ window.opener && window.opener.postMessage({{ ytAuth: {"true" if ok else "false"} }}, location.origin); }} catch (e) {{}}
{"setTimeout(() => window.close(), 1500);" if ok else ""}
</script></body>"""


@router.get("/api/projects/{pid}/autopub")
def api_assets(pid: str):
    """Exported videos, exported covers, whether the video is portrait, and the publish records."""
    pdir(pid)
    return AP.assets(pid)


@router.post("/api/projects/{pid}/autopub/{platform}")
async def api_publish(pid: str, platform: str, request: Request):
    """{video, cover: 4x3 | 16x9 | none, schedule: ISO time or "", ai} and for YouTube {privacy, category,
    title_mode: both | zh, synthetic}. Bilibili / Xiaohongshu: a window opens and fills the page; YouTube: uploads."""
    pdir(pid)
    AP._platform(platform)
    b = await _body(request)
    opts = {k: b.get(k) for k in ("video", "cover", "schedule", "ai", "privacy", "category", "title_mode", "synthetic")}
    lang = req_lang(request)
    # Check what can be checked now, so mistakes show at once instead of in the job
    if platform == "yt":
        YT.build_body(PB.load(pid)["yt"], opts)
        AP._video(pid, opts.get("video"))
        if not YT.status()["ok"]:
            raise AppError("yt.notConnected")
    else:
        AP.content(pid, platform, opts)
    job = new_job("autopub", pid, lang)
    job["platform"] = platform
    AP.claim(platform, job["id"])
    if platform == "yt":
        run_job(job, AP.task_youtube, pid, opts)
    else:
        run_job(job, AP.task_fill, pid, platform, opts)
    return {"job": job["id"]}


@router.post("/api/autopub/jobs/{jid}/cancel")
def api_cancel(jid: str):
    """Stop: closes the window (nothing is posted) or stops the YouTube upload."""
    if jid in JOBS and JOBS[jid].get("kind") == "autopub":
        JOBS[jid]["cancel"] = True
    return {"ok": True}
