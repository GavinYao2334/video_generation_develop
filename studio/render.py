"""Render an edit plan version into a vertical video and hand it to subtitle editing as a new project.

  1. every segment becomes a clip with identical parameters: 1080x1920, 30 fps, H.264, stereo PCM, an exact
     number of frames (horizontal footage centre-cropped or fitted over a blurred copy; photos get a slow zoom)
  2. the clips are joined without re-encoding (concat demuxer; PCM audio keeps the join sample-exact)
  3. one final pass: background music (looped, faded out, lowered while someone speaks), loudness
     normalisation, the on-screen text (overlay) burned in
  4. a new subtitle project: captions from the plan, timed to their segments; segments that use the
     shot's own speech get subtitles from speech recognition instead

workspace/libraries/<id>/render/<render id>/   temporary clips (deleted when done)
workspace/music/                               the user's own background music files
"""
from __future__ import annotations

import json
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

from PIL import Image, ImageFilter, ImageOps

import subtitle as core

from . import director as D
from . import library as L
from .asr import MODEL_LOCK, cues_from_words, ensure_model
from .config import ROOT, WORKSPACE
from .i18n import AppError, t
from .jobs import say
from .media import ffmpeg_progress, probe, video_encoder_args
from .projects import WORK, default_style, save_project

W, H, FPS = 1080, 1920, 30
AR = 48000
SEG_X264 = ["-c:v", "libx264", "-preset", "fast", "-crf", "17", "-pix_fmt", "yuv420p", "-g", "30", "-color_range", "tv"]
# Every clip ends in limited ("TV") range: photos and many phone videos are full range, and the join copies the
# first clip's range flag onto the whole file, so mixed ranges would show the other clips too dark / washed out
TO_TV = "scale=out_range=tv,format=yuv420p"
FADE = 0.015            # audio fade at each segment end, avoids clicks between clips
MAX_CHARS = 14          # caption characters per line, same default as subtitle editing
FITS = ("crop", "blur")

MUSIC = WORKSPACE / "music"
MUSIC.mkdir(parents=True, exist_ok=True)
MUSIC_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}

# On-screen text: fixed style (bold yellow, black outline, upper third); sizes are fractions of the width
OVERLAY = {"font": "Microsoft YaHei", "size": 0.075, "color": "#FFE14D", "outline": 0.1, "top": 0.2, "chars": 9}


# ---------------------------------------------------------------------------
# Options and checks
# ---------------------------------------------------------------------------
def parse_options(body: dict) -> dict:
    fit = body.get("fit") or "crop"
    if fit not in FITS:
        raise AppError("render.badOptions", detail="fit")
    music = body.get("music") or None
    if music and not (MUSIC / music).is_file():
        raise AppError("render.noMusic", name=music)
    try:
        vol = float(body.get("music_volume", 0.25))
    except (TypeError, ValueError):
        raise AppError("render.badOptions", detail="music_volume") from None
    return {"fit": fit, "music": music, "music_volume": max(0.0, min(1.0, vol)),
            "duck": bool(body.get("duck", True)), "overlay": bool(body.get("overlay", True))}


def check_ready(lid: str, pid: str, v: int) -> tuple[dict, dict, dict]:
    """The batch, the plan and its version; refuses what can't be rendered (unknown shots, missing files)."""
    lib = L.load_library(lid)
    if L.kind_of(lib) != "footage":
        raise AppError("plan.notFootage")
    plan = D.load_plan(lid, pid)
    ver = D._version(plan, v)
    shots = D.shot_map(lib)
    srcs = {s["id"]: s for s in lib["sources"]}
    d = L.ldir(lid)
    for k, seg in enumerate(ver["segments"]):
        sh = shots.get(seg["shot"])
        if not sh:
            raise AppError("render.badShot", i=k + 1, shot=seg["shot"])
        src = srcs.get(sh["source"])
        if not src or src.get("discarded") or not (d / src["file"]).exists():
            raise AppError("render.noFile", i=k + 1, shot=seg["shot"])
    return lib, plan, ver


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------
def frames(seg: dict) -> int:
    return max(1, round(D.seg_len(seg) * FPS))


def timeline(segs: list[dict]) -> list[tuple[float, float]]:
    """(start, end) of each segment in the rendered video, on whole frames."""
    out, n = [], 0
    for seg in segs:
        f = frames(seg)
        out.append((n / FPS, (n + f) / FPS))
        n += f
    return out


# ---------------------------------------------------------------------------
# Step 1: one clip per segment
# ---------------------------------------------------------------------------
def fit_filter(fit: str) -> str:
    """Video filter from any frame size to 1080x1920 (input label [0:v], output [v0])."""
    cover = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if fit == "crop":
        return f"[0:v]{cover},setsar=1[v0]"
    return (f"[0:v]split[a][b];[a]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
            f"boxblur=12:2,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v0]")


def photo_image(path: Path, fit: str, out: Path) -> None:
    """The photo as a 9:16 picture at twice the output size (zooming a larger picture stays smooth)."""
    w2, h2 = W * 2, H * 2
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        cover = ImageOps.fit(im, (w2, h2), Image.Resampling.LANCZOS)
        if fit == "crop":
            pic = cover
        else:
            pic = cover.resize((w2 // 8, h2 // 8)).filter(ImageFilter.GaussianBlur(6)).resize((w2, h2))
            pic = Image.eval(pic, lambda x: int(x * 0.85))
            fg = ImageOps.contain(im, (w2, h2), Image.Resampling.LANCZOS)
            pic.paste(fg, ((w2 - fg.width) // 2, (h2 - fg.height) // 2))
        pic.save(out, quality=92)


def segment_cmd(d: Path, lib: dict, seg: dict, k: int, fit: str, work: Path) -> list[str]:
    sh = D.shot_map(lib)[seg["shot"]]
    src = next(s for s in lib["sources"] if s["id"] == sh["source"])
    n = frames(seg)
    dur = n / FPS
    out = work / f"seg{k:03d}.mkv"
    silence = ["-f", "lavfi", "-t", f"{dur:.6f}", "-i", f"anullsrc=r={AR}:cl=stereo"]
    if sh["type"] == "photo":
        pic = work / f"photo{k:03d}.jpg"
        photo_image(d / src["file"], fit, pic)
        # Slow zoom: in on even segments, out on odd ones, 8 % over the segment
        z = f"1+0.08*on/{n}" if k % 2 == 0 else f"1.08-0.08*on/{n}"
        vf = (f"[0:v]zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={n}:s={W}x{H}:fps={FPS},"
              f"setsar=1,trim=end_frame={n},{TO_TV}[v]")
        return ["ffmpeg", "-y", "-i", str(pic), *silence, "-filter_complex", vf, "-map", "[v]", "-map", "1:a",
                *SEG_X264, "-c:a", "pcm_s16le", "-t", f"{dur:.6f}", str(out)]
    start = sh["start"] + seg["in"]
    original = seg["audio"] == "original" and src["meta"].get("acodec")
    # A little extra input so the last frames exist; tpad covers a shot that ends early
    inp = ["-ss", f"{start:.3f}", "-t", f"{dur + 0.5:.3f}", "-i", str(d / src["file"])]
    vf = (fit_filter(fit) + f";[v0]fps={FPS},tpad=stop_mode=clone:stop_duration=1,trim=end_frame={n},"
          f"setpts=PTS-STARTPTS,{TO_TV}[v]")
    if original:
        af = (f";[0:a]aresample={AR},aformat=channel_layouts=stereo,apad=whole_dur={dur:.6f},"
              f"atrim=end={dur:.6f},asetpts=PTS-STARTPTS,afade=t=in:d={FADE},"
              f"afade=t=out:st={max(0.0, dur - FADE):.6f}:d={FADE}[a]")
        return ["ffmpeg", "-y", *inp, "-filter_complex", vf + af, "-map", "[v]", "-map", "[a]",
                *SEG_X264, "-c:a", "pcm_s16le", str(out)]
    return ["ffmpeg", "-y", *inp, *silence, "-filter_complex", vf, "-map", "[v]", "-map", "1:a",
            *SEG_X264, "-c:a", "pcm_s16le", str(out)]


def run(cmd: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise AppError("ffmpeg.failed", status=500, detail=r.stderr[-800:])


# ---------------------------------------------------------------------------
# Step 3: the final pass
# ---------------------------------------------------------------------------
def overlay_ass(segs: list[dict], spans: list[tuple[float, float]], path: Path) -> bool:
    """ASS file with the segments' on-screen text; False when there is none."""
    o = OVERLAY
    fs = round(W * o["size"])
    events = []
    for seg, (a, b) in zip(segs, spans):
        text = re.sub(r"\s+", " ", seg.get("overlay") or "").strip()
        if not text:
            continue
        text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
        lines = wrap(text, o["chars"])
        events.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Overlay,,0,0,0,," + "\\N".join(lines))
    if not events:
        return False
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Overlay,{o['font']},{fs},{core.ass_color(o['color'])},&H000000FF,{core.ass_color('#000000')},&H64000000,-1,0,0,0,100,100,2,0,1,{round(fs * o['outline'])},{round(fs * 0.04)},8,{round(W * 0.06)},{round(W * 0.06)},{round(H * o['top'])},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
    return True


def ass_time(x: float) -> str:
    cs = int(round(x * 100))
    hh, cs = divmod(cs, 360000)
    mm, cs = divmod(cs, 6000)
    ss, cs = divmod(cs, 100)
    return f"{hh}:{mm:02d}:{ss:02d}.{cs:02d}"


def audio_graph(opts: dict, total: float, speech: bool, has_music: bool) -> str:
    """[0:a] = the joined clips' sound, [1:a] = the music (looped by the input). Output [aout]."""
    parts = []
    voice = "[0:a]"
    if has_music:
        fade_st = max(0.0, total - 1.5)
        parts.append(f"[1:a]aresample={AR},aformat=channel_layouts=stereo,atrim=end={total:.6f},asetpts=PTS-STARTPTS,"
                     f"volume={opts['music_volume']:.3f},afade=t=in:d=0.3,afade=t=out:st={fade_st:.3f}:d=1.5[bgm]")
        if speech and opts["duck"]:
            # Music drops while the clips' own sound is loud (someone talking), back up 0.4 s after
            parts.append("[0:a]asplit[vk][vm]")
            parts.append("[bgm][vk]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=400[duck]")
            parts.append("[vm][duck]amix=inputs=2:duration=first:normalize=0[mix]")
        else:
            parts.append("[0:a][bgm]amix=inputs=2:duration=first:normalize=0[mix]")
        voice = "[mix]"
    if speech or has_music:
        parts.append(f"{voice}loudnorm=I=-16:TP=-1.5:LRA=11,aresample={AR}[aout]")
    else:
        parts.append(f"{voice}anull[aout]")   # nothing audible: loudnorm would only amplify noise
    return ";".join(parts)


# ---------------------------------------------------------------------------
# Step 4: subtitles
# ---------------------------------------------------------------------------
_SPLIT = re.compile("[" + re.escape("".join(core.PUNCT - core.KEEP_PUNCT)) + r"\s]+")


def wrap(text: str, max_chars: float) -> list[str]:
    """Break text into lines of at most max_chars, preferring punctuation and spaces; drops the punctuation
    (short-video style, like the recognized subtitles) except ? and !."""
    lines = []
    for clause in [c for c in _SPLIT.split(text) if c]:
        if lines and core.display_len(lines[-1]) + core.display_len(clause) <= max_chars and len(clause) <= 3:
            lines[-1] += clause
            continue
        while core.display_len(clause) > max_chars:
            n = max(1, round(len(clause) / -(-core.display_len(clause) // max_chars)))
            lines.append(clause[:n])
            clause = clause[n:]
        if clause:
            lines.append(clause)
    return lines


def caption_cues(seg: dict, a: float, b: float) -> list[dict]:
    lines = wrap(seg.get("caption") or "", MAX_CHARS)
    if not lines:
        return []
    weights = [max(1.0, core.display_len(x)) for x in lines]
    out, t0 = [], a
    for line, w in zip(lines, weights):
        t1 = t0 + (b - a) * w / sum(weights)
        out.append({"start": round(t0, 3), "end": round(t1 - 0.02, 3), "text": line})
        t0 = t1
    return out


def speech_segment(seg: dict, shot: dict) -> bool:
    return seg["audio"] == "original" and bool((shot.get("transcript") or "").strip())


def build_cues(segs, spans, shots, asr_cues: list[dict] | None) -> list[dict]:
    """Speech segments: recognized subtitles (if recognition found any); other segments: the plan's captions."""
    cues = []
    for seg, (a, b) in zip(segs, spans):
        mine = []
        if asr_cues is not None and speech_segment(seg, shots[seg["shot"]]):
            mine = [dict(c, start=max(c["start"], a), end=min(c["end"], b)) for c in asr_cues
                    if a <= (c["start"] + c["end"]) / 2 < b]
        cues += mine or caption_cues(seg, a, b)
    return cues


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------
def task_render(job: dict, lid: str, pid: str, v: int, opts: dict) -> None:
    """job["result"] = id of the new subtitle project."""
    lang = job["lang"]
    lib, plan, ver = check_ready(lid, pid, v)
    d = L.ldir(lid)
    segs = ver["segments"]
    shots = D.shot_map(lib)
    spans = timeline(segs)
    total = spans[-1][1]
    work = d / "render" / uuid.uuid4().hex[:8]
    work.mkdir(parents=True)
    try:
        # 1. clips, a few at a time
        done = [0]
        lock = threading.Lock()
        say(job, "render.clips", i=0, n=len(segs))

        def one(k):
            run(segment_cmd(d, lib, segs[k], k, opts["fit"], work))
            with lock:
                done[0] += 1
                job["progress"] = 0.6 * done[0] / len(segs)
                say(job, "render.clips", i=done[0], n=len(segs))
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(one, range(len(segs))))

        # 2. join
        say(job, "render.joining")
        (work / "list.txt").write_text("".join(f"file 'seg{k:03d}.mkv'\n" for k in range(len(segs))), encoding="utf-8")
        run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "joined.mkv"], cwd=work)

        # 3. music, loudness, on-screen text
        say(job, "render.mixing")
        speech = any(s["audio"] == "original" for s in segs)
        music = MUSIC / opts["music"] if opts["music"] else None
        burn = opts["overlay"] and overlay_ass(segs, spans, work / "overlay.ass")
        inputs = ["-i", "joined.mkv"] + (["-stream_loop", "-1", "-i", str(music.resolve())] if music else [])
        graph = audio_graph(opts, total, speech, bool(music))
        if burn:
            graph += ";[0:v]ass=overlay.ass,format=yuv420p[vout]"
            vmap = ["-map", "[vout]", *video_encoder_args("quality", 18), "-color_range", "tv"]
        else:
            vmap = ["-map", "0:v", "-c:v", "copy"]
        pdir_ = _new_project_dir()
        out = pdir_ / "source.mp4"
        try:
            ffmpeg_progress(["ffmpeg", "-y", *inputs, "-filter_complex", graph, *vmap, "-map", "[aout]",
                             "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.6f}", "-movflags", "+faststart",
                             str(out.resolve())], total, job, 0.62, 0.85, cwd=work)

            # 4. subtitles
            asr_cues = None
            if any(speech_segment(s, shots[s["shot"]]) for s in segs):
                say(job, "render.asr")
                job["progress"] = 0.87
                asr_cues = recognize(pdir_, out)
            project = make_project(pdir_, out, plan, v, lang, build_cues(segs, spans, shots, asr_cues))
        except BaseException:
            shutil.rmtree(pdir_, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            (d / "render").rmdir()
        except OSError:
            pass

    def remember(p):
        p["versions"][v]["project"] = project["id"]
    _update_plan(lid, pid, remember)
    job["result"] = project["id"]
    say(job, "render.done", n=len(project["cues"]), dur=f"{total:.1f}")


def _new_project_dir() -> Path:
    pid = uuid.uuid4().hex[:10]
    d = WORK / pid
    d.mkdir(parents=True)
    return d


def recognize(pdir_: Path, video: Path) -> list[dict]:
    """Speech recognition on the rendered video (writes words.json like a normal project)."""
    ensure_model()
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        core.extract_audio(video, wav)
        with MODEL_LOCK:
            sentences = core.recognize(wav, core.load_hotwords(ROOT / "hotwords.txt"))
    (pdir_ / "words.json").write_text(json.dumps(
        {"source": video.name, "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False), encoding="utf-8")
    return cues_from_words(pdir_.name, MAX_CHARS)


def make_project(pdir_: Path, video: Path, plan: dict, v: int, lang: str, cues: list[dict]) -> dict:
    ver = plan["versions"][v]
    angle = t(f"render.angle.{ver.get('angle') or 'steady'}", lang)
    name = re.sub(r'[\\/:*?"<>|]', "_", f"{ver['title'] or plan['template_name']}_{angle}") + ".mp4"
    p = {"id": pdir_.name, "name": name, "source": video.name, "created": time.time(), "meta": probe(video),
         "cues": cues, "style": default_style(), "max_chars": MAX_CHARS, "proxy_ready": False,
         "from_plan": {"library": plan["library"], "plan": plan["id"], "version": v}}
    save_project(p)
    return p


def _update_plan(lid: str, pid: str, fn) -> None:
    with D._LOCK:
        plan = D.load_plan(lid, pid)
        fn(plan)
        f = D.pfile(lid, pid)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)


# ---------------------------------------------------------------------------
# Background music files
# ---------------------------------------------------------------------------
def list_music() -> list[dict]:
    out = []
    for f in sorted(MUSIC.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if f.suffix.lower() in MUSIC_EXT:
            out.append({"name": f.name, "duration": audio_duration(f), "size": f.stat().st_size})
    return out


def audio_duration(f: Path) -> float | None:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "format=duration:stream=codec_type",
                        "-of", "json", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    info = json.loads(r.stdout or "{}")
    if not info.get("streams"):
        return None
    try:
        return round(float(info["format"]["duration"]), 1)
    except (KeyError, TypeError, ValueError):
        return None


def music_name(name: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|]', "_", Path(name).stem).strip(" .") or "music"
    ext = Path(name).suffix.lower()
    if ext not in MUSIC_EXT:
        raise AppError("music.badType")
    return stem[:80] + ext


def music_path(name: str) -> Path:
    f = MUSIC / name
    if f.parent != MUSIC or not f.is_file():
        raise AppError("music.notFound", status=404)
    return f
