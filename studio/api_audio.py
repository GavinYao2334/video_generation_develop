"""Web API for re-recorded lines and voice-over on a subtitle project (/api/projects/{pid}/takes, /peaks, /audio/...).

The list of takes belongs to the page (it is saved with the project, so undo covers it); these routes only turn a
recording into a processed take, process one again with other settings, and serve the files."""
from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from . import audio as AU
from .i18n import AppError
from .projects import load_project, pdir

router = APIRouter()


@router.get("/api/projects/{pid}/peaks")
def api_peaks(pid: str):
    """Waveform of the original sound: one value (0..255) per 10 ms, base64"""
    return AU.source_peaks(load_project(pid))


@router.post("/api/projects/{pid}/takes")
async def api_take(pid: str, request: Request, kind: str, ext: str = "webm", a: float = 0, b: float = 0,
                   at: float = 0, punch: float = 0, under: str = "duck", lo: float = 0, hi: float | None = None,
                   denoise: int = 1, match: int = 1, asr: int = 1):
    """A new recording (the request body is the file). kind=fix: re-recorded line a..b, punch = seconds into the
    recording where the line began, lo..hi = the room between the re-recorded lines around it. kind=voice:
    voice-over from `at`. Returns the processed take; the page adds it."""
    p = load_project(pid)
    data = await request.body()
    place = {"a": a, "b": b, "at": at, "punch": punch, "under": under, "lo": lo, "hi": hi}
    opts = {"denoise": denoise, "match": match, "asr": asr}
    return await run_in_threadpool(AU.new_take, p, kind, data, ext, place, opts)


@router.post("/api/projects/{pid}/takes/process")
async def api_take_process(pid: str, request: Request):
    """Process a take again from its recording: {take, opts}. Returns the take with its new file."""
    p = load_project(pid)
    body = await request.json()
    take = body.get("take") or {}
    return await run_in_threadpool(AU.reprocess, p, take, dict(body.get("opts") or {}))


@router.get("/api/projects/{pid}/audio/{name}")
def api_audio_file(pid: str, name: str):
    if not re.fullmatch(r"t\d{2,4}_\d+\.wav", name):
        raise AppError("take.bad", status=404)
    f = pdir(pid) / "audio" / name
    if not f.exists():
        raise AppError("take.bad", status=404)
    # The name changes whenever the sound does, so the browser may keep it
    return FileResponse(f, media_type="audio/wav", headers={"Cache-Control": "max-age=31536000, immutable"})
