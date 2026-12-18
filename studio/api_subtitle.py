"""Web API for subtitle editing (/api/meta, /api/projects/..., /api/hotwords, /api/styles)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

import subtitle as core

from .asr import MODEL_STATE, cues_from_words, task_transcribe
from .audio import clean_audio
from .config import ROOT
from .cutting import cut_suffix, is_cut, keep_segments, project_fps, remap_cues, task_export
from .i18n import AppError, req_lang
from .jobs import JOBS, new_job, run_job
from .media import needs_proxy, probe, qsv_available
from .projects import (STYLES_FILE, WORK, cues_objs, default_style, load_project, load_styles, media_path,
                       en_first, out_name, pdir, save_project, sub_lang, task_proxy)

router = APIRouter()

# Chinese fonts that ship with Windows: (display name, font name used by ASS/CSS, font file)
FONTS = [
    ("微软雅黑", "Microsoft YaHei", "msyh.ttc"),
    ("黑体", "SimHei", "simhei.ttf"),
    ("等线", "DengXian", "Deng.ttf"),
    ("楷体", "KaiTi", "simkai.ttf"),
    ("仿宋", "FangSong", "simfang.ttf"),
    ("宋体", "SimSun", "simsun.ttc"),
]


@router.get("/api/meta")
def api_meta():
    fdir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    fonts = [{"label": lb, "name": nm} for lb, nm, f in FONTS if (fdir / f).exists()]
    return {"fonts": fonts, "styles": load_styles(), "model": MODEL_STATE["status"],
            "qsv": qsv_available()}


@router.get("/api/projects")
def api_projects():
    out = []
    for d in sorted(WORK.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        f = d / "project.json"
        if f.exists():
            p = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": p["id"], "name": p["name"], "created": p["created"],
                        "cues": len(p.get("cues", [])), "duration": p["meta"]["duration"]})
    return out


@router.post("/api/upload")
async def api_upload(request: Request, name: str):
    pid = uuid.uuid4().hex[:10]
    d = WORK / pid
    d.mkdir(parents=True)
    ext = Path(name).suffix.lower() or ".mp4"
    src = d / f"source{ext}"
    try:
        with open(src, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        meta = probe(src)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        raise AppError("upload.unreadable", detail=e if isinstance(e, AppError) else str(e)) from None
    p = {"id": pid, "name": name, "source": src.name, "created": time.time(), "meta": meta,
         "cues": [], "style": default_style(), "max_chars": 14, "proxy_ready": False}
    save_project(p)
    resp = {"project": p, "job": None}
    if needs_proxy(meta):
        job = new_job("proxy", pid, req_lang(request))
        run_job(job, task_proxy, pid)
        resp["job"] = job
    return resp


@router.get("/api/projects/{pid}")
def api_project(pid: str):
    p = load_project(pid)
    project_fps(p)   # older projects never stored the frame rate; the seek bar needs it to step and cut on whole frames
    # Include per-character timestamps (start/end only); the front end uses them to find pauses
    wf = pdir(pid) / "words.json"
    if wf.exists():
        words = json.loads(wf.read_text(encoding="utf-8"))
        p["words"] = [[round(u["start"], 3), round(u["end"], 3)] for s in words["sentences"] for u in s]
    else:
        p["words"] = []
    return p


def clean_ranges(rs, dur: float) -> list[list[float]]:
    out = []
    for r in rs or []:
        a, b = max(0.0, float(r[0])), min(dur, float(r[1]))
        if b > a:
            out.append([round(a, 3), round(b, 3)])
    return sorted(out)


def clean_points(xs, dur: float) -> list[float]:
    """Split points on the timeline (seconds inside the video), sorted, without repeats."""
    out = set()
    for x in (xs or [])[:5000]:
        try:
            v = float(x)
        except (TypeError, ValueError):
            continue
        if 0 < v < dur:
            out.add(round(v, 4))
    return sorted(out)


def clean_cue(c: dict, old: list[dict]) -> dict:
    """One subtitle line from the editor. English (en, and en_from = the Chinese it was translated from) is kept
    when the editor sends it; a line the editor sends without the en key keeps the saved translation of the same
    line, so a save from a page that hasn't seen a just-finished translation doesn't wipe it."""
    out = {"start": round(float(c["start"]), 3), "end": round(float(c["end"]), 3), "text": str(c["text"])}
    if "en" in c:
        src = c
    else:
        src = next((o for o in old if abs(o["start"] - out["start"]) < 0.002 and o["text"] == out["text"]), {})
    if src.get("en"):
        out["en"] = str(src["en"])[:500]
        out["en_from"] = str(src.get("en_from") or "")[:500]
    return out


@router.put("/api/projects/{pid}")
async def api_save(pid: str, request: Request):
    body = await request.json()
    p = load_project(pid)
    if "cues" in body:
        p["cues"] = [clean_cue(c, p["cues"]) for c in body["cues"]]
    if "edit" in body:
        e, dur = body["edit"], float(p["meta"]["duration"])
        p["edit"] = {"cuts": clean_ranges(e.get("cuts"), dur),
                     "pause": dict(e.get("pause") or {}),
                     "removed": clean_ranges(e.get("removed"), dur),
                     "splits": clean_points(e.get("splits"), dur),   # split points (marks only; cuts are "cuts")
                     # edit suggestions (review.py) the person chose to ignore
                     "ignored": [str(x)[:20] for x in (e.get("ignored") or [])][:5000]}
    if "audio" in body:   # re-recorded lines, voice-over, muted ranges (audio.py)
        p["audio"] = clean_audio(body["audio"], p)
    if "style" in body:
        p["style"] = body["style"]
    if "name" in body:
        p["name"] = str(body["name"])
    save_project(p)
    return {"ok": True}


@router.delete("/api/projects/{pid}")
def api_delete(pid: str):
    shutil.rmtree(pdir(pid))
    return {"ok": True}


@router.get("/api/projects/{pid}/media")
def api_media(pid: str):
    p = load_project(pid)
    return FileResponse(media_path(p))


@router.post("/api/projects/{pid}/transcribe")
async def api_transcribe(pid: str, request: Request):
    body = await request.json() if await request.body() else {}
    load_project(pid)
    job = new_job("transcribe", pid, req_lang(request))
    run_job(job, task_transcribe, pid, float(body.get("max_chars", 14)))
    return job


@router.post("/api/projects/{pid}/resplit")
async def api_resplit(pid: str, request: Request):
    body = await request.json()
    if not (pdir(pid) / "words.json").exists():
        raise AppError("resplit.noWords")
    p = load_project(pid)
    p["max_chars"] = float(body.get("max_chars", 14))
    p["cues"] = cues_from_words(pid, p["max_chars"])
    save_project(p)
    return p


@router.post("/api/projects/{pid}/export")
async def api_export(pid: str, request: Request):
    body = await request.json()
    load_project(pid)
    if any(j["project"] == pid and j["kind"] == "export" and j["status"] == "running" for j in JOBS.values()):
        raise AppError("export.busy", status=409)
    mode = body.get("mode", "fast")
    quality = int(body.get("quality", 20 if mode == "fast" else 18))
    job = new_job("export", pid, req_lang(request))
    run_job(job, task_export, pid, mode, quality, bool(body.get("burn", True)))
    return job


@router.get("/api/projects/{pid}/srt")
def api_srt(pid: str, request: Request, timeline: str = "cut"):
    """timeline=cut: aligned to the cut video (default); timeline=source: aligned to the original video."""
    p = load_project(pid)
    cues, keep = cues_objs(p), keep_segments(p)
    name = out_name(p, ".srt")
    if timeline == "cut" and is_cut(p, keep):
        cues = remap_cues(cues, keep)
        name = out_name(p, cut_suffix(True, req_lang(request)) + ".srt")
    with tempfile.NamedTemporaryFile(suffix=".srt", delete=False) as f:
        tmp = Path(f.name)
    core.write_srt(cues, tmp, sub_lang(p), en_first(p))
    data = tmp.read_bytes()
    tmp.unlink()
    return Response(data, media_type="application/x-subrip",
                    headers={"Content-Disposition": _disposition(name)})


@router.get("/api/projects/{pid}/output")
def api_output(pid: str):
    p = load_project(pid)
    if not p.get("last_export"):
        raise AppError("export.none", status=404)
    f = pdir(pid) / "output" / p["last_export"]["file"]
    return FileResponse(f, headers={"Content-Disposition": _disposition(f.name)})


def _disposition(name: str) -> str:
    return f"attachment; filename=\"export{Path(name).suffix}\"; filename*=UTF-8''{quote(name)}"


@router.post("/api/projects/{pid}/reveal")
def api_reveal(pid: str):
    p = load_project(pid)
    d = pdir(pid) / "output"
    f = d / p["last_export"]["file"] if p.get("last_export") else None
    if f and f.exists():
        subprocess.Popen(["explorer", "/select,", str(f)])
    else:
        d.mkdir(exist_ok=True)
        os.startfile(d)  # noqa: S606
    return {"ok": True}


@router.post("/api/projects/{pid}/frame")
async def api_frame(pid: str, request: Request):
    """Render the current frame with exactly the same FFmpeg/libass as the export, as an "exact preview"."""
    body = await request.json()
    p = load_project(pid)
    t = float(body["t"])
    style = body.get("style") or p["style"]
    cues = [core.Cue(0, 30, str(c["text"]), str(c.get("en") or "")) for c in body.get("cues", p["cues"])
            if float(c["start"]) <= t < float(c["end"])]
    d = pdir(pid)
    # "small": at most 768 px on the long side (the MCP server's get_frame: enough for a model to look at)
    small = ",scale='if(gt(iw,ih),min(768,iw),-2)':'if(gt(iw,ih),-2,min(768,ih))'" if body.get("small") else ""
    with tempfile.TemporaryDirectory() as td:
        ass = Path(td) / "f.ass"
        core.write_ass(cues, ass, (p["meta"]["w"], p["meta"]["h"]), style)
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str((d / p["source"]).resolve()),
                            "-frames:v", "1", "-vf", "setpts=PTS-STARTPTS,ass=f.ass" + small, "-q:v", "3",
                            "-f", "image2pipe", "-c:v", "mjpeg", "-"], cwd=td, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise HTTPException(500, r.stderr.decode("utf-8", "replace")[-500:])
    return Response(r.stdout, media_type="image/jpeg")


def render_still(pid: str, p: dict, t: float, subs: bool = False) -> tuple[bytes, float]:
    """One frame of the original at full size as PNG bytes, and the time its frame starts. t is just before the
    frame's start (the seek keeps the first frame at or after it); subs draws the subtitle on screen into it, as the
    export does. Used by "save this frame" and the cover maker (api_cover.py)."""
    t = min(max(0.0, t), max(0.0, float(p["meta"]["duration"]) - 0.001))
    fps = project_fps(p)
    at = round(t * fps + 0.25) / fps if fps else t   # start of the frame asked for: picks its subtitle, names the file
    vf = "setpts=PTS-STARTPTS"
    with tempfile.TemporaryDirectory() as td:
        if subs:
            cues = [core.Cue(0, 30, c.text, c.en) for c in cues_objs(p) if c.start <= at + 1e-3 < c.end]
            core.write_ass(cues, Path(td) / "f.ass", (p["meta"]["w"], p["meta"]["h"]), p["style"])
            vf += ",ass=f.ass"
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.4f}", "-i", str((pdir(pid) / p["source"]).resolve()),
                            "-frames:v", "1", "-vf", vf + ",format=rgb24", "-f", "image2pipe", "-c:v", "png", "-"],
                           cwd=td, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise HTTPException(500, r.stderr.decode("utf-8", "replace")[-500:])
    return r.stdout, at


@router.get("/api/projects/{pid}/still")
def api_still(pid: str, request: Request, t: float, subs: int = 0):
    """One frame of the original at full size as a PNG download, e.g. for a cover (see render_still)."""
    p = load_project(pid)
    png, at = render_still(pid, p, t, bool(subs))
    m, s = divmod(at, 60)
    tag = "帧" if req_lang(request) == "zh" else "frame"
    name = out_name(p, f"_{tag}_{int(m):02d}-{s:05.2f}.png")
    return Response(png, media_type="image/png", headers={"Content-Disposition": _disposition(name)})


@router.get("/api/hotwords")
def api_hotwords_get():
    f = ROOT / "hotwords.txt"
    c = ROOT / "corrections.txt"
    return {"hotwords": f.read_text(encoding="utf-8") if f.exists() else "",
            "corrections": c.read_text(encoding="utf-8") if c.exists() else ""}


@router.put("/api/hotwords")
async def api_hotwords_put(request: Request):
    body = await request.json()
    if "hotwords" in body:
        (ROOT / "hotwords.txt").write_text(body["hotwords"], encoding="utf-8")
    if "corrections" in body:
        (ROOT / "corrections.txt").write_text(body["corrections"], encoding="utf-8")
    return {"ok": True}


@router.put("/api/styles/{name}")
async def api_style_save(name: str, request: Request):
    style = await request.json()
    styles = load_styles()
    styles[name] = style
    STYLES_FILE.write_text(json.dumps(styles, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True}
