"""Vlog rough cut: several clips from one outing, put in shooting order, joined into one video and opened in
subtitle editing (where lines and pauses are cut by text).

workspace/vlogs/<id>/
  vlog.json   the draft: name, clips (in the order they will be joined), which clips are used
  clips/      the uploaded files (c01.mov, c02.mp4, ...)
  thumbs/     one small picture per clip
  work/       temporary per-clip files while joining (deleted when done)

When a clip was shot, best source first:
  1. the file's own metadata (iPhone com.apple.quicktime.creationdate, else creation_time)
  2. a date and time in the file name (VID_20261208_143000, PXL_20261208_143000123, wx_camera_1733650000000, ...)
  3. the file's modified time, as the browser saw it
  4. the upload time

Joining:
  1. every clip becomes a file with identical parameters: the frame size and rate of the main footage, H.264,
     stereo PCM 48 kHz, a whole number of frames (clips of the other orientation are fitted over a blurred copy;
     clips without sound get silence)
  2. the files are joined without re-encoding (concat demuxer; PCM keeps the join sample-exact), sound -> AAC
  3. a new subtitle project with speech recognition; project["vlog"] keeps where each clip starts and ends
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .asr import cues_from_words, recognize_to
from .config import WORKSPACE
from .i18n import AppError, t
from .jobs import JOBS, say
from .media import ffmpeg_progress, probe
from .projects import WORK, default_style, save_project

VLOGS = WORKSPACE / "vlogs"
VLOGS.mkdir(parents=True, exist_ok=True)

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
LONG_MAX = 1920       # long side of the joined video
AR = 48000
FADE = 0.015          # audio fade at each clip's ends, avoids clicks at the joins
MAX_CHARS = 14        # subtitle characters per line, same default as subtitle editing
THUMB_LONG = 320
SEG_X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-color_range", "tv"]
# Every clip ends in limited ("TV") range: the join copies the first clip's range flag onto the whole file
TO_TV = "scale=out_range=tv,format=yuv420p"
TAKEN_SOURCES = ("meta", "name", "modified", "upload")

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(vid: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(vid, threading.Lock())


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def vdir(vid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", vid):
        raise AppError("vlog.notFound", status=404)
    d = VLOGS / vid
    if not (d / "vlog.json").exists():
        raise AppError("vlog.notFound", status=404)
    return d


def _read(vid: str) -> dict:
    return json.loads((vdir(vid) / "vlog.json").read_text(encoding="utf-8"))


def _write(v: dict) -> None:
    f = VLOGS / v["id"] / "vlog.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def load_vlog(vid: str) -> dict:
    with _lock(vid):
        return _read(vid)


def update_vlog(vid: str, fn) -> dict:
    """Load, change with fn(v), save - all under the draft's lock. Returns the saved draft."""
    with _lock(vid):
        v = _read(vid)
        fn(v)
        _write(v)
        return v


def create_vlog(name: str) -> dict:
    vid = uuid.uuid4().hex[:10]
    d = VLOGS / vid
    for sub in ("clips", "thumbs"):
        (d / sub).mkdir(parents=True)
    v = {"id": vid, "name": name, "created": time.time(), "sort": "time", "clips": [], "next": 1,
         "project": None, "merged": None}
    with _lock(vid):
        _write(v)
    return v


def project_exists(pid: str | None) -> bool:
    return bool(pid) and (WORK / pid / "project.json").exists()


def list_vlogs() -> list[dict]:
    out = []
    for d in sorted(VLOGS.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not (d / "vlog.json").exists():
            continue
        v = load_vlog(d.name)
        used = [c for c in v["clips"] if c["on"]]
        out.append({"id": v["id"], "name": v["name"], "created": v["created"], "clips": len(v["clips"]),
                    "used": len(used), "duration": round(sum(c["meta"]["duration"] for c in used), 1),
                    "project": v["project"] if project_exists(v["project"]) else None, "job": running_job(v["id"])})
    return out


def delete_vlog(vid: str) -> None:
    """Deletes the draft and its clips. A subtitle project made from it stays (it has its own copy)."""
    d = vdir(vid)
    if running_job(vid):
        raise AppError("vlog.busy", status=409)
    shutil.rmtree(d)


def running_job(vid: str) -> str | None:
    return next((j["id"] for j in JOBS.values()
                 if j["kind"] == "vlog" and j["project"] == vid and j["status"] == "running"), None)


def clip_file(vid: str, cid: str, kind: str = "file") -> Path:
    c = next((c for c in load_vlog(vid)["clips"] if c["id"] == cid), None)
    f = vdir(vid) / c[kind] if c and c.get(kind) else None
    if not f or not f.exists():
        raise AppError("vlog.noClip", status=404)
    return f


# ---------------------------------------------------------------------------
# Adding clips
# ---------------------------------------------------------------------------
def add_clip(vid: str, name: str, tmp: Path, modified: float | None) -> dict:
    """tmp: the uploaded file, already inside the draft folder. modified: the file's modified time (seconds),
    as the browser saw it. Reads its info, works out when it was shot, makes its thumbnail."""
    d = vdir(vid)
    ext = Path(name).suffix.lower()
    try:
        if ext in PHOTO_EXT:
            raise AppError("vlog.videoOnly", name=name)
        try:
            meta = probe(tmp)
        except Exception as e:  # noqa: BLE001
            raise AppError("vlog.unreadable", name=name, detail=e if isinstance(e, AppError) else str(e)) from None
        if meta["duration"] < 0.2:
            raise AppError("vlog.unreadable", name=name, detail=AppError("vlog.tooShort"))
        taken, src = shot_time(tmp, name, modified)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

    added = {}

    def add(v):
        cid = f"c{v['next']:02d}"
        v["next"] += 1
        c = {"id": cid, "name": name, "file": f"clips/{cid}{ext or '.mp4'}", "meta": meta, "taken": taken,
             "taken_src": src, "thumb": None, "on": True, "added": time.time()}
        tmp.replace(d / c["file"])
        v["clips"].append(c)
        if v["sort"] == "time":
            sort_by_time(v)
        added.update(c)
    update_vlog(vid, add)

    thumb = f"thumbs/{added['id']}.jpg"
    if make_thumb(d / added["file"], d / thumb, meta["duration"]):
        def remember(v):
            for c in v["clips"]:
                if c["id"] == added["id"]:
                    c["thumb"] = thumb
        update_vlog(vid, remember)
        added["thumb"] = thumb
    return added


def sort_by_time(v: dict) -> None:
    v["clips"].sort(key=lambda c: (c["taken"], c["name"]))


def remove_clip(vid: str, cid: str) -> None:
    d = vdir(vid)
    if running_job(vid):
        raise AppError("vlog.busy", status=409)

    def rm(v):
        c = next((c for c in v["clips"] if c["id"] == cid), None)
        if not c:
            raise AppError("vlog.noClip", status=404)
        for f in (c["file"], c["thumb"]):
            if f:
                (d / f).unlink(missing_ok=True)
        v["clips"].remove(c)
    update_vlog(vid, rm)


def save_vlog(vid: str, body: dict) -> dict:
    """{name}, {order: [clip ids]} (a hand-made order), {on: {clip id: bool}}, {sort: "time"} (back to shooting order)."""
    vdir(vid)
    if running_job(vid) and ("order" in body or "on" in body or "sort" in body):
        raise AppError("vlog.busy", status=409)

    def change(v):
        if str(body.get("name") or "").strip():
            v["name"] = str(body["name"]).strip()[:100]
        if isinstance(body.get("on"), dict):
            for c in v["clips"]:
                if c["id"] in body["on"]:
                    c["on"] = bool(body["on"][c["id"]])
        if isinstance(body.get("order"), list):
            pos = {cid: i for i, cid in enumerate(body["order"])}
            # Clips the page didn't know about (uploaded meanwhile) keep their place at the end
            v["clips"].sort(key=lambda c: pos.get(c["id"], len(pos)))
            v["sort"] = "manual"
        if body.get("sort") == "time":
            v["sort"] = "time"
            sort_by_time(v)
    return update_vlog(vid, change)


# ---------------------------------------------------------------------------
# When a clip was shot
# ---------------------------------------------------------------------------
def shot_time(f: Path, name: str, modified: float | None) -> tuple[float, str]:
    """(seconds since 1970, where it came from: one of TAKEN_SOURCES)."""
    for when, src in ((meta_time(f), "meta"), (name_time(name), "name"), (modified, "modified")):
        if when and plausible(when):
            return when, src
    return time.time(), "upload"


def plausible(ts: float) -> bool:
    return 946684800 <= ts <= time.time() + 86400   # 2000-01-01 .. tomorrow (cameras with an unset clock say 1970/1904)


def meta_time(f: Path) -> float | None:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags=creation_time",
                        "-of", "json", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        info = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return None
    tags = {k.lower(): v for k, v in (info.get("format", {}).get("tags") or {}).items()}
    found = [tags.get("com.apple.quicktime.creationdate"), tags.get("creation_time")]
    found += [(s.get("tags") or {}).get("creation_time") for s in info.get("streams", [])]
    for s in found:
        ts = parse_iso(s) if s else None
        if ts and plausible(ts):
            return ts
    return None


def parse_iso(s: str) -> float | None:
    """ISO 8601 date-time -> seconds since 1970. Without a time zone it counts as UTC (creation_time is UTC)."""
    s = s.strip().replace(" ", "T", 1)
    s = re.sub(r"Z$", "+00:00", s)
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# 20261208_143000, 2026-12-08 14.30.00, 20261208143000 (local time); 13-digit milliseconds since 1970 (WeChat)
_NAME_DT = re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[-_ T.]?(\d{2})[-_.:]?(\d{2})[-_.:]?(\d{2})")
_NAME_MS = re.compile(r"(?<!\d)(1[5-9]\d{11})(?!\d)")


def name_time(name: str) -> float | None:
    m = _NAME_DT.search(name)
    if m:
        try:
            return datetime(*map(int, m.groups())).timestamp()
        except ValueError:
            pass
    m = _NAME_MS.search(name)
    return int(m.group(1)) / 1000 if m else None


def make_thumb(video: Path, out: Path, dur: float) -> bool:
    """A small picture from up to 1 s into the clip (the first frames are often dark or blurred)."""
    vf = f"scale='if(gt(iw,ih),{THUMB_LONG},-2)':'if(gt(iw,ih),-2,{THUMB_LONG})'"
    for at in (min(1.0, dur * 0.3), 0.0):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{at:.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", vf, "-q:v", "4", "-update", "1", str(out)], capture_output=True)
        if out.exists() and out.stat().st_size > 0:
            return True
    return False


# ---------------------------------------------------------------------------
# Joining
# ---------------------------------------------------------------------------
def even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def canvas(clips: list[dict]) -> tuple[int, int, int]:
    """(width, height, fps) of the joined video. The orientation most of the footage has (by duration; a tie goes
    to vertical); the size of the longest clip in that orientation, long side at most LONG_MAX; 25 fps when that
    clip is 25/50 fps footage, else 30."""
    def vertical(c):
        return c["meta"]["h"] > c["meta"]["w"]
    secs = {True: 0.0, False: 0.0}
    for c in clips:
        secs[vertical(c)] += c["meta"]["duration"]
    want = secs[True] >= secs[False]
    main = max((c for c in clips if vertical(c) == want), key=lambda c: c["meta"]["duration"])
    w, h = main["meta"]["w"], main["meta"]["h"]
    k = min(1.0, LONG_MAX / max(w, h))
    fps = main["meta"].get("fps") or 30
    return even(w * k), even(h * k), 25 if min(abs(fps - 25), abs(fps - 50)) < 0.5 else 30


def fit_filter(m: dict, W: int, H: int) -> str:
    """Video filter from the clip's frame to W x H (input [0:v], output [v0]). Same shape: scaled. Other shape:
    the whole picture over a blurred, darkened copy that fills the frame."""
    if abs(m["w"] / m["h"] - W / H) < 0.02:
        return f"[0:v]scale={W}:{H},setsar=1[v0]"
    w4, h4 = even(W / 4), even(H / 4)
    return (f"[0:v]split[a][b];[a]scale={w4}:{h4}:force_original_aspect_ratio=increase,crop={w4}:{h4},"
            f"boxblur=12:2,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v0]")


def frames(c: dict, fps: int) -> int:
    return max(1, round(c["meta"]["duration"] * fps))


def clip_cmd(src: Path, m: dict, n: int, W: int, H: int, fps: int, out: Path) -> list[str]:
    dur = n / fps
    vf = (fit_filter(m, W, H) + f";[v0]fps={fps},tpad=stop_mode=clone:stop_duration=1,trim=end_frame={n},"
          f"setpts=PTS-STARTPTS,{TO_TV}[v]")
    common = [*SEG_X264, "-g", str(fps), "-c:a", "pcm_s16le", "-ar", str(AR), str(out)]
    if m.get("acodec"):
        af = (f";[0:a]aresample={AR},aformat=channel_layouts=stereo,apad=whole_dur={dur:.6f},"
              f"atrim=end={dur:.6f},asetpts=PTS-STARTPTS,afade=t=in:d={FADE},"
              f"afade=t=out:st={max(0.0, dur - FADE):.6f}:d={FADE}[a]")
        return ["ffmpeg", "-y", "-i", str(src), "-filter_complex", vf + af, "-map", "[v]", "-map", "[a]", *common]
    silence = ["-f", "lavfi", "-t", f"{dur:.6f}", "-i", f"anullsrc=r={AR}:cl=stereo"]
    return ["ffmpeg", "-y", "-i", str(src), *silence, "-filter_complex", vf, "-map", "[v]", "-map", "1:a",
            "-t", f"{dur:.6f}", *common]


def run(cmd: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise AppError("ffmpeg.failed", status=500, detail=r.stderr[-800:])


def check_ready(vid: str) -> list[dict]:
    """The clips that will be joined; refuses an empty selection or missing files."""
    d = vdir(vid)
    clips = [c for c in load_vlog(vid)["clips"] if c["on"]]
    if not clips:
        raise AppError("vlog.empty")
    for c in clips:
        if not (d / c["file"]).exists():
            raise AppError("vlog.noClip", status=404)
    return clips


def task_merge(job: dict, vid: str) -> None:
    """job["result"] = id of the new subtitle project; job["note"] = a problem that didn't stop it (recognition)."""
    d = vdir(vid)
    v = load_vlog(vid)
    clips = check_ready(vid)
    W, H, fps = canvas(clips)
    ns = [frames(c, fps) for c in clips]
    total = sum(ns) / fps
    work = d / "work" / uuid.uuid4().hex[:8]
    work.mkdir(parents=True)
    pdir_ = WORK / uuid.uuid4().hex[:10]
    pdir_.mkdir(parents=True)
    out = pdir_ / "source.mp4"
    try:
        # 1. one file per clip, all with the same picture and sound format
        done = 0
        for k, (c, n) in enumerate(zip(clips, ns)):
            say(job, "vlog.clips", i=k + 1, n=len(clips))
            lo = 0.8 * done / sum(ns)
            hi = 0.8 * (done + n) / sum(ns)
            ffmpeg_progress(clip_cmd(d / c["file"], c["meta"], n, W, H, fps, work / f"c{k:03d}.mkv"),
                            n / fps, job, lo, hi)
            done += n

        # 2. join; the sound becomes AAC
        say(job, "vlog.joining")
        job["progress"] = 0.82
        (work / "list.txt").write_text("".join(f"file 'c{k:03d}.mkv'\n" for k in range(len(clips))), encoding="utf-8")
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-map", "0:v", "-map", "0:a",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out.resolve())], cwd=work)

        # 3. the subtitle project (where each clip sits in the joined video: for marking the joins later)
        spans, at = [], 0
        for c, n in zip(clips, ns):
            spans.append({"id": c["id"], "name": c["name"], "start": round(at / fps, 3), "end": round((at + n) / fps, 3)})
            at += n
        name = re.sub(r'[\\/:*?"<>|]', "_", v["name"]).strip(" .") or "vlog"
        p = {"id": pdir_.name, "name": f"{name}.mp4", "source": out.name, "created": time.time(), "meta": probe(out),
             "cues": [], "style": default_style(), "max_chars": MAX_CHARS, "proxy_ready": False,
             "vlog": {"id": vid, "clips": spans}}
        save_project(p)
    except BaseException:
        shutil.rmtree(pdir_, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            (d / "work").rmdir()
        except OSError:
            pass

    def remember(v):
        v["project"], v["merged"] = p["id"], time.time()
    update_vlog(vid, remember)
    job["result"] = p["id"]

    # 4. subtitles. If recognition fails the joined video is still there; "Generate subtitles" can try again
    say(job, "vlog.asr")
    job["progress"] = 0.86
    try:
        recognize_to(pdir_, out, p["name"])
        p["cues"] = cues_from_words(p["id"], MAX_CHARS)
        save_project(p)
    except Exception as e:  # noqa: BLE001
        job["note"] = t("vlog.asrFailed", job["lang"], detail=e.text(job["lang"]) if isinstance(e, AppError) else str(e))
    say(job, "vlog.done", n=len(p["cues"]), dur=f"{total:.1f}")
