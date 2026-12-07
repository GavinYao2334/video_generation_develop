r"""
字幕工作台：本地网页 app

启动:  .venv\Scripts\python.exe app.py      然后浏览器打开 http://127.0.0.1:8765
只监听本机地址，视频不会离开这台电脑。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import subtitle as core

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "workspace" / "projects"
WORK.mkdir(parents=True, exist_ok=True)
core.ensure_user_files()
STYLES_FILE = ROOT / "styles.json"
HOST, PORT = "127.0.0.1", 8765

# 浏览器能直接播放的视频编码；其他(如部分手机的 HEVC/10bit)会自动转一份预览副本
PLAYABLE = {"h264", "vp8", "vp9", "av1"}

# Windows 自带的中文字体：(显示名, ASS/CSS 用的字体名, 字体文件)
FONTS = [
    ("微软雅黑", "Microsoft YaHei", "msyh.ttc"),
    ("黑体", "SimHei", "simhei.ttf"),
    ("等线", "DengXian", "Deng.ttf"),
    ("楷体", "KaiTi", "simkai.ttf"),
    ("仿宋", "FangSong", "simfang.ttf"),
    ("宋体", "SimSun", "simsun.ttc"),
]

app = FastAPI(title="字幕工作台")


# ----------------------------------------------------------------------------
# 后台任务
# ----------------------------------------------------------------------------
JOBS: dict[str, dict] = {}
MODEL_LOCK = threading.Lock()
MODEL_STATE = {"status": "idle"}  # idle / loading / ready / error


def new_job(kind: str, pid: str) -> dict:
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "project": pid, "status": "running",
           "progress": 0.0, "message": "准备中…", "error": None, "started": time.time()}
    JOBS[jid] = job
    return job


def run_job(job: dict, fn, *args) -> None:
    def wrapper():
        try:
            fn(job, *args)
            job["status"], job["progress"] = "done", 1.0
        except Exception as e:  # noqa: BLE001
            job["status"], job["error"] = "error", str(e)
            job["message"] = "出错了"
    threading.Thread(target=wrapper, daemon=True).start()


def ensure_model() -> None:
    with MODEL_LOCK:
        if MODEL_STATE["status"] == "ready":
            return
        MODEL_STATE["status"] = "loading"
        try:
            core.get_model()
            MODEL_STATE["status"] = "ready"
        except Exception:
            MODEL_STATE["status"] = "error"
            raise


# ----------------------------------------------------------------------------
# 项目存储
# ----------------------------------------------------------------------------
def pdir(pid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        raise HTTPException(404, "项目不存在")
    d = WORK / pid
    if not d.exists():
        raise HTTPException(404, "项目不存在")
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


def probe(video: Path) -> dict:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=index,codec_type,codec_name,pix_fmt,width,height",
         "-of", "json", str(video)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    info = json.loads(r.stdout or "{}")
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v:
        raise ValueError("文件里没有视频画面")
    w, h = core.probe_size(video)
    return {
        "w": w, "h": h,
        "duration": float(info.get("format", {}).get("duration", 0) or 0),
        "vcodec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt", ""),
        "acodec": a.get("codec_name") if a else None,
        "fps": video_fps(video),
    }


def needs_proxy(meta: dict) -> bool:
    return meta["vcodec"] not in PLAYABLE or "10" in meta["pix_fmt"] or "12" in meta["pix_fmt"]


def media_path(p: dict) -> Path:
    d = WORK / p["id"]
    proxy = d / "proxy.mp4"
    return proxy if p.get("proxy_ready") else d / p["source"]


# ----------------------------------------------------------------------------
# FFmpeg 进度
# ----------------------------------------------------------------------------
_QSV_OK: bool | None = None


def qsv_available() -> bool:
    global _QSV_OK
    if _QSV_OK is None:
        r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=320x240:d=0.2",
                            "-c:v", "h264_qsv", "-f", "null", "-"], capture_output=True)
        _QSV_OK = r.returncode == 0
    return _QSV_OK


def video_encoder_args(mode: str, quality: int) -> list[str]:
    """mode: fast(英特尔核显硬件编码) / quality(CPU x264)。quality: 数值越小越清晰。"""
    if mode == "fast" and qsv_available():
        return ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", str(quality), "-look_ahead", "0"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(quality), "-pix_fmt", "yuv420p"]


def ffmpeg_progress(cmd: list[str], duration: float, job: dict, lo: float, hi: float, cwd: Path | None = None):
    """运行 ffmpeg 并把进度写进 job(范围 lo~hi)。"""
    cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats", "-loglevel", "error"] + cmd[1:]
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    err: list[str] = []
    threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True).start()
    for line in proc.stdout:
        if line.startswith("out_time_us=") and duration > 0:
            try:
                t = int(line.split("=")[1]) / 1e6
            except ValueError:
                continue
            job["progress"] = lo + (hi - lo) * max(0.0, min(1.0, t / duration))
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("FFmpeg 出错：" + "".join(err)[-800:])


# ----------------------------------------------------------------------------
# 任务实现
# ----------------------------------------------------------------------------
def task_proxy(job: dict, pid: str) -> None:
    p = load_project(pid)
    d = WORK / pid
    job["message"] = "生成预览副本(视频格式浏览器播不了)…"
    long_side = 1280
    fmt = "nv12" if qsv_available() else "yuv420p"
    vf = f"scale='if(gt(iw,ih),min({long_side},iw),-2)':'if(gt(iw,ih),-2,min({long_side},ih))',format={fmt}"
    tmp = d / "proxy.tmp.mp4"
    # -g 30：每秒一个关键帧，剪辑预览跳过剪掉的片段时 seek 更快
    ffmpeg_progress(["ffmpeg", "-y", "-i", str(d / p["source"]), "-vf", vf,
                     *video_encoder_args("fast", 26), "-g", "30", "-c:a", "aac", "-b:a", "128k",
                     "-movflags", "+faststart", str(tmp)], p["meta"]["duration"], job, 0, 1)
    tmp.replace(d / "proxy.mp4")
    p = load_project(pid)
    p["proxy_ready"] = True
    save_project(p)


def split_opts(max_chars: float) -> SimpleNamespace:
    return SimpleNamespace(max_chars=max_chars, min_chars=4, min_dur=0.8, keep_punct=False)


def cues_from_words(pid: str, max_chars: float) -> list[dict]:
    words = json.loads((WORK / pid / "words.json").read_text(encoding="utf-8"))
    sentences = [[core.Unit(**u) for u in s] for s in words["sentences"]]
    cues = core.build_cues(sentences, split_opts(max_chars))
    core.apply_corrections(cues, core.load_corrections(ROOT / "corrections.txt"))
    return [asdict(c) for c in cues]


def task_transcribe(job: dict, pid: str, max_chars: float) -> None:
    p = load_project(pid)
    d = WORK / pid
    if MODEL_STATE["status"] != "ready":
        job["message"] = "加载识别模型(首次约 20 秒)…"
    job["progress"] = 0.05
    ensure_model()
    job["message"], job["progress"] = "提取音频…", 0.4
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        core.extract_audio(d / p["source"], wav)
        job["message"], job["progress"] = "识别语音…", 0.55
        with MODEL_LOCK:
            sentences = core.recognize(wav, core.load_hotwords(ROOT / "hotwords.txt"))
    (d / "words.json").write_text(json.dumps(
        {"source": p["name"], "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False), encoding="utf-8")
    job["message"], job["progress"] = "断句…", 0.9
    p = load_project(pid)
    p["cues"] = cues_from_words(pid, max_chars)
    p["max_chars"] = max_chars
    save_project(p)
    job["message"] = f"完成，共 {len(p['cues'])} 条字幕"


def cues_objs(p: dict) -> list[core.Cue]:
    return [core.Cue(float(c["start"]), float(c["end"]), str(c["text"]))
            for c in sorted(p["cues"], key=lambda c: c["start"]) if str(c["text"]).strip()]


# ----------------------------------------------------------------------------
# 剪辑：project.json 里只记“剪掉哪些时间段”，原视频和字幕都不动，所以随时能恢复。
# 剪掉的区间由前端算好(文字剪辑 + 去停顿合并后)存在 edit.removed，这里只负责应用。
# ----------------------------------------------------------------------------
def video_fps(video: Path) -> float | None:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=avg_frame_rate,r_frame_rate", "-of", "json", str(video)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    s = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    for k in ("avg_frame_rate", "r_frame_rate"):
        num, _, den = str(s.get(k, "0/0")).partition("/")
        try:
            fps = float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            continue
        if 1 <= fps <= 240:
            return fps
    return None


def project_fps(p: dict) -> float | None:
    """帧率：老项目没存过就现查一次并记下来。"""
    if "fps" not in p["meta"]:
        p["meta"]["fps"] = video_fps(WORK / p["id"] / p["source"])
        save_project(p)
    return p["meta"]["fps"]


def keep_segments(p: dict) -> list[tuple[float, float]]:
    """返回要保留的片段 [(开始, 结束), ...]（原视频时间）。没有剪辑时就是整段。
    剪切点对齐到视频帧边界：视频只能整帧剪、音频能精确到采样点，
    不对齐的话每一刀音画差几毫秒，剪几十刀就明显不同步了。"""
    keep = _keep_raw(p)
    fps = project_fps(p)
    if not fps:
        return keep
    out = []
    for a, b in keep:
        a2, b2 = round(a * fps) / fps, round(b * fps) / fps
        if b2 - a2 >= 1 / fps:
            out.append((a2, b2))
    return out


def _keep_raw(p: dict) -> list[tuple[float, float]]:
    dur = float(p["meta"]["duration"])
    removed = sorted((max(0.0, float(a)), min(dur, float(b)))
                     for a, b in p.get("edit", {}).get("removed", []))
    keep, t = [], 0.0
    for a, b in removed:
        if b <= a:
            continue
        if a - t > 0.05:
            keep.append((t, a))
        t = max(t, b)
    if dur - t > 0.05:
        keep.append((t, dur))
    return keep


def is_cut(p: dict, keep: list[tuple[float, float]]) -> bool:
    return not (len(keep) == 1 and keep[0][0] < 0.05 and keep[0][1] > p["meta"]["duration"] - 0.1)


def remap_cues(cues: list[core.Cue], keep: list[tuple[float, float]]) -> list[core.Cue]:
    """把字幕从原视频时间换算到剪辑后的时间；整条被剪掉的字幕直接丢弃。"""
    offsets, acc = [], 0.0
    for a, b in keep:
        offsets.append(acc)
        acc += b - a
    out = []
    for c in cues:
        pieces = [(max(c.start, a), min(c.end, b), a, off)
                  for (a, b), off in zip(keep, offsets) if min(c.end, b) > max(c.start, a)]
        if not pieces:
            continue
        s = pieces[0][0] - pieces[0][2] + pieces[0][3]
        e = pieces[-1][1] - pieces[-1][2] + pieces[-1][3]
        if e - s >= 0.1:
            out.append(core.Cue(s, e, c.text))
    return out


def cut_filter(keep: list[tuple[float, float]], has_audio: bool, video_tail: str, fps: float | None) -> str:
    """生成 FFmpeg 滤镜：把每个保留片段 trim 出来再 concat 起来。
    音频片段两端各加 10ms 淡入淡出，避免剪切点“咔哒”一声。"""
    n = len(keep)
    # 剪切点已对齐到帧时刻；视频的 trim 往前挪 1/4 帧，避免浮点误差多带或少带一帧
    eps = 0.25 / fps if fps else 0.0
    parts = [f"[0:v]split={n}" + "".join(f"[v{i}]" for i in range(n))]
    if has_audio:
        parts.append(f"[0:a]asplit={n}" + "".join(f"[a{i}]" for i in range(n)))
    joined = ""
    for i, (a, b) in enumerate(keep):
        parts.append(f"[v{i}]trim=start={max(0.0, a - eps):.6f}:end={b - eps:.6f},setpts=PTS-STARTPTS[tv{i}]")
        joined += f"[tv{i}]"
        if has_audio:
            fade = f",afade=t=in:d=0.01,afade=t=out:st={max(0.0, b - a - 0.01):.3f}:d=0.01" if b - a > 0.05 else ""
            parts.append(f"[a{i}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-STARTPTS{fade}[ta{i}]")
            joined += f"[ta{i}]"
    parts.append(f"{joined}concat=n={n}:v=1:a={1 if has_audio else 0}[vc]" + ("[aout]" if has_audio else ""))
    parts.append(f"[vc]{video_tail}[vout]")
    return ";\n".join(parts)


def out_name(p: dict, ext: str) -> str:
    stem = Path(p["name"]).stem
    stem = re.sub(r'[\\/:*?"<>|]', "_", stem)
    return f"{stem}{ext}"


def task_export(job: dict, pid: str, mode: str, quality: int, burn: bool) -> None:
    p = load_project(pid)
    d = WORK / pid
    out_dir = d / "output"
    out_dir.mkdir(exist_ok=True)
    keep = keep_segments(p)
    cut = is_cut(p, keep)
    if not keep:
        raise ValueError("整段视频都被剪掉了")
    if not burn and not cut:
        raise ValueError("没有剪辑也不烧录字幕，原视频就是结果，不需要导出")
    cues = cues_objs(p)
    if cut:
        cues = remap_cues(cues, keep)
    if burn and not cues:
        raise ValueError("没有字幕可烧录")
    out_len = sum(b - a for a, b in keep)

    ass = out_dir / "burn.ass"
    if cues:
        core.write_srt(cues, out_dir / out_name(p, ("_粗剪" if cut else "") + ".srt"))  # 和导出视频时间轴一致
    if burn:
        core.write_ass(cues, ass, (p["meta"]["w"], p["meta"]["h"]), p["style"])
    suffix = ("_粗剪" if cut else "") + (core.BURN_SUFFIX if burn else "")
    out = out_dir / out_name(p, f"{suffix}.mp4")
    tmp = out_dir / "export.tmp.mp4"
    acodec = p["meta"].get("acodec")
    hw = mode == "fast" and qsv_available()
    # 手机 10bit 视频要先转成 8bit，核显编码器只吃 nv12
    tail = (f"ass={ass.name}," if burn else "") + f"format={'nv12' if hw else 'yuv420p'}"
    src = str((d / p["source"]).resolve())

    if cut:
        # 片段可能有几百个，滤镜写进文件，避免命令行超长
        script = out_dir / "cut_filter.txt"
        script.write_text(cut_filter(keep, bool(acodec), tail, p["meta"].get("fps")), encoding="utf-8")
        maps = ["-map", "[vout]"] + (["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"] if acodec else [])
        cmd = ["ffmpeg", "-y", "-i", src, "-/filter_complex", script.name, *maps]
        job["message"] = f"剪辑{'并烧录字幕' if burn else ''}中({'硬件加速' if hw else 'CPU 高画质'})，" \
                         f"{len(keep)} 个片段…"
    else:
        audio = ["-c:a", "copy"] if acodec in ("aac", "mp3") else (["-c:a", "aac", "-b:a", "192k"] if acodec else ["-an"])
        cmd = ["ffmpeg", "-y", "-i", src, "-vf", tail, *audio]
        job["message"] = f"烧录中({'硬件加速' if hw else 'CPU 高画质'})…"
    t0 = time.time()
    ffmpeg_progress([*cmd, *video_encoder_args(mode, quality), "-movflags", "+faststart", str(tmp.resolve())],
                    out_len, job, 0, 1, cwd=out_dir)
    tmp.replace(out)
    job["message"] = f"导出完成，用时 {time.time() - t0:.0f} 秒"
    job["output"] = out.name
    p = load_project(pid)
    p["last_export"] = {"file": out.name, "time": time.time()}
    save_project(p)


# ----------------------------------------------------------------------------
# API
# ----------------------------------------------------------------------------
@app.get("/api/meta")
def api_meta():
    fdir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    fonts = [{"label": lb, "name": nm} for lb, nm, f in FONTS if (fdir / f).exists()]
    return {"fonts": fonts, "styles": load_styles(), "model": MODEL_STATE["status"],
            "qsv": qsv_available()}


@app.get("/api/projects")
def api_projects():
    out = []
    for d in sorted(WORK.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        f = d / "project.json"
        if f.exists():
            p = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": p["id"], "name": p["name"], "created": p["created"],
                        "cues": len(p.get("cues", [])), "duration": p["meta"]["duration"]})
    return out


@app.post("/api/upload")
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
        raise HTTPException(400, f"无法读取这个视频：{e}")
    p = {"id": pid, "name": name, "source": src.name, "created": time.time(), "meta": meta,
         "cues": [], "style": default_style(), "max_chars": 14, "proxy_ready": False}
    save_project(p)
    resp = {"project": p, "job": None}
    if needs_proxy(meta):
        job = new_job("proxy", pid)
        run_job(job, task_proxy, pid)
        resp["job"] = job
    return resp


@app.get("/api/projects/{pid}")
def api_project(pid: str):
    p = load_project(pid)
    # 附带逐字时间戳(只要开始/结束)，前端用它找说话停顿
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


@app.put("/api/projects/{pid}")
async def api_save(pid: str, request: Request):
    body = await request.json()
    p = load_project(pid)
    if "cues" in body:
        p["cues"] = [{"start": round(float(c["start"]), 3), "end": round(float(c["end"]), 3),
                      "text": str(c["text"])} for c in body["cues"]]
    if "edit" in body:
        e, dur = body["edit"], float(p["meta"]["duration"])
        p["edit"] = {"cuts": clean_ranges(e.get("cuts"), dur),
                     "pause": dict(e.get("pause") or {}),
                     "removed": clean_ranges(e.get("removed"), dur)}
    if "style" in body:
        p["style"] = body["style"]
    if "name" in body:
        p["name"] = str(body["name"])
    save_project(p)
    return {"ok": True}


@app.delete("/api/projects/{pid}")
def api_delete(pid: str):
    shutil.rmtree(pdir(pid))
    return {"ok": True}


@app.get("/api/projects/{pid}/media")
def api_media(pid: str):
    p = load_project(pid)
    return FileResponse(media_path(p))


@app.post("/api/projects/{pid}/transcribe")
async def api_transcribe(pid: str, request: Request):
    body = await request.json() if await request.body() else {}
    load_project(pid)
    job = new_job("transcribe", pid)
    run_job(job, task_transcribe, pid, float(body.get("max_chars", 14)))
    return job


@app.post("/api/projects/{pid}/resplit")
async def api_resplit(pid: str, request: Request):
    body = await request.json()
    if not (pdir(pid) / "words.json").exists():
        raise HTTPException(400, "还没有识别结果")
    p = load_project(pid)
    p["max_chars"] = float(body.get("max_chars", 14))
    p["cues"] = cues_from_words(pid, p["max_chars"])
    save_project(p)
    return p


@app.post("/api/projects/{pid}/export")
async def api_export(pid: str, request: Request):
    body = await request.json()
    load_project(pid)
    if any(j["project"] == pid and j["kind"] == "export" and j["status"] == "running" for j in JOBS.values()):
        raise HTTPException(409, "这个视频正在导出")
    mode = body.get("mode", "fast")
    quality = int(body.get("quality", 20 if mode == "fast" else 18))
    job = new_job("export", pid)
    run_job(job, task_export, pid, mode, quality, bool(body.get("burn", True)))
    return job


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404)
    return JOBS[jid]


@app.get("/api/projects/{pid}/srt")
def api_srt(pid: str, timeline: str = "cut"):
    """timeline=cut：对齐剪辑后的视频(默认)；timeline=source：对齐原视频。"""
    p = load_project(pid)
    cues, keep = cues_objs(p), keep_segments(p)
    name = out_name(p, ".srt")
    if timeline == "cut" and is_cut(p, keep):
        cues = remap_cues(cues, keep)
        name = out_name(p, "_粗剪.srt")
    with tempfile.NamedTemporaryFile(suffix=".srt", delete=False) as f:
        tmp = Path(f.name)
    core.write_srt(cues, tmp)
    data = tmp.read_bytes()
    tmp.unlink()
    return Response(data, media_type="application/x-subrip",
                    headers={"Content-Disposition": _disposition(name)})


@app.get("/api/projects/{pid}/output")
def api_output(pid: str):
    p = load_project(pid)
    if not p.get("last_export"):
        raise HTTPException(404, "还没有导出")
    f = pdir(pid) / "output" / p["last_export"]["file"]
    return FileResponse(f, headers={"Content-Disposition": _disposition(f.name)})


def _disposition(name: str) -> str:
    from urllib.parse import quote
    return f"attachment; filename=\"export{Path(name).suffix}\"; filename*=UTF-8''{quote(name)}"


@app.post("/api/projects/{pid}/reveal")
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


@app.post("/api/projects/{pid}/frame")
async def api_frame(pid: str, request: Request):
    """用和导出完全相同的 FFmpeg/libass 渲染当前帧，作为“精确预览”。"""
    body = await request.json()
    p = load_project(pid)
    t = float(body["t"])
    style = body.get("style") or p["style"]
    cues = [core.Cue(0, 30, str(c["text"])) for c in body.get("cues", p["cues"])
            if float(c["start"]) <= t < float(c["end"]) and str(c["text"]).strip()]
    d = pdir(pid)
    with tempfile.TemporaryDirectory() as td:
        ass = Path(td) / "f.ass"
        core.write_ass(cues, ass, (p["meta"]["w"], p["meta"]["h"]), style)
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str((d / p["source"]).resolve()),
                            "-frames:v", "1", "-vf", "setpts=PTS-STARTPTS,ass=f.ass", "-q:v", "3",
                            "-f", "image2pipe", "-c:v", "mjpeg", "-"], cwd=td, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise HTTPException(500, r.stderr.decode("utf-8", "replace")[-500:])
    return Response(r.stdout, media_type="image/jpeg")


@app.get("/api/hotwords")
def api_hotwords_get():
    f = ROOT / "hotwords.txt"
    c = ROOT / "corrections.txt"
    return {"hotwords": f.read_text(encoding="utf-8") if f.exists() else "",
            "corrections": c.read_text(encoding="utf-8") if c.exists() else ""}


@app.put("/api/hotwords")
async def api_hotwords_put(request: Request):
    body = await request.json()
    if "hotwords" in body:
        (ROOT / "hotwords.txt").write_text(body["hotwords"], encoding="utf-8")
    if "corrections" in body:
        (ROOT / "corrections.txt").write_text(body["corrections"], encoding="utf-8")
    return {"ok": True}


@app.put("/api/styles/{name}")
async def api_style_save(name: str, request: Request):
    style = await request.json()
    styles = load_styles()
    styles[name] = style
    STYLES_FILE.write_text(json.dumps(styles, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True}


@app.exception_handler(HTTPException)
async def http_err(_, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")


def main() -> None:
    import uvicorn
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    # 后台预加载模型，第一次点“生成字幕”就不用等
    threading.Thread(target=lambda: _safe(ensure_model), daemon=True).start()
    url = f"http://{HOST}:{PORT}"
    print(f"字幕工作台已启动：{url}  (关闭这个窗口即退出)", flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


def _safe(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("模型加载失败：", e, flush=True)


if __name__ == "__main__":
    main()
