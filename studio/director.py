"""Edit plans: the text model picks shots from a footage batch following a style template and writes the captions.

A plan is one request (template + brief) with 1-3 versions, each with its own angle (steady / selling points / mood).
A version is an edit list: segments of (shot, in, out, role, caption, overlay, audio), in/out in seconds counted
from the start of the shot. The model only reads the shots' text tags, never the pictures.

What code can fix, code fixes, for free: in/out are clamped to the shot, and segment lengths are scaled so the total
meets the target duration. What it can't (unknown or excluded shots, a shot used twice, a must-use shot left out,
words banned in advertising) goes back to the model; if the retries run out, the last answer is kept and the
problems are shown on the storyboard (the same checks run every time a plan is opened or edited).

workspace/libraries/<batch id>/plans/<plan id>.json
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import library as L
from . import templates as T
from . import understand as U
from .i18n import AppError, t
from .jobs import say
from .llm import LLMError, Usage, chat_json, client
from .projects import WORK

PROMPT_VERSION = "plan-v1"
MIN_SEG = 0.6                 # seconds; shorter segments flash by
PHOTO_MIN, PHOTO_MAX = 1.0, 5.0
ANGLES = ("steady", "selling", "mood")
PLATFORMS = ("douyin", "xiaohongshu", "any")
# Rough size of one version's request, for the estimate shown before starting
EST_BASE, EST_PER_SHOT, EST_PER_SEG_OUT, EST_OUT_BASE = 1800, 85, 75, 200
# Phrases advertising law (广告法) forbids or that platforms flag; checked in titles, captions and overlays
BANNED = ["最好", "最佳", "最美", "最低", "最高", "最大", "最便宜", "最优", "最强", "最新", "最先进", "最受欢迎",
          "最专业", "最舒适", "第一", "唯一", "顶级", "极致", "首选", "首家", "独家", "国家级", "世界级", "全网",
          "史上", "绝对", "100%", "百分百", "万能", "永久", "王牌", "冠军", "无敌", "No.1", "NO.1", "No1"]


# ---------------------------------------------------------------------------
# Formats
# ---------------------------------------------------------------------------
class Segment(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    shot: str = Field(min_length=1, max_length=12)
    in_: float = Field(0.0, alias="in")
    out: float = 0.0
    role: str = Field("", max_length=20)
    caption: str = Field("", max_length=80)
    overlay: str = Field("", max_length=40)
    audio: Literal["original", "mute"] = "mute"


class PlanDraft(BaseModel):
    title: str = Field(min_length=1, max_length=40)
    hashtags: list[str] = Field(default_factory=list, max_length=10)
    segments: list[Segment] = Field(min_length=1, max_length=60)


class VersionEdit(BaseModel):
    """What the storyboard may save for one version."""
    title: str = Field("", max_length=60)
    hashtags: list[str] = Field(default_factory=list, max_length=12)
    segments: list[Segment] = Field(min_length=1, max_length=80)


class Brief(BaseModel):
    template: str
    duration: float = Field(ge=5, le=600)
    platform: Literal["douyin", "xiaohongshu", "any"] = "douyin"
    highlights: str = Field("", max_length=300)
    tone: str = Field("", max_length=60)
    versions: int = Field(2, ge=1, le=3)


def seg_dict(s: Segment) -> dict:
    return s.model_dump(by_alias=True)


# ---------------------------------------------------------------------------
# Fixing and checking an edit list
# ---------------------------------------------------------------------------
def shot_map(lib: dict) -> dict:
    return {s["id"]: s for s in lib["shots"]}


def seg_len(seg: dict) -> float:
    return max(0.0, seg["out"] - seg["in"])


def normalize(seg: dict, shots: dict) -> None:
    """Keep in/out inside the shot (photos: 0 .. shown seconds). Unknown shots are left for the checks to report."""
    sh = shots.get(seg["shot"])
    if not sh:
        return
    if sh["type"] == "photo":
        seg["in"] = 0.0
        seg["out"] = round(min(max(seg["out"], PHOTO_MIN), PHOTO_MAX), 2)
        return
    dur = sh["duration"]
    a = min(max(seg["in"], 0.0), max(0.0, dur - MIN_SEG))
    b = min(max(seg["out"], a + MIN_SEG), dur)
    seg["in"], seg["out"] = round(a, 2), round(b, 2)


def max_len(seg: dict, shots: dict) -> float:
    sh = shots.get(seg["shot"])
    if not sh:
        return seg_len(seg)
    return PHOTO_MAX if sh["type"] == "photo" else sh["duration"]


def min_len(seg: dict, shots: dict) -> float:
    sh = shots.get(seg["shot"])
    return PHOTO_MIN if sh and sh["type"] == "photo" else MIN_SEG


def tolerance(target: float) -> float:
    return max(1.5, target * 0.08)


def fit_duration(segs: list[dict], shots: dict, target: float) -> None:
    """Scale segment lengths (inside what each shot allows) so the total gets close to the target.
    A video segment that has to grow past the end of its shot starts earlier instead."""
    for _ in range(5):
        total = sum(seg_len(s) for s in segs)
        diff = target - total
        if abs(diff) <= tolerance(target) / 2:
            return
        room = [s for s in segs if shots.get(s["shot"]) and
                (seg_len(s) < max_len(s, shots) - 0.05 if diff > 0 else seg_len(s) > min_len(s, shots) + 0.05)]
        weight = sum(seg_len(s) for s in room)
        if not room or weight <= 0:
            return
        for s in room:
            new = seg_len(s) + diff * seg_len(s) / weight
            new = min(max(new, min_len(s, shots)), max_len(s, shots))
            sh = shots[s["shot"]]
            if sh["type"] == "photo":
                s["out"] = round(new, 2)
                continue
            s["out"] = s["in"] + new
            if s["out"] > sh["duration"]:
                s["out"] = sh["duration"]
                s["in"] = max(0.0, sh["duration"] - new)
            s["in"], s["out"] = round(s["in"], 2), round(s["out"], 2)


def banned_in(text: str) -> str | None:
    return next((w for w in BANNED if w.lower() in (text or "").lower()), None)


def check_version(lib: dict, ver: dict, target: float, lang: str) -> list[dict]:
    """Problems of one version, as [{level: error|warn, text, seg}] (seg: 0-based index, or None for the whole)."""
    shots = shot_map(lib)
    out = []

    def add(level, key, seg=None, **kw):
        out.append({"level": level, "key": key, "text": t(key, lang, **kw), "seg": seg})

    first_use = {}
    for k, seg in enumerate(ver["segments"]):
        i = k + 1
        sh = shots.get(seg["shot"])
        if not sh:
            add("error", "plan.chk.noShot", k, i=i, shot=seg["shot"])
            continue
        if sh["status"] == "exclude":
            add("error", "plan.chk.excluded", k, i=i, shot=seg["shot"])
        if seg["shot"] in first_use:
            add("error", "plan.chk.dup", k, i=i, shot=seg["shot"], j=first_use[seg["shot"]] + 1)
        first_use.setdefault(seg["shot"], k)
        d = seg_len(seg)
        if d < MIN_SEG - 0.01:
            add("warn", "plan.chk.short", k, i=i, d=f"{d:.1f}")
        for field in ("caption", "overlay"):
            w = banned_in(seg.get(field))
            if w:
                add("warn", "plan.chk.words", k, i=i, word=w)
        cap = re.sub(r"\s+", "", seg.get("caption") or "")
        if d > 0 and len(cap) > d * 6 + 3:
            add("warn", "plan.chk.capLong", k, i=i, n=len(cap), d=f"{d:.1f}")
    w = banned_in(ver.get("title"))
    if w:
        add("warn", "plan.chk.titleWords", None, word=w)
    total = sum(seg_len(s) for s in ver["segments"])
    if abs(total - target) > tolerance(target):
        add("warn", "plan.chk.total", None, total=f"{total:.1f}", target=f"{target:g}")
    for sh in lib["shots"]:
        if sh.get("must") and sh["status"] == "keep" and sh["id"] not in first_use:
            add("warn", "plan.chk.must", None, shot=sh["id"])
    return out


# Problems worth a paid retry: the model can fix them, code can't
RETRY_KEYS = {"plan.chk.noShot", "plan.chk.excluded", "plan.chk.dup", "plan.chk.words", "plan.chk.titleWords",
              "plan.chk.total", "plan.chk.must"}


def finish(lib: dict, segs: list[dict], target: float) -> list[dict]:
    shots = shot_map(lib)
    for s in segs:
        normalize(s, shots)
    fit_duration(segs, shots, target)
    return segs


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
PLATFORM_ZH = {"douyin": "抖音（节奏快，前 3 秒必须抓人）", "xiaohongshu": "小红书（重画面质感和实用信息，标题像笔记标题）",
               "any": "通用短视频平台"}
ANGLE_ZH = {"steady": "紧扣模板的结构和节奏，挑最稳妥、画面最好的镜头",
            "selling": "更突出卖点：开头直接亮出最大的卖点，卖点镜头多给时间，节奏更快",
            "mood": "更重氛围感：多用空镜和慢一点的节奏，文案更感性"}
TYPE_ZH = {"video": "视频", "photo": "照片"}
ORIENT_ZH = {"vertical": "竖屏", "horizontal": "横屏", "square": "方形"}
USE_ZH = {"opening": "开头", "selling_point": "卖点", "atmosphere": "氛围", "transition": "过渡", "ending": "结尾"}

PROMPT = """你是短视频剪辑师。请从下面的素材镜头里挑选、排序，按风格模板剪一条短视频，输出剪辑清单。

## 风格模板：{tpl_name}
{tpl}

## 这次的要求
- 目标时长：{duration} 秒（所有段落的 out - in 加起来）
- 平台：{platform}
- 要突出：{highlights}
- 语气：{tone}
- 必须用上的镜头：{must}
- 这个版本的思路：{angle}

## 可用镜头（只能从这里选；“可用 X 秒”是这个镜头最长能用多久）
{catalog}

## 输出
只输出一个 JSON 对象，不要其他文字：
{{"title": "标题，20 字以内，适合这个平台",
 "hashtags": ["3~6 个话题，不带 #"],
 "segments": [{{"shot": "镜头编号", "in": 从这个镜头的第几秒开始, "out": 到第几秒结束,
   "role": "这一段在模板里的作用", "caption": "这一段的字幕，一句话，按每秒 4~5 个字估算长度，没有就填空字符串",
   "overlay": "花字（画面上的大字标题），没有就填空字符串", "audio": "original 或 mute"}}]}}
规则：
1. 每个镜头最多用一次；in、out 在 0 和这个镜头的可用时长之间，out 大于 in；照片的 in 填 0，out 填展示几秒（1~4 秒）。
2. 所有段落加起来接近目标时长。
3. 段落顺序和作用照模板来；镜头内容要和段落作用对得上，优先用吸引力高的镜头。
4. 镜头里的口播正好是要说的话时，audio 填 original，caption 就写这段口播；其他填 mute。
5. 标题、字幕、花字不能用广告法禁止的极限词，比如“最”“第一”“顶级”“唯一”“绝对”“100%”。
6. 不要编造素材里没有的信息（价格、地名、设施），拿不准的就不写。
title、hashtags、caption、overlay 用{lang}写。"""

REGEN_PROMPT = """你是短视频剪辑师。下面是一条短视频的剪辑清单，请只重新写第 {k} 段，换一个不同的镜头或不同的写法。

## 风格模板：{tpl_name}
{tpl}

## 这次的要求
- 平台：{platform}；要突出：{highlights}；语气：{tone}

## 现在的剪辑清单
{current}

## 第 {k} 段
作用：{role}；时长约 {dur} 秒。{hint}

## 还没用过的镜头（只能从这里选）
{catalog}

只输出这一段的 JSON 对象，不要其他文字：
{{"shot": "镜头编号", "in": 秒, "out": 秒, "role": "{role}", "caption": "字幕", "overlay": "花字", "audio": "original 或 mute"}}
规则同前：in、out 在镜头可用时长之内；照片 in 填 0、out 填 1~4；不用广告法极限词；不编造素材里没有的信息。
caption、overlay 用{lang}写。"""


def template_text(tpl: dict) -> str:
    st = tpl["stats"]
    lines = [tpl.get("summary") or "",
             f"节奏：{tpl.get('rhythm') or ''}",
             f"参考视频：{st['duration']} 秒，{st['shot_count']} 个镜头，平均每个镜头 {st['avg_shot']} 秒，"
             f"前 3 秒切换 {st['first3_cuts']} 次。",
             "段落："]
    for i, sec in enumerate(tpl["sections"], 1):
        parts = [f"{i}. {sec['role']}（约 {sec['duration']} 秒，{sec['shots']} 个镜头）画面：{sec.get('visual') or ''}"]
        if sec.get("copy_pattern"):
            parts.append(f"文案：{sec['copy_pattern']}")
        if sec.get("overlay"):
            parts.append(f"花字：{sec['overlay']}")
        lines.append("；".join(parts))
    for key, label in (("overlay_style", "花字样式"), ("voiceover", "口播")):
        if tpl.get(key):
            lines.append(f"{label}：{tpl[key]}")
    if tpl.get("tips"):
        lines.append("要点：" + "；".join(tpl["tips"]))
    return "\n".join(lines)


def usable(lib: dict) -> list[dict]:
    """Shots the model may pick: kept and tagged."""
    return [s for s in lib["shots"] if s["status"] == "keep" and s.get("tags")]


def catalog_row(s: dict) -> str:
    tg = s["tags"]
    length = "照片" if s["type"] == "photo" else f"视频 可用 {s['duration']:.1f} 秒"
    parts = [s["id"], length, ORIENT_ZH.get(s["orientation"], ""),
             f"{T.SIZE_ZH.get(tg['shot_size'], '')} · {T.CAM_ZH.get(tg['camera'], '')}",
             tg["content"]]
    if tg.get("scene"):
        parts.append(f"场景：{tg['scene']}")
    if tg.get("use_for"):
        parts.append("适合：" + "、".join(USE_ZH.get(u, u) for u in tg["use_for"]))
    parts.append(f"吸引力 {tg.get('appeal', 3)}")
    if tg.get("mood"):
        parts.append("氛围：" + "、".join(tg["mood"]))
    if s.get("must"):
        parts.append("必用")
    if s.get("transcript"):
        parts.append(f"口播：「{s['transcript']}」")
    if tg.get("text_in_frame"):
        parts.append(f"画面文字：{tg['text_in_frame']}")
    if tg.get("note"):
        parts.append(f"注意：{tg['note']}")
    return " | ".join(parts)


def brief_lines(brief: dict, lib: dict) -> dict:
    must = [s["id"] for s in usable(lib) if s.get("must")]
    return {"platform": PLATFORM_ZH[brief["platform"]],
            "highlights": brief.get("highlights") or "没有特别要求，按素材里最吸引人的来",
            "tone": brief.get("tone") or "按模板", "must": "、".join(must) or "没有"}


def build_messages(lib: dict, tpl: dict, brief: dict, angle: str, lang: str) -> list:
    text = PROMPT.format(tpl_name=tpl["name"], tpl=template_text(tpl), duration=f"{brief['duration']:g}",
                         angle=ANGLE_ZH[angle], catalog="\n".join(catalog_row(s) for s in usable(lib)),
                         lang=U.LANG_NAME.get(lang, "简体中文"), **brief_lines(brief, lib))
    return [{"role": "user", "content": text}]


def segment_line(k: int, seg: dict) -> str:
    return (f"{k}. {seg['role']} | {seg['shot']} {seg['in']:.1f}-{seg['out']:.1f} 秒 | 字幕：{seg['caption']} | "
            f"花字：{seg['overlay']}")


# ---------------------------------------------------------------------------
# Estimate, job, single-segment rewrite
# ---------------------------------------------------------------------------
def check_ready(lid: str, brief: dict) -> tuple[dict, dict]:
    lib = L.load_library(lid)
    if L.kind_of(lib) != "footage":
        raise AppError("plan.notFootage")
    if L.running_job(lid) or L.running_job(lid, "understand"):
        raise AppError("plan.wait", status=409)
    if not usable(lib):
        raise AppError("plan.noTags")
    return lib, T.load_template(brief["template"])


def parse_brief(body: dict) -> dict:
    try:
        return Brief.model_validate(body).model_dump()
    except ValidationError as e:
        raise AppError("plan.badBrief", detail=str(e)[:300]) from None


def estimate(lid: str, body: dict, cfg: dict) -> dict:
    brief = parse_brief(body)
    lib, tpl = check_ready(lid, brief)
    n = len(usable(lib))
    segs = min(40, max(3, round(brief["duration"] / max(tpl["stats"]["avg_shot"] or 2.5, 1.0))))
    u = Usage(cfg)
    u.prompt = (EST_BASE + EST_PER_SHOT * n + 60 * len(tpl["sections"])) * brief["versions"]
    u.completion = (EST_OUT_BASE + EST_PER_SEG_OUT * segs) * brief["versions"]
    untagged = sum(1 for s in lib["shots"] if s["status"] == "keep" and not s.get("tags"))
    return {"versions": brief["versions"], "shots": n, "untagged": untagged, "prompt": u.prompt,
            "completion": u.completion, "cost": u.as_dict()["cost"], "model": cfg["model"]}


def task_plan(job: dict, lid: str, brief: dict, cfg: dict) -> None:
    """Make brief["versions"] versions at the same time, each with its own angle. job["result"] = plan id."""
    lang = job["lang"]
    stop = U.STOPS.setdefault(job["id"], threading.Event())
    usage = Usage(cfg)
    lib, tpl = check_ready(lid, brief)
    target = brief["duration"]
    angles = ANGLES[:brief["versions"]]
    done = [0]
    lock = threading.Lock()
    cl = client(cfg)

    def report():
        job["progress"] = 0.05 + 0.9 * done[0] / len(angles)
        tokens = f"{usage.prompt + usage.completion:,}"
        say(job, "plan.progress", i=done[0], n=len(angles), tokens=tokens)

    def one(angle):
        def check(draft: PlanDraft) -> str | None:
            ver = {"title": draft.title, "segments": finish(lib, [seg_dict(s) for s in draft.segments], target)}
            probs = [c["text"] for c in check_version(lib, ver, target, "zh") if c["key"] in RETRY_KEYS]
            return "剪辑清单有这些问题，请修改：\n" + "\n".join(probs) if probs else None
        draft = chat_json(cfg, build_messages(lib, tpl, brief, angle, lang), PlanDraft, usage, stop, cl,
                          check=check, lenient=True)
        ver = {"angle": angle, "title": draft.title, "hashtags": [h.strip().lstrip("#") for h in draft.hashtags if h.strip()],
               "segments": finish(lib, [seg_dict(s) for s in draft.segments], target), "edited": False}
        with lock:
            done[0] += 1
            report()
        return ver

    report()
    try:
        with ThreadPoolExecutor(len(angles)) as ex:
            results = list(ex.map(lambda a: _safe(one, a), angles))
    finally:
        U.STOPS.pop(job["id"], None)
        U.add_usage(lid, usage)
    if stop.is_set():
        say(job, "plan.stopped", tokens=f"{usage.prompt + usage.completion:,}")
        return
    versions = [r for r in results if isinstance(r, dict)]
    errors = [r for r in results if isinstance(r, LLMError)]
    if not versions:
        raise errors[0]
    now = time.time()
    plan = {"id": uuid.uuid4().hex[:10], "library": lid, "template": tpl["id"], "template_name": tpl["name"],
            "brief": brief, "model": cfg["model"], "version": PROMPT_VERSION, "lang": lang,
            "created": now, "updated": now, "usage": usage.as_dict(), "versions": versions}
    write_plan(lid, plan)
    job["result"] = plan["id"]
    job["progress"] = 1.0
    tokens = f"{usage.prompt + usage.completion:,}"
    if errors:
        say(job, "plan.doneSome", n=len(versions), failed=len(errors), tokens=tokens, error=errors[0].text(lang))
    else:
        say(job, "plan.done", n=len(versions), tokens=tokens)


def _safe(fn, arg):
    """A version that fails is reported, not fatal for the others (unless all fail)."""
    try:
        return fn(arg)
    except LLMError as e:
        return e


def regen_segment(lid: str, pid: str, v: int, k: int, hint: str, cfg: dict, lang: str) -> dict:
    """Ask the model for a new segment k of version v (a different shot or wording). Returns the updated version."""
    plan = load_plan(lid, pid)
    ver = _version(plan, v)
    if not 0 <= k < len(ver["segments"]):
        raise AppError("plan.noSegment", status=404)
    lib = L.load_library(lid)
    try:
        tpl = T.load_template(plan["template"])
    except AppError:
        tpl = {"name": plan["template_name"], "summary": "", "rhythm": "", "sections": [], "tips": [],
               "stats": {"duration": 0, "shot_count": 0, "avg_shot": 0, "first3_cuts": 0}}
    seg = ver["segments"][k]
    used = {s["shot"] for j, s in enumerate(ver["segments"]) if j != k}
    free = [s for s in usable(lib) if s["id"] not in used]
    if not free:
        raise AppError("plan.noFreeShots")
    current = "\n".join(segment_line(j + 1, s) for j, s in enumerate(ver["segments"]))
    text = REGEN_PROMPT.format(k=k + 1, tpl_name=tpl["name"], tpl=template_text(tpl), current=current,
                               role=seg["role"] or "（没写）", dur=f"{seg_len(seg):.1f}",
                               hint=f"要求：{hint}" if hint else "", catalog="\n".join(catalog_row(s) for s in free),
                               lang=U.LANG_NAME.get(lang, "简体中文"), **brief_lines(plan["brief"], lib))
    usage = Usage(cfg)
    shots = shot_map(lib)

    def check(new: Segment) -> str | None:
        probs = []
        sh = shots.get(new.shot)
        if not sh or new.shot in used:
            probs.append(f"镜头 {new.shot} 不在可用列表里")
        elif sh["status"] == "exclude":
            probs.append(f"镜头 {new.shot} 已被排除")
        for field in (new.caption, new.overlay):
            w = banned_in(field)
            if w:
                probs.append(f"文字里有广告法风险词“{w}”")
        return "；".join(probs) or None
    try:
        new = chat_json(cfg, [{"role": "user", "content": text}], Segment, usage, check=check, lenient=True)
    finally:
        U.add_usage(lid, usage)
    seg_new = seg_dict(new)
    normalize(seg_new, shots)
    # Keep the total: a rewrite much longer than the segment it replaces is cut back to the old length
    old = max(seg_len(seg), MIN_SEG)
    if seg_len(seg_new) > old * 1.5:
        seg_new["out"] = round(seg_new["in"] + old, 2)
    ver["segments"][k] = seg_new
    ver["edited"] = True
    plan["updated"] = time.time()
    write_plan(lid, plan)
    return with_checks(lib, plan, v, lang)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
_LOCK = threading.Lock()


def pfile(lid: str, pid: str):
    if not re.fullmatch(r"[0-9a-f]{10}", pid or ""):
        raise AppError("plan.notFound", status=404)
    return L.ldir(lid) / "plans" / f"{pid}.json"


def load_plan(lid: str, pid: str) -> dict:
    f = pfile(lid, pid)
    if not f.exists():
        raise AppError("plan.notFound", status=404)
    return json.loads(f.read_text(encoding="utf-8"))


def write_plan(lid: str, plan: dict) -> None:
    f = pfile(lid, plan["id"])
    with _LOCK:
        f.parent.mkdir(exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)


def _version(plan: dict, v: int) -> dict:
    if not 0 <= v < len(plan["versions"]):
        raise AppError("plan.noVersion", status=404)
    return plan["versions"][v]


def with_checks(lib: dict, plan: dict, v: int, lang: str) -> dict:
    ver = dict(plan["versions"][v])
    ver["checks"] = check_version(lib, ver, plan["brief"]["duration"], lang)
    ver["total"] = round(sum(seg_len(s) for s in ver["segments"]), 2)
    # Rendered into a subtitle project (render.py) that still exists?
    ver["project_exists"] = bool(ver.get("project")) and (WORK / ver["project"] / "project.json").exists()
    return ver


def get_plan(lid: str, pid: str, lang: str) -> dict:
    """The plan with every version's current checks (the batch may have changed since it was made)."""
    plan = load_plan(lid, pid)
    lib = L.load_library(lid)
    plan["versions"] = [with_checks(lib, plan, v, lang) for v in range(len(plan["versions"]))]
    return plan


def list_plans(lid: str) -> list[dict]:
    d = L.ldir(lid) / "plans"
    out = []
    for f in d.glob("*.json") if d.exists() else []:
        p = json.loads(f.read_text(encoding="utf-8"))
        out.append({"id": p["id"], "template_name": p["template_name"], "duration": p["brief"]["duration"],
                    "versions": len(p["versions"]), "title": p["versions"][0]["title"],
                    "created": p["created"], "updated": p["updated"]})
    return sorted(out, key=lambda x: x["created"], reverse=True)


def save_version(lid: str, pid: str, v: int, body: dict, lang: str) -> dict:
    """Edits from the storyboard. in/out are kept inside the shots; the duration is not re-fitted (the user decides)."""
    plan = load_plan(lid, pid)
    ver = _version(plan, v)
    try:
        clean = VersionEdit.model_validate(body)
    except ValidationError as e:
        raise AppError("plan.badEdit", detail=str(e)[:300]) from None
    lib = L.load_library(lid)
    shots = shot_map(lib)
    segs = [seg_dict(s) for s in clean.segments]
    for s in segs:
        normalize(s, shots)
    ver.update(title=clean.title, hashtags=[h.strip().lstrip("#") for h in clean.hashtags if h.strip()],
               segments=segs, edited=True)
    plan["updated"] = time.time()
    write_plan(lid, plan)
    return with_checks(lib, plan, v, lang)


def delete_plan(lid: str, pid: str) -> None:
    f = pfile(lid, pid)
    if not f.exists():
        raise AppError("plan.notFound", status=404)
    f.unlink()
