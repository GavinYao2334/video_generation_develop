"""Subtitle project storage: workspace/projects/<id>/ holds the source video, preview copy, project.json, words.json, output/."""
from __future__ import annotations

import json
import re
from pathlib import Path

import subtitle as core

from .config import ROOT, WORKSPACE
from .i18n import AppError
from .jobs import say
from .media import ffmpeg_progress, qsv_available, video_encoder_args

WORK = WORKSPACE / "projects"
WORK.mkdir(parents=True, exist_ok=True)
STYLES_FILE = ROOT / "styles.json"


def pdir(pid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        raise AppError("project.notFound", status=404)
    d = WORK / pid
    if not d.exists():
        raise AppError("project.notFound", status=404)
    return d


def load_project(pid: str) -> dict:
    return json.loads((pdir(pid) / "project.json").read_text(encoding="utf-8"))


def save_project(p: dict) -> None:
    f = WORK / p["id"] / "project.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def load_styles() -> dict:
    return json.loads(STYLES_FILE.read_text(encoding="utf-8"))


def default_style() -> dict:
    s = dict(next(iter(load_styles().values())))
    s.pop("说明", None)
    return s


def media_path(p: dict) -> Path:
    d = WORK / p["id"]
    proxy = d / "proxy.mp4"
    return proxy if p.get("proxy_ready") else d / p["source"]


def cues_objs(p: dict) -> list[core.Cue]:
    return [core.Cue(float(c["start"]), float(c["end"]), str(c["text"]), str(c.get("en") or ""))
            for c in sorted(p["cues"], key=lambda c: c["start"]) if str(c["text"]).strip() or str(c.get("en") or "").strip()]


def sub_lang(p: dict) -> str:
    """Which subtitles show (style "lang"): zh, en or both."""
    lang = (p.get("style") or {}).get("lang", "zh")
    return lang if lang in core.SUB_LANGS else "zh"


def en_first(p: dict) -> bool:
    """Bilingual subtitles with the English line on top (style "en_first")."""
    return sub_lang(p) == "both" and bool((p.get("style") or {}).get("en_first"))


def out_name(p: dict, ext: str) -> str:
    stem = Path(p["name"]).stem
    stem = re.sub(r'[\\/:*?"<>|]', "_", stem)
    return f"{stem}{ext}"


def task_proxy(job: dict, pid: str) -> None:
    p = load_project(pid)
    d = WORK / pid
    say(job, "proxy.making")
    long_side = 1280
    fmt = "nv12" if qsv_available() else "yuv420p"
    vf = f"scale='if(gt(iw,ih),min({long_side},iw),-2)':'if(gt(iw,ih),-2,min({long_side},ih))',format={fmt}"
    tmp = d / "proxy.tmp.mp4"
    # -g 30: one keyframe per second, so seeking past cut ranges during preview is faster
    ffmpeg_progress(["ffmpeg", "-y", "-i", str(d / p["source"]), "-vf", vf,
                     *video_encoder_args("fast", 26), "-g", "30", "-c:a", "aac", "-b:a", "128k",
                     "-movflags", "+faststart", str(tmp)], p["meta"]["duration"], job, 0, 1)
    tmp.replace(d / "proxy.mp4")
    p = load_project(pid)
    p["proxy_ready"] = True
    save_project(p)
