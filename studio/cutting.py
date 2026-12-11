"""Cutting and export.

project.json only records which time ranges are cut; the original video and subtitles are untouched, so everything can be restored.
The front end computes the cut ranges (text cuts + time cuts + pause removal, merged) into edit.removed; this module only applies them.
"""
from __future__ import annotations

import time

import subtitle as core

from . import audio as AU
from .i18n import AppError, t
from .jobs import say
from .media import ffmpeg_progress, qsv_available, video_encoder_args, video_fps
from .projects import WORK, cues_objs, en_first, load_project, out_name, save_project, sub_lang


def project_fps(p: dict) -> float | None:
    """Frame rate: old projects that never stored it get probed once and saved."""
    if "fps" not in p["meta"]:
        p["meta"]["fps"] = video_fps(WORK / p["id"] / p["source"])
        save_project(p)
    return p["meta"]["fps"]


def keep_segments(p: dict) -> list[tuple[float, float]]:
    """Return the segments to keep [(start, end), ...] in source time; the whole video when nothing is cut.
    Cut points snap to frame boundaries: video can only be cut on whole frames while audio is sample-accurate,
    so without snapping every cut shifts audio against video by a few ms, which becomes visible desync after dozens of cuts."""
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
    """Convert cues from source time to cut time; cues that are cut entirely are dropped."""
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
            out.append(core.Cue(s, e, c.text, c.en))
    return out


def cut_filter(keep: list[tuple[float, float]], has_audio: bool, video_tail: str, fps: float | None,
               ain: str = "[0:a]", aout: str = "[aout]") -> str:
    """Build the FFmpeg filter: trim each kept segment, then concat them.
    Audio segments get a 10 ms fade in/out at both ends to avoid a click at each cut.
    ain / aout: where the sound comes from and goes (the audio edits mix before and after the cut, audio.export_plan)."""
    n = len(keep)
    # Cut points are already on frame times; shift the video trim back 1/4 frame so float error never adds or drops a frame
    eps = 0.25 / fps if fps else 0.0
    parts = [f"[0:v]split={n}" + "".join(f"[v{i}]" for i in range(n))]
    if has_audio:
        parts.append(f"{ain}asplit={n}" + "".join(f"[a{i}]" for i in range(n)))
    joined = ""
    for i, (a, b) in enumerate(keep):
        parts.append(f"[v{i}]trim=start={max(0.0, a - eps):.6f}:end={b - eps:.6f},setpts=PTS-STARTPTS[tv{i}]")
        joined += f"[tv{i}]"
        if has_audio:
            fade = f",afade=t=in:d=0.01,afade=t=out:st={max(0.0, b - a - 0.01):.3f}:d=0.01" if b - a > 0.05 else ""
            parts.append(f"[a{i}]atrim=start={a:.6f}:end={b:.6f},asetpts=PTS-STARTPTS{fade}[ta{i}]")
            joined += f"[ta{i}]"
    parts.append(f"{joined}concat=n={n}:v=1:a={1 if has_audio else 0}[vc]" + (aout if has_audio else ""))
    parts.append(f"[vc]{video_tail}[vout]")
    return ";\n".join(parts)


def cut_suffix(cut: bool, lang: str) -> str:
    """File name suffix for a cut video / SRT, in the UI language ("_粗剪" / "_cut")."""
    return t("file.cut", lang) if cut else ""


def task_export(job: dict, pid: str, mode: str, quality: int, burn: bool) -> None:
    lang = job["lang"]
    p = load_project(pid)
    d = WORK / pid
    out_dir = d / "output"
    out_dir.mkdir(exist_ok=True)
    keep = keep_segments(p)
    cut = is_cut(p, keep)
    if not keep:
        raise AppError("export.allCut")
    mix = AU.export_plan(p, keep)   # re-recorded lines, voice-over, muted ranges; None when there are none
    if not burn and not cut and not mix:
        raise AppError("export.nothing")
    cues = cues_objs(p)
    if cut:
        cues = remap_cues(cues, keep)
    lang_sub = sub_lang(p)
    if burn and not any(core.cue_lines(c, lang_sub) for c in cues):
        raise AppError("export.noCues")
    out_len = sum(b - a for a, b in keep)

    ass = out_dir / "burn.ass"
    if cues:
        core.write_srt(cues, out_dir / out_name(p, cut_suffix(cut, lang) + ".srt"), lang_sub, en_first(p))  # same timeline as the video
    if burn:
        core.write_ass(cues, ass, (p["meta"]["w"], p["meta"]["h"]), p["style"])
    suffix = cut_suffix(cut, lang) + (t("file.burn", lang) if burn else "")
    out = out_dir / out_name(p, f"{suffix}.mp4")
    tmp = out_dir / "export.tmp.mp4"
    acodec = p["meta"].get("acodec")
    hw = mode == "fast" and qsv_available()
    engine = t("export.engineHw" if hw else "export.engineCpu", lang)
    # 10-bit phone video must become 8-bit first; the iGPU encoder only accepts nv12
    tail = (f"ass={ass.name}," if burn else "") + f"format={'nv12' if hw else 'yuv420p'}"
    src = str((d / p["source"]).resolve())

    if cut or mix:
        # There may be hundreds of segments: write the filter to a file to avoid an overlong command line
        has_audio = bool(acodec) or bool(mix)
        if mix and cut:
            graph = [*mix["pre"], cut_filter(keep, True, tail, p["meta"].get("fps"), "[asrc]", "[acut]"), *mix["post"]]
        elif mix:
            graph = [*mix["pre"], f"[0:v]{tail}[vout]", "[asrc]anull[acut]", *mix["post"]]
        else:
            graph = [cut_filter(keep, has_audio, tail, p["meta"].get("fps"))]
        script = out_dir / "cut_filter.txt"
        script.write_text(";\n".join(graph), encoding="utf-8")
        maps = ["-map", "[vout]"] + (["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"] if has_audio else [])
        extra = [x for f in (mix["inputs"] if mix else []) for x in ("-i", str(f.resolve()))]
        cmd = ["ffmpeg", "-y", "-i", src, *extra, "-/filter_complex", script.name, *maps]
        if cut:
            say(job, "export.cutting", burn=t("export.cuttingBurn", lang) if burn else "", engine=engine, n=len(keep))
        else:
            say(job, "export.mixing", engine=engine)
    else:
        audio = ["-c:a", "copy"] if acodec in ("aac", "mp3") else (["-c:a", "aac", "-b:a", "192k"] if acodec else ["-an"])
        cmd = ["ffmpeg", "-y", "-i", src, "-vf", tail, *audio]
        say(job, "export.burning", engine=engine)
    t0 = time.time()
    ffmpeg_progress([*cmd, *video_encoder_args(mode, quality), "-movflags", "+faststart", str(tmp.resolve())],
                    out_len, job, 0, 1, cwd=out_dir)
    tmp.replace(out)
    say(job, "export.done", s=f"{time.time() - t0:.0f}")
    job["output"] = out.name
    p = load_project(pid)
    p["last_export"] = {"file": out.name, "time": time.time()}
    save_project(p)
