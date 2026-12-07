"""剪辑与导出。

project.json 里只记“剪掉哪些时间段”，原视频和字幕都不动，所以随时能恢复。
剪掉的区间由前端算好(文字剪辑 + 按时间剪 + 去停顿合并后)存在 edit.removed，这里只负责应用。
"""
from __future__ import annotations

import time

import subtitle as core

from .media import ffmpeg_progress, qsv_available, video_encoder_args, video_fps
from .projects import WORK, cues_objs, load_project, out_name, save_project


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
