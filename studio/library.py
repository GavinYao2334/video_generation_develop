"""Footage library: a batch of videos and photos turned into a browsable list of shots.

A library has a kind: "footage" (a shoot's videos and photos, the material for new videos) or "reference"
(one hit video someone liked, analyzed the same way and then summarized into a style template, see templates.py).

workspace/libraries/<id>/
  library.json   batch info, source files and shots (later phases add tags to the shot records)
  src/           the original files (v01.mov, p01.heic, ...)
  proxy/         browser-playable copies, only for formats the browser can't play
  kf/            keyframes, long side 720 px (s0001_a.jpg, s0001_b.jpg, s0001_c.jpg)
  asr/           recognized words per video (v01.json)

Analysis of one video:
  1. one FFmpeg decode pass yields small frames (10 fps) and, when needed, the proxy copy
  2. those frames feed PySceneDetect (shot cuts) and the shake/exposure measurements
  3. shots shorter than MIN_SHOT are merged into a neighbour, longer than MAX_SHOT split evenly
  4. three keyframes per shot; sharpness is measured on them
  5. speech recognition (optional), split over the shots by time
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from scenedetect.common import FrameTimecode
from scenedetect.detectors import AdaptiveDetector

import subtitle as core

from .asr import MODEL_LOCK, MODEL_STATE, ensure_model
from .config import ROOT, WORKSPACE
from .i18n import AppError
from .jobs import JOBS, say
from .media import needs_proxy, probe, qsv_available, video_encoder_args

register_heif_opener()  # lets Pillow open iPhone HEIC photos

LIBS = WORKSPACE / "libraries"
LIBS.mkdir(parents=True, exist_ok=True)

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff"}

SCAN_FPS = 10.0      # frames per second looked at for cuts, shake and exposure
SCAN_LONG = 360      # long side of those frames
PROXY_LONG = 960     # long side of preview copies (only used for hover playback)
KF_LONG = 720        # long side of keyframes
KF_POS = (0.15, 0.5, 0.85)
MIN_SHOT, MAX_SHOT = 0.5, 15.0
# Reference videos: keep the real cuts (fast openings can cut every 0.3 s) and don't split long shots,
# because the template is built from the actual rhythm. 0.3 s = the detector's own minimum (3 frames at 10 fps).
REF_MIN_SHOT = 0.3
KINDS = ("footage", "reference")
JOB_KINDS = ("library", "understand", "template", "plan", "render")   # jobs that work on a library; one of each at most

# "Suggest excluding" thresholds, calibrated on test clips (see sharpness() and shot_metrics() for the units).
# Sharp phone footage scores 30-60; a Gaussian blur of 1.5 px at 720 px already drops it to about 7.
BLUR_MAX = 8.0       # sharpness below this = out of focus
SHAKE_MAX = 0.015    # shake above this = shaky (steady/panning footage 0.003-0.009, hand shake 0.03)
DARK_MAX = 0.22      # mean brightness (0-1) below this = too dark
BRIGHT_MAX = 0.80    # mean brightness above this = washed out
CLIP_MAX = 0.25      # share of blown-out pixels above this = overexposed
SHORT_MAX = 1.0      # seconds; shorter shots are hard to use

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(lid: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(lid, threading.Lock())


def ldir(lid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", lid):
        raise AppError("library.notFound", status=404)
    d = LIBS / lid
    if not (d / "library.json").exists():
        raise AppError("library.notFound", status=404)
    return d


def _read(lid: str) -> dict:
    return json.loads((ldir(lid) / "library.json").read_text(encoding="utf-8"))


def _write(lib: dict) -> None:
    f = LIBS / lib["id"] / "library.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(lib, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def load_library(lid: str) -> dict:
    # Reads and writes share one lock per batch: the analysis job writes while the page reads and edits
    with _lock(lid):
        return _read(lid)


def update_library(lid: str, fn) -> dict:
    """Load, change with fn(lib), save - all under the batch lock. Returns the saved library."""
    with _lock(lid):
        lib = _read(lid)
        fn(lib)
        _write(lib)
        return lib


def kind_of(lib: dict) -> str:
    return lib.get("kind", "footage")   # libraries made before references existed have no kind


def list_libraries(kind: str = "footage") -> list[dict]:
    out = []
    for d in sorted(LIBS.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not (d / "library.json").exists():
            continue
        lib = load_library(d.name)
        if kind_of(lib) != kind:
            continue
        out.append({"id": lib["id"], "name": lib["name"], "created": lib["created"], "kind": kind_of(lib),
                    "videos": sum(s["type"] == "video" for s in lib["sources"]),
                    "photos": sum(s["type"] == "photo" for s in lib["sources"]),
                    "duration": round(sum(s["meta"].get("duration") or 0 for s in lib["sources"]), 1),
                    "discarded": any(s.get("discarded") for s in lib["sources"]),
                    "template": lib.get("template"),
                    "shots": len(lib["shots"]), "tagged": sum(bool(s.get("tags")) for s in lib["shots"]),
                    "job": next(filter(None, (running_job(lib["id"], k) for k in JOB_KINDS)), None)})
    return out


def create_library(name: str, kind: str = "footage") -> dict:
    if kind not in KINDS:
        kind = "footage"
    lid = uuid.uuid4().hex[:10]
    d = LIBS / lid
    for sub in ("src", "proxy", "kf", "asr"):
        (d / sub).mkdir(parents=True)
    lib = {"id": lid, "name": name, "kind": kind, "created": time.time(), "asr": True,
           "sources": [], "shots": [], "next": {"v": 1, "p": 1, "s": 1}}
    with _lock(lid):
        _write(lib)
    return lib


def delete_library(lid: str) -> None:
    d = ldir(lid)
    if busy(lid):
        raise AppError("library.busy", status=409)
    shutil.rmtree(d)


def running_job(lid: str, kind: str = "library") -> str | None:
    """Id of the batch's running job of this kind: "library" (file analysis), "understand" (shot tags),
    "template" (reference video -> style template), "plan" (edit plans for a new video) or "render" (a plan
    version rendered into a video)."""
    return next((j["id"] for j in JOBS.values()
                 if j["kind"] == kind and j["project"] == lid and j["status"] == "running"), None)


def busy(lid: str) -> bool:
    return any(running_job(lid, k) for k in JOB_KINDS)


# ---------------------------------------------------------------------------
# Adding files
# ---------------------------------------------------------------------------
def add_source(lid: str, name: str, tmp: Path) -> dict:
    """tmp: the uploaded file, already inside the batch folder. Works out the type, reads its info, gives it an id."""
    d = ldir(lid)
    ext = Path(name).suffix.lower()
    kind = "photo" if ext in PHOTO_EXT else "video"
    if kind_of(load_library(lid)) == "reference":
        # A reference is exactly one video: its cuts and speech are what the template is made from
        error = "ref.videoOnly" if kind == "photo" else "ref.oneVideo" if load_library(lid)["sources"] else None
        if error:
            tmp.unlink(missing_ok=True)
            raise AppError(error)
    try:
        meta = photo_meta(tmp) if kind == "photo" else probe(tmp)
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise AppError("library.unreadable", name=name, detail=e if isinstance(e, AppError) else str(e)) from None
    if kind == "video":
        meta["w"], meta["h"] = core.probe_size(tmp)

    added = {}

    def add(lib):
        n = lib["next"][kind[0]]
        lib["next"][kind[0]] = n + 1
        sid = f"{kind[0]}{n:02d}"
        src = {"id": sid, "name": name, "file": f"src/{sid}{ext or '.mp4'}", "type": kind, "meta": meta,
               "proxy": None, "status": "new", "error": None, "asr": "none", "added": time.time()}
        tmp.replace(d / src["file"])
        lib["sources"].append(src)
        added.update(src)
    update_library(lid, add)
    return added


def photo_meta(f: Path) -> dict:
    try:
        with Image.open(f) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
    except Exception:  # noqa: BLE001
        raise AppError("library.badPhoto") from None
    return {"w": w, "h": h}


def remove_source(lid: str, sid: str) -> None:
    d = ldir(lid)
    if busy(lid):
        raise AppError("library.busy", status=409)

    def rm(lib):
        src = next((s for s in lib["sources"] if s["id"] == sid), None)
        if not src:
            raise AppError("library.noSource", status=404)
        for s in lib["shots"]:
            if s["source"] == sid:
                for k in s["keyframes"]:
                    (d / k).unlink(missing_ok=True)
        for f in (src["file"], src["proxy"], f"asr/{sid}.json"):
            if f:
                (d / f).unlink(missing_ok=True)
        lib["sources"] = [s for s in lib["sources"] if s["id"] != sid]
        lib["shots"] = [s for s in lib["shots"] if s["source"] != sid]
    update_library(lid, rm)


def set_shot_status(lid: str, shot_id: str, status: str) -> None:
    if status not in ("keep", "exclude"):
        raise AppError("library.badStatus")

    def setit(lib):
        shot = next((s for s in lib["shots"] if s["id"] == shot_id), None)
        if not shot:
            raise AppError("library.noShot", status=404)
        shot["status"] = status
    update_library(lid, setit)


def set_shot_must(lid: str, shot_id: str, must: bool) -> None:
    """Mark a shot as "must use": edit plans are asked to include it."""
    def setit(lib):
        shot = next((s for s in lib["shots"] if s["id"] == shot_id), None)
        if not shot:
            raise AppError("library.noShot", status=404)
        shot["must"] = bool(must)
    update_library(lid, setit)


def media_file(lid: str, sid: str) -> Path:
    """The file the browser plays for a source: the proxy copy if there is one, else the original."""
    d = ldir(lid)
    src = next((s for s in load_library(lid)["sources"] if s["id"] == sid), None)
    if not src:
        raise AppError("library.noSource", status=404)
    if src.get("discarded"):
        raise AppError("ref.discarded", status=404)
    return d / (src["proxy"] or src["file"])


def discard_media(lid: str, sid: str) -> None:
    """Delete a source's video file (and preview copy) but keep everything learned from it: shots, keyframes,
    speech, tags. Used for reference videos once they are analyzed, so the hit video itself isn't kept around."""
    d = ldir(lid)
    if busy(lid):
        raise AppError("library.busy", status=409)

    def rm(lib):
        src = next((s for s in lib["sources"] if s["id"] == sid), None)
        if not src:
            raise AppError("library.noSource", status=404)
        if src["status"] != "ready" or src["asr"] == "pending":
            raise AppError("ref.notAnalyzed", status=409)
        for f in (src["file"], src["proxy"]):
            if f:
                (d / f).unlink(missing_ok=True)
        src.update(discarded=True, proxy=None)
    update_library(lid, rm)


# ---------------------------------------------------------------------------
# Analysis job
# ---------------------------------------------------------------------------
def task_analyze(job: dict, lid: str) -> None:
    """Analyze every source that hasn't been yet. Pictures first for all files (so the shot wall fills up quickly),
    then speech. Files added while this runs are picked up too."""
    d = ldir(lid)
    # Leftovers of a run that was cut short (program closed mid-analysis); that file is analyzed again below
    for f in [*(d / "kf").glob("tmp_*"), *(d / "proxy").glob("*.tmp.mp4")]:
        f.unlink(missing_ok=True)
    done_steps = 0
    while True:
        lib = load_library(lid)
        visual = [s for s in lib["sources"] if s["status"] == "new"]
        speech = [s for s in lib["sources"] if s["asr"] == "pending"] if lib.get("asr", True) else []
        if not visual and not speech:
            break
        total = done_steps + len(visual) * 2 + len(speech) + sum(s["type"] == "video" for s in visual)

        for i, src in enumerate(visual, 1):
            span = 1 / max(total, 1)
            lo = done_steps * span
            try:
                if src["type"] == "photo":
                    say(job, "lib.photo", name=src["name"], i=i, n=len(visual))
                    shots, extra = analyze_photo(d, src), {}
                else:
                    shots, extra = analyze_video(job, d, src, i, len(visual), lo, lo + 2 * span,
                                                 reference=kind_of(lib) == "reference")
                save_shots(lid, src["id"], shots, extra)
            except Exception as e:  # noqa: BLE001
                msg = e.text(job["lang"]) if isinstance(e, AppError) else str(e)
                mark_source(lid, src["id"], status="error", error=msg)
            done_steps += 2
            job["progress"] = min(0.99, done_steps / total)

        if not lib.get("asr", True):
            continue
        speech = [s for s in load_library(lid)["sources"] if s["asr"] == "pending"]
        for i, src in enumerate(speech, 1):
            try:
                if MODEL_STATE["status"] != "ready":
                    say(job, "asr.loadingModel")
                ensure_model()
                say(job, "lib.asr", name=src["name"], i=i, n=len(speech))
                transcribe_source(lid, d, src)
            except Exception as e:  # noqa: BLE001
                msg = e.text(job["lang"]) if isinstance(e, AppError) else str(e)
                mark_source(lid, src["id"], asr="error", error=msg)
            done_steps += 1
            job["progress"] = min(0.99, done_steps / total)

    lib = load_library(lid)
    say(job, "lib.done", n=len(lib["shots"]))


def mark_source(lid: str, sid: str, **fields) -> None:
    def mark(lib):
        for s in lib["sources"]:
            if s["id"] == sid:
                s.update(fields)
    update_library(lid, mark)


def save_shots(lid: str, sid: str, shots: list[dict], extra: dict) -> None:
    def put(lib):
        src = next((s for s in lib["sources"] if s["id"] == sid), None)
        if not src:  # removed meanwhile
            return
        for s in shots:
            n = lib["next"]["s"]
            lib["next"]["s"] = n + 1
            new_id = f"s{n:04d}"
            # Keyframes were written under a temporary name; give them the shot's real id
            kfs = []
            for k, old in enumerate(s["keyframes"]):
                new = f"kf/{new_id}_{'abc'[k]}.jpg"
                (LIBS / lid / old).replace(LIBS / lid / new)
                kfs.append(new)
            s.update(id=new_id, keyframes=kfs)
            lib["shots"].append(s)
        src.update(status="ready", error=None, shots=len(shots), **extra)
        if src["type"] == "video" and src["meta"].get("acodec"):
            src["asr"] = "pending"
    update_library(lid, put)


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------
def fit(w: int, h: int, long_side: int) -> tuple[int, int]:
    """Scale (w, h) so the long side is at most long_side; even numbers (encoders need them)."""
    k = min(1.0, long_side / max(w, h))
    return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)


def analyze_video(job: dict, d: Path, src: dict, i: int, n: int, lo: float, hi: float,
                  reference: bool = False) -> tuple[list[dict], dict]:
    meta = src["meta"]
    dur = float(meta["duration"])
    say(job, "lib.scanning", name=src["name"], i=i, n=n)
    proxy = f"proxy/{src['id']}.mp4" if needs_proxy(meta) else None
    stats, cuts = scan_video(d / src["file"], meta, d / proxy if proxy else None, job, lo, lo + (hi - lo) * 0.6)
    bounds = build_shots(cuts, dur, REF_MIN_SHOT, None) if reference else build_shots(cuts, dur)
    say(job, "lib.keyframes", name=src["name"], i=i, n=n)

    shots = []
    tag = uuid.uuid4().hex[:6]
    jobs_kf = []
    for k, (a, b) in enumerate(bounds):
        kfs = [f"kf/tmp_{tag}_{k}_{'abc'[m]}.jpg" for m in range(len(KF_POS))]
        for m, p in enumerate(KF_POS):
            jobs_kf.append((a + (b - a) * p, d / kfs[m]))
        shots.append({"source": src["id"], "type": "video", "start": round(a, 3), "end": round(b, 3),
                      "duration": round(b - a, 3), "orientation": orientation(meta["w"], meta["h"]),
                      "keyframes": kfs})
    kw, kh = fit(meta["w"], meta["h"], KF_LONG)
    done = [0]

    def grab(item):
        extract_frame(d / src["file"], item[0], item[1], kw, kh, dur)
        done[0] += 1
        job["progress"] = lo + (hi - lo) * (0.6 + 0.4 * done[0] / len(jobs_kf))
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(grab, jobs_kf))

    for s in shots:
        sharp = [sharpness(d / k) for k in s["keyframes"]]
        s["metrics"] = shot_metrics(stats, s["start"], s["end"], max(sharp))
        finish_shot(s, reference)
    return shots, {"proxy": proxy}


def scan_video(video: Path, meta: dict, proxy: Path | None, job: dict, lo: float, hi: float):
    """One decode pass: small frames for analysis, plus the proxy copy if needed.
    Returns per-frame stats [(t, dx, dy, brightness, dark, clipped)] and the cut times."""
    sw, sh = fit(meta["w"], meta["h"], SCAN_LONG)
    scan = f"fps={SCAN_FPS},scale={sw}:{sh},format=bgr24"
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(video)]
    if proxy:
        pw, ph = fit(meta["w"], meta["h"], PROXY_LONG)
        fmt = "nv12" if qsv_available() else "yuv420p"
        tmp = proxy.with_suffix(".tmp.mp4")
        cmd += ["-filter_complex", f"[0:v]split=2[a][b];[a]{scan}[scan];[b]scale={pw}:{ph},format={fmt}[px]",
                "-map", "[scan]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
                "-map", "[px]", "-map", "0:a?", *video_encoder_args("fast", 28), "-g", "15",
                "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)]
    else:
        cmd += ["-vf", scan, "-an", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err: list[bytes] = []
    threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True).start()

    det = AdaptiveDetector(min_scene_len=3)
    win = cv2.createHanningWindow((sw, sh), cv2.CV_32F)
    size = sw * sh * 3
    expected = max(1.0, meta["duration"] * SCAN_FPS)
    stats, cuts, prev, idx = [], [], None, 0
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(sh, sw, 3)
        tc = FrameTimecode(idx, SCAN_FPS)
        cuts += [c.seconds for c in det.process_frame(tc, frame)]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        g = gray.astype(np.float32)
        dx = dy = 0.0
        if prev is not None:
            (dx, dy), _ = cv2.phaseCorrelate(prev, g, win)
        prev = g
        stats.append((idx / SCAN_FPS, dx, dy, float(gray.mean()) / 255,
                      float((gray < 20).mean()), float((gray > 245).mean())))
        idx += 1
        job["progress"] = lo + (hi - lo) * min(1.0, idx / expected)
    cuts += [c.seconds for c in det.post_process(FrameTimecode(max(idx - 1, 0), SCAN_FPS))]
    proc.wait()
    if proc.returncode != 0 or not stats:
        raise AppError("ffmpeg.failed", status=500, detail=b"".join(err).decode("utf-8", "replace")[-800:])
    if proxy:
        tmp.replace(proxy)
    return stats, cuts


def build_shots(cuts: list[float], dur: float, min_shot: float = MIN_SHOT,
                max_shot: float | None = MAX_SHOT) -> list[tuple[float, float]]:
    """Cut times -> (start, end) per shot. Merge pieces under min_shot into their shorter neighbour,
    split shots over max_shot into equal parts (None: never split)."""
    pts = [0.0] + sorted(c for c in set(cuts) if 0 < c < dur) + [dur]
    segs = [[pts[k], pts[k + 1]] for k in range(len(pts) - 1)]
    length = lambda s: s[1] - s[0]  # noqa: E731
    while len(segs) > 1:
        k = min(range(len(segs)), key=lambda j: length(segs[j]))
        if length(segs[k]) >= min_shot:
            break
        if k == 0:
            j = 1
        elif k == len(segs) - 1:
            j = k - 1
        else:
            j = k - 1 if length(segs[k - 1]) <= length(segs[k + 1]) else k + 1
        a, b = min(j, k), max(j, k)
        segs[a:b + 1] = [[segs[a][0], segs[b][1]]]
    out = []
    for a, b in segs:
        parts = max(1, math.ceil((b - a) / max_shot - 1e-9)) if max_shot else 1
        out += [(a + (b - a) * m / parts, a + (b - a) * (m + 1) / parts) for m in range(parts)]
    return out


def extract_frame(video: Path, t: float, out: Path, w: int, h: int, dur: float) -> None:
    """One frame at t seconds, scaled to w x h, as JPG. Near the very end a seek can land past the last frame,
    so step back a little if nothing came out."""
    for back in (0.0, 0.3, 1.0):
        tt = max(0.0, min(t - back, dur - 0.05))
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{tt:.3f}", "-i", str(video),
                        "-frames:v", "1", "-vf", f"scale={w}:{h}", "-q:v", "3", "-update", "1", str(out)],
                       capture_output=True)
        if out.exists() and out.stat().st_size > 0:
            return
    raise AppError("library.noFrame", t=f"{t:.1f}")


def read_gray(f: Path) -> np.ndarray:
    # np.fromfile + imdecode instead of imread: imread can't open paths with Chinese characters on Windows
    return cv2.imdecode(np.fromfile(str(f), np.uint8), cv2.IMREAD_GRAYSCALE)


def sharpness(f: Path) -> float:
    """How crisp the strongest edges are: the 99th percentile of the Laplacian (edge strength) divided by the
    picture's brightness range, x100. Dividing by the range keeps dark or washed-out shots from looking blurry
    just because they have little contrast. Out-of-focus pictures score low."""
    g = read_gray(f).astype(np.float64)
    lap = np.abs(cv2.Laplacian(g, cv2.CV_64F))
    lo, hi = np.percentile(g, [1, 99])
    return float(np.percentile(lap, 99) / max(hi - lo, 1.0) * 100)


def shot_metrics(stats: list[tuple], a: float, b: float, sharp: float) -> dict:
    rows = [r for r in stats if a <= r[0] < b] or [min(stats, key=lambda r: abs(r[0] - a))]
    # The first frame of a shot was compared with the previous shot - its shift means nothing
    mv = np.array([(r[1], r[2]) for r in rows[1:]]) if len(rows) > 2 else np.zeros((0, 2))
    shake = motion = 0.0
    if len(mv) >= 3:
        # Shake = how much the movement jumps around its own running average. A smooth pan moves a lot but evenly,
        # so it scores low; hand shake changes direction every few frames, so it scores high.
        kernel = np.ones(5) / 5
        smooth = np.column_stack([np.convolve(np.pad(mv[:, c], 2, mode="edge"), kernel, "valid") for c in (0, 1)])
        shake = float(np.linalg.norm(mv - smooth, axis=1).mean()) / SCAN_LONG
        motion = float(np.linalg.norm(mv, axis=1).mean()) / SCAN_LONG
    arr = np.array([r[3:] for r in rows])
    return {"sharpness": round(sharp, 1), "shake": round(shake, 4), "motion": round(motion, 4),
            "brightness": round(float(arr[:, 0].mean()), 3), "dark_ratio": round(float(arr[:, 1].mean()), 3),
            "clip_ratio": round(float(arr[:, 2].mean()), 3)}


def orientation(w: int, h: int) -> str:
    if h > w * 1.05:
        return "vertical"
    if w > h * 1.05:
        return "horizontal"
    return "square"


def finish_shot(s: dict, reference: bool = False) -> None:
    """Quality flags and the suggested status. Only a suggestion: the user can flip any shot back.
    Shots of a reference video are always kept: every one of them is part of the rhythm being learned."""
    m = s["metrics"]
    flags = []
    if m["sharpness"] < BLUR_MAX:
        flags.append("blurry")
    if m.get("shake", 0) > SHAKE_MAX:
        flags.append("shaky")
    if m["brightness"] < DARK_MAX:
        flags.append("dark")
    if m["brightness"] > BRIGHT_MAX or m["clip_ratio"] > CLIP_MAX:
        flags.append("overexposed")
    if s["type"] == "video" and s["duration"] < SHORT_MAX:
        flags.append("short")
    s.update(flags=flags, status="exclude" if flags and not reference else "keep", transcript="", tags=None)


# ---------------------------------------------------------------------------
# Photo
# ---------------------------------------------------------------------------
def analyze_photo(d: Path, src: dict) -> list[dict]:
    """A photo is one shot with a single keyframe."""
    kf = f"kf/tmp_{uuid.uuid4().hex[:6]}_a.jpg"
    with Image.open(d / src["file"]) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((KF_LONG, KF_LONG), Image.Resampling.LANCZOS)
        im.save(d / kf, quality=88)
    gray = read_gray(d / kf)
    m = {"sharpness": round(sharpness(d / kf), 1), "brightness": round(float(gray.mean()) / 255, 3),
         "dark_ratio": round(float((gray < 20).mean()), 3), "clip_ratio": round(float((gray > 245).mean()), 3)}
    shot = {"source": src["id"], "type": "photo", "start": None, "end": None, "duration": None,
            "orientation": orientation(src["meta"]["w"], src["meta"]["h"]), "keyframes": [kf], "metrics": m}
    finish_shot(shot)
    return [shot]


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------
def transcribe_source(lid: str, d: Path, src: dict) -> None:
    """Recognize the video's speech once and give each shot the words spoken inside it."""
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        core.extract_audio(d / src["file"], wav)
        with MODEL_LOCK:
            sentences = core.recognize(wav, core.load_hotwords(ROOT / "hotwords.txt"))
    (d / "asr" / f"{src['id']}.json").write_text(json.dumps(
        {"source": src["name"], "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False), encoding="utf-8")
    units = [u for s in sentences for u in s]

    def put(lib):
        for shot in lib["shots"]:
            if shot["source"] != src["id"]:
                continue
            inside = [u for u in units if shot["start"] <= (u.start + u.end) / 2 < shot["end"]]
            shot["transcript"] = core.join_units(inside, keep_punct=True)
        for s in lib["sources"]:
            if s["id"] == src["id"]:
                s["asr"] = "done"
    update_library(lid, put)
