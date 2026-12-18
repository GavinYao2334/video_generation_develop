r"""
Subtitle Studio: a local web app

Start:  .venv\Scripts\python.exe app.py      then open http://127.0.0.1:8765 in a browser
Listens on localhost only; videos never leave this computer.

This file only wires things together; the features live in studio/
  studio/api_subtitle.py  web API for subtitle editing
  studio/api_vlog.py      web API for vlog rough cuts     studio/vlog.py     clips -> shooting order -> one video
  studio/api_library.py   web API for the footage library   studio/library.py  shots, keyframes, quality
  studio/understand.py    shot tags from the vision model   studio/llm.py      model calls (OpenAI-compatible)
  studio/api_templates.py web API for style templates       studio/templates.py  reference video -> style template
  studio/api_plans.py     web API for edit plans            studio/director.py   edit plans from shots + template
  studio/api_render.py    web API for rendering, music      studio/render.py     plan version -> video -> subtitle project
  studio/api_review.py    web API for edit suggestions      studio/review.py     fillers, stutters, model review
  studio/api_autopub.py   web API for publishing            studio/autopub.py    Bilibili / Xiaohongshu pages, records
                                                            studio/youtube.py    YouTube Data API upload
  studio/api_proofread.py web API for proofread, translate  studio/proofread.py  AI proofreading, English subtitles
  studio/projects.py      project storage     studio/asr.py      speech recognition
  studio/cutting.py       cutting and export  studio/media.py    FFmpeg helpers
  studio/jobs.py          background jobs     studio/config.py   paths and model config (config.toml)
"""
from __future__ import annotations

import sys
import threading
import webbrowser

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import subtitle as core
from studio import config
from studio.api_agent import router as agent_router
from studio.api_audio import router as audio_router
from studio.api_autopub import router as autopub_router
from studio.api_cover import router as cover_router
from studio.api_publish import router as publish_router
from studio.api_cutout import router as cutout_router
from studio.api_subtitle import router as subtitle_router
from studio.api_vlog import router as vlog_router
from studio.asr import ensure_model
from studio.i18n import AppError, req_lang
from studio.jobs import JOBS

try:
    from studio.api_library import router as library_router
    from studio.api_templates import router as templates_router
    from studio.api_plans import router as plans_router
    from studio.api_render import router as render_router
    from studio.api_review import router as review_router
    from studio.api_proofread import router as proofread_router
except ImportError as _e:
    # Packages added for the footage library (OpenCV, PySceneDetect, Pillow, openai) aren't installed yet, e.g. after
    # updating the code without re-running pip. Subtitle editing keeps working; the library explains what to do.
    library_router, templates_router, plans_router, render_router = APIRouter(), APIRouter(), APIRouter(), APIRouter()
    review_router, proofread_router = APIRouter(), APIRouter()
    _missing = _e.name

    @library_router.api_route("/api/libraries{rest:path}", methods=["GET", "POST", "PUT", "DELETE"])
    @library_router.api_route("/api/templates{rest:path}", methods=["GET", "POST", "PUT", "DELETE"])
    @library_router.api_route("/api/music{rest:path}", methods=["GET", "POST", "DELETE"])
    @library_router.api_route("/api/projects/{pid}/review{rest:path}", methods=["GET", "POST", "DELETE"])
    @library_router.api_route("/api/projects/{pid}/fixes{rest:path}", methods=["GET", "POST", "DELETE"])
    @library_router.api_route("/api/projects/{pid}/translate{rest:path}", methods=["POST"])
    def _library_missing(rest: str, pid: str = ""):
        raise AppError("library.missingDeps", status=503, name=_missing)

core.ensure_user_files()
config.ensure_config()

app = FastAPI(title="字幕工作台")
app.include_router(subtitle_router)
app.include_router(audio_router)
app.include_router(cover_router)
app.include_router(publish_router)
app.include_router(autopub_router)
app.include_router(cutout_router)
app.include_router(vlog_router)
app.include_router(library_router)
app.include_router(templates_router)
app.include_router(plans_router)
app.include_router(render_router)
app.include_router(review_router)
app.include_router(proofread_router)
app.include_router(agent_router)


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404)
    return JOBS[jid]


@app.get("/api/llm")
def api_llm(request: Request):
    """Overview of the LLM config (provider, model, whether a key is set) - never the key itself."""
    return config.llm_status(req_lang(request))


@app.exception_handler(AppError)
async def app_err(request: Request, exc: AppError):
    """User-facing errors, translated into the language the page asked for."""
    return JSONResponse({"error": exc.text(req_lang(request))}, status_code=exc.status)


@app.exception_handler(HTTPException)
async def http_err(_, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


class FreshStatic(StaticFiles):
    """Web page files: the browser must check for a newer copy on every load (an unchanged file still comes from
    its cache via ETag). Without this it may keep an old script next to a newer one after an update."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/", FreshStatic(directory=config.ROOT / "web", html=True), name="web")


def main() -> None:
    import uvicorn
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    # Preload the model in the background so the first "generate subtitles" click doesn't have to wait
    threading.Thread(target=lambda: _safe(ensure_model), daemon=True).start()
    url = f"http://{config.HOST}:{config.PORT}"
    print(f"字幕工作台已启动 / Subtitle Studio is running: {url}", flush=True)
    print("关闭这个窗口即退出 / Close this window to quit", flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")


def _safe(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("模型加载失败 / Failed to load the model:", e, flush=True)


if __name__ == "__main__":
    main()
