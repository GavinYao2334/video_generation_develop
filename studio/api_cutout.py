"""Web API for cutting the subject out of a cover picture (cutout.py). The models run in a worker thread; the page
shows what is picked as a mask, then asks for the cut, which becomes a new picture of the cover (c_*.png)."""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from . import cutout as CU
from .api_cover import FILE_RE, cover_dir
from .i18n import AppError, req_lang
from .llm import vision_config
from .projects import pdir

router = APIRouter()


async def _body(request: Request) -> dict:
    b = await request.json() if await request.body() else {}
    return b if isinstance(b, dict) else {}


def _src(pid: str, name) -> Path:
    """A frame or picture of this project's cover (not an exported cover)."""
    name = str(name or "")
    f = pdir(pid) / "cover" / name
    if not FILE_RE.fullmatch(name) or name.startswith("export_") or not f.is_file():
        raise AppError("cover.noFile", status=404)
    return f


@router.get("/api/cutout")
def api_cutout_status(request: Request):
    """Which ways of cutting work here, and roughly what asking in words costs (find is null and note says why
    when no vision model is set up)."""
    find = note = None
    try:
        find = CU.find_estimate(vision_config())
    except AppError as e:
        note = e.text(req_lang(request))
    return {**CU.status(), "find": find, "note": note}


@router.post("/api/projects/{pid}/cover/cutout/mask")
async def api_cutout_mask(pid: str, request: Request):
    """{src, mode: auto | pick, points: [[x, y, 1 | 0]], box: [x1, y1, x2, y2]}: the mask of what would be cut."""
    b = await _body(request)
    f = _src(pid, b.get("src"))
    mode = "auto" if b.get("mode") == "auto" else "pick"
    return await run_in_threadpool(CU.preview, f, mode, b.get("points"), b.get("box"))


@router.post("/api/projects/{pid}/cover/cutout/find")
async def api_cutout_find(pid: str, request: Request):
    """{src, text}: the box of what the words describe, from the vision model."""
    b = await _body(request)
    f = _src(pid, b.get("src"))
    text = " ".join(str(b.get("text") or "").split())[:100]
    if not text:
        raise AppError("cutout.needText")
    return await run_in_threadpool(CU.find_box, f, text, vision_config())


@router.post("/api/projects/{pid}/cover/cutout/apply")
async def api_cutout_apply(pid: str, request: Request):
    """{src, mode, points, box, fine}: cut it out as a new picture of the cover; returns {name, w, h, x, y} (x, y:
    where the cut sat in the source, so the page can keep it in place)."""
    b = await _body(request)
    f = _src(pid, b.get("src"))
    mode = "auto" if b.get("mode") == "auto" else "pick"
    name = f"c_{uuid.uuid4().hex[:12]}.png"
    return await run_in_threadpool(CU.apply, f, cover_dir(pid), name, mode, b.get("points"), b.get("box"),
                                   b.get("fine", True) is not False)
