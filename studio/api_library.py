"""Web API for libraries (/api/libraries/...): footage batches and reference videos, including shot understanding."""
from __future__ import annotations

import re
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import library as L
from . import templates as T
from . import understand as U
from .i18n import AppError, req_lang, t
from .jobs import JOBS, new_job, run_job

router = APIRouter()


@router.get("/api/libraries")
def api_libraries(kind: str = "footage"):
    """kind: footage (shoot batches) or reference (hit videos for style templates)."""
    return L.list_libraries(kind)


@router.post("/api/libraries")
async def api_library_new(request: Request):
    """{name, kind}: kind is footage (default) or reference (one video, made into a style template)."""
    body = await request.json() if await request.body() else {}
    name = str(body.get("name") or "").strip() or t("library.defaultName", req_lang(request),
                                                     date=time.strftime("%Y-%m-%d %H:%M"))
    return L.create_library(name, str(body.get("kind") or "footage"))


@router.get("/api/libraries/{lid}")
def api_library(lid: str):
    lib = L.load_library(lid)
    lib["job"] = L.running_job(lid)
    lib["understand_job"] = L.running_job(lid, "understand")
    lib["template_job"] = L.running_job(lid, "template")
    lib["plan_job"] = L.running_job(lid, "plan")
    lib["render_job"] = L.running_job(lid, "render")
    if L.kind_of(lib) == "reference":
        lib["stats"] = T.ref_stats(lib)
        if not T.template_exists(lib.get("template")):
            lib["template"] = None   # the template was deleted
    return lib


@router.put("/api/libraries/{lid}")
async def api_library_save(lid: str, request: Request):
    body = await request.json()

    def change(lib):
        if "name" in body and str(body["name"]).strip():
            lib["name"] = str(body["name"]).strip()
        if "asr" in body:
            lib["asr"] = bool(body["asr"])
    L.ldir(lid)
    L.update_library(lid, change)
    return {"ok": True}


@router.delete("/api/libraries/{lid}")
def api_library_delete(lid: str):
    L.delete_library(lid)
    return {"ok": True}


@router.post("/api/libraries/{lid}/files")
async def api_library_upload(lid: str, request: Request, name: str):
    d = L.ldir(lid)
    tmp = d / "src" / f"upload_{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return L.add_source(lid, name, tmp)


@router.delete("/api/libraries/{lid}/files/{sid}")
def api_library_remove(lid: str, sid: str):
    L.remove_source(lid, sid)
    return {"ok": True}


@router.post("/api/libraries/{lid}/files/{sid}/discard")
def api_library_discard(lid: str, sid: str):
    """Delete the video file itself but keep its analysis (shots, keyframes, speech, tags)."""
    L.discard_media(lid, sid)
    return {"ok": True}


@router.post("/api/libraries/{lid}/analyze")
def api_library_analyze(lid: str, request: Request):
    """Start analyzing the files that haven't been yet (or return the job that's already running)."""
    L.ldir(lid)
    jid = L.running_job(lid)
    if jid:
        return JOBS[jid]
    job = new_job("library", lid, req_lang(request))
    run_job(job, L.task_analyze, lid)
    return job


@router.put("/api/libraries/{lid}/shots/{shot}")
async def api_shot_save(lid: str, shot: str, request: Request):
    """{status: keep|exclude}, {must: bool} (must-use in edit plans) and/or {tags: {...}} (tags edited by hand)."""
    body = await request.json()
    L.ldir(lid)
    out = {"ok": True}
    if "status" in body:
        L.set_shot_status(lid, shot, str(body["status"]))
    if "must" in body:
        L.set_shot_must(lid, shot, bool(body["must"]))
    if "tags" in body:
        out["tags"] = U.edit_tags(lid, shot, body["tags"])
    return out


@router.get("/api/libraries/{lid}/understand/estimate")
def api_understand_estimate(lid: str, request: Request):
    """How many shots a run would look at and roughly what it costs. Fails early if no model/key is configured."""
    return U.estimate(lid, req_lang(request))


@router.post("/api/libraries/{lid}/understand")
async def api_understand(lid: str, request: Request):
    """Tag kept shots that have no tags yet, or the shots listed in {shots: [...]} (asked again on purpose)."""
    body = await request.json() if await request.body() else {}
    L.ldir(lid)
    jid = L.running_job(lid, "understand")
    if jid:
        return JOBS[jid]
    if L.running_job(lid):
        raise AppError("und.waitAnalysis", status=409)
    cfg = U.vision_config()   # raises a clear error now if the model or key isn't configured
    shots = [str(x) for x in body.get("shots") or []] or None
    job = new_job("understand", lid, req_lang(request))
    U.STOPS[job["id"]] = U.threading.Event()
    run_job(job, U.task_understand, lid, shots, cfg)
    return job


@router.post("/api/libraries/{lid}/understand/stop")
def api_understand_stop(lid: str):
    """Stops the batch's model job: shot understanding, making a template or making an edit plan."""
    for kind in ("understand", "template", "plan"):
        jid = L.running_job(lid, kind)
        if jid:
            U.stop_job(jid)
    return {"ok": True}


@router.get("/api/libraries/{lid}/media/{sid}")
def api_library_media(lid: str, sid: str):
    return FileResponse(L.media_file(lid, sid))


@router.get("/api/libraries/{lid}/kf/{name}")
def api_keyframe(lid: str, name: str):
    if not re.fullmatch(r"s\d{4,}_[abc]\.jpg", name):
        raise AppError("library.noShot", status=404)
    f = L.ldir(lid) / "kf" / name
    if not f.exists():
        raise AppError("library.noShot", status=404)
    # Keyframes never change once written, so the browser may keep them
    return FileResponse(f, headers={"Cache-Control": "max-age=86400"})
