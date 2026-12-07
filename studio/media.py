"""FFmpeg / ffprobe 封装：读视频信息、选编码器、带进度地运行 ffmpeg。"""
from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

import subtitle as core

# 浏览器能直接播放的视频编码；其他(如部分手机的 HEVC/10bit)会自动转一份预览副本
PLAYABLE = {"h264", "vp8", "vp9", "av1"}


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


def needs_proxy(meta: dict) -> bool:
    return meta["vcodec"] not in PLAYABLE or "10" in meta["pix_fmt"] or "12" in meta["pix_fmt"]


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
