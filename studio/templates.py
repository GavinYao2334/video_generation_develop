"""Style templates: a hit video someone liked, turned into a reusable description of how it is made.

A reference video is a library of kind "reference" holding one video. It goes through the same steps as footage
(shot cuts, keyframes, speech, then the vision model per shot, with the reference prompt), and then the text model
summarizes the whole video into a template: structure (sections), rhythm, caption and on-screen text style,
voice-over. The numbers (duration, shot count, shot lengths, speech rate) are measured here, not by the model.

Templates keep only abstract features: no pictures, music or original wording. The summary is checked for text
copied from the video's speech or on-screen text, and the model is asked to rewrite it if any is found.

workspace/templates/<id>/template.json
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from . import library as L
from . import understand as U
from .config import WORKSPACE
from .i18n import AppError
from .jobs import say
from .llm import LLMError, Usage, chat_json, text_config

TEMPLATES = WORKSPACE / "templates"
TEMPLATES.mkdir(parents=True, exist_ok=True)
SUMMARY_VERSION = "tpl-v1"
_LOCK = threading.Lock()

# Rough size of the summary request, for the estimate shown before starting
EST_SUM_BASE, EST_SUM_PER_SHOT, EST_SUM_OUT = 1200, 110, 1300
COPY_RUN = 8   # this many characters in a row taken from the video's own text counts as copying


# ---------------------------------------------------------------------------
# Formats: what the model returns, and what the page may save
# ---------------------------------------------------------------------------
class SectionDraft(BaseModel):
    role: str = Field(min_length=1, max_length=20)
    # Shot range; not range-checked here: fit_sections repairs gaps, overlaps and bad numbers for free,
    # which is cheaper than asking the model again
    first: int = 0
    last: int = 0
    visual: str = Field(min_length=1, max_length=300)
    copy_pattern: str = Field("", max_length=200)
    overlay: str = Field("", max_length=200)


class TemplateDraft(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    summary: str = Field(min_length=1, max_length=300)
    rhythm: str = Field(min_length=1, max_length=400)
    sections: list[SectionDraft] = Field(min_length=1, max_length=10)
    caption_style: str = Field("", max_length=300)
    overlay_style: str = Field("", max_length=300)
    voiceover: str = Field("", max_length=300)
    tips: list[str] = Field(default_factory=list, max_length=8)


class SectionDoc(BaseModel):
    role: str = Field(min_length=1, max_length=20)
    duration: float = Field(ge=0, le=600)
    shots: int = Field(ge=0, le=500)
    visual: str = Field("", max_length=300)
    copy_pattern: str = Field("", max_length=200)
    overlay: str = Field("", max_length=200)
    first: int | None = None   # which shots of the reference video this section covers (1-based), if known
    last: int | None = None


class TemplateEdit(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    summary: str = Field("", max_length=300)
    rhythm: str = Field("", max_length=400)
    sections: list[SectionDoc] = Field(min_length=1, max_length=20)
    caption_style: str = Field("", max_length=300)
    overlay_style: str = Field("", max_length=300)
    voiceover: str = Field("", max_length=300)
    tips: list[str] = Field(default_factory=list, max_length=10)


# ---------------------------------------------------------------------------
# Measuring the reference video
# ---------------------------------------------------------------------------
def ordered_shots(lib: dict) -> list[dict]:
    return sorted(lib["shots"], key=lambda s: s["start"] or 0)


def speech_stats(d: Path, src: dict | None, duration: float) -> tuple[float | None, float | None]:
    """(characters per second while speaking, share of the video with speech). None when there is (almost) no speech.
    One unit = one Chinese character or one English word, as the speech model returns them."""
    f = d / "asr" / f"{src['id']}.json" if src else None
    if not f or not f.exists():
        return None, None
    sentences = [s for s in json.loads(f.read_text(encoding="utf-8"))["sentences"] if s]
    units = sum(len(s) for s in sentences)
    spoken = sum(max(0.0, s[-1]["end"] - s[0]["start"]) for s in sentences)
    if units < 5 or spoken <= 0:
        return None, None
    return round(units / spoken, 1), round(min(1.0, spoken / max(duration, 0.1)), 2)


def ref_stats(lib: dict) -> dict:
    """Numbers measured from the reference video itself (the model is not asked for these)."""
    shots = ordered_shots(lib)
    src = lib["sources"][0] if lib["sources"] else None
    dur = float(src["meta"].get("duration") or 0) if src else 0.0
    lens = [s["duration"] or 0 for s in shots]
    n = len(shots)
    cps, ratio = speech_stats(L.LIBS / lib["id"], src, dur)
    return {"duration": round(dur, 1), "shot_count": n, "avg_shot": round(dur / n, 2) if n else 0,
            "min_shot": round(min(lens), 2) if lens else 0, "max_shot": round(max(lens), 2) if lens else 0,
            "first3_cuts": sum(1 for s in shots if 0 < (s["start"] or 0) < 3),
            "durations": [round(x, 2) for x in lens],
            "orientation": L.orientation(src["meta"]["w"], src["meta"]["h"]) if src else None,
            "speech_cps": cps, "speech_ratio": ratio}


def check_ready(lib: dict) -> None:
    """A template can be made once the reference video is fully analyzed (cuts and speech)."""
    if L.kind_of(lib) != "reference":
        raise AppError("ref.notReference")
    if not lib["sources"]:
        raise AppError("ref.noVideo")
    if L.running_job(lib["id"]) or any(s["status"] == "new" or s["asr"] == "pending" for s in lib["sources"]):
        raise AppError("ref.waitAnalysis", status=409)
    if not lib["shots"]:
        raise AppError("ref.noShots")


# ---------------------------------------------------------------------------
# The summary request
# ---------------------------------------------------------------------------
SIZE_ZH = {"closeup": "特写", "close": "近景", "medium": "中景", "full": "全景", "wide": "远景"}
CAM_ZH = {"static": "固定", "pan": "横摇", "tilt": "竖摇", "push": "推近", "pull": "拉远", "follow": "跟拍",
          "handheld": "手持", "aerial": "航拍", "other": "其他运镜"}
ORIENT_ZH = {"vertical": "竖屏", "horizontal": "横屏", "square": "方形"}

SUMMARY_PROMPT = """你是短视频编导。下面是一条爆款短视频的逐镜头拆解（由程序自动分析得到）。请总结它的风格，写成一份能套用到其他素材上的“风格模板”。

{stats}

逐镜头拆解（#序号 起止时间（时长）景别 运镜 | 画面 | 其他）：
{rows}

要求：
1. 只总结抽象的方法：结构、节奏、画面安排、文案套路、字幕和花字的样式。不要照抄原视频的口播、字幕、花字或标题；举例句式时用“……”代替具体内容，比如“你见过……的……吗？”。
2. sections：按时间顺序把全部 {n} 个镜头分成{parts}。每段写：
   - role：这一段的作用，比如 钩子、场景递进、卖点、氛围、行动号召
   - first、last：这一段从第几个镜头到第几个镜头（镜头序号，前后相接，覆盖 1 到 {n}）
   - visual：这一段拍什么、怎么拍（景别、运镜、手法）
   - copy_pattern：这一段口播或字幕的写法套路，没有就填空字符串
   - overlay：这一段花字怎么用，没有就填空字符串
3. 只输出一个 JSON 对象，不要其他文字，字段：
   - name：给这个模板起个名字，10 字以内，比如“民宿探店风”
   - summary：一句话说明这种风格适合什么内容、给人什么感觉
   - rhythm：节奏怎么安排：快慢变化、切换频率、哪里放慢
   - sections：见上
   - caption_style：逐句字幕的样式（颜色、大小、位置、关键词强调）；看不出来就说明
   - overlay_style：标题和花字的样式和用法
   - voiceover：口播的特点：有没有、第几人称、语速、语气；没有口播就说明靠什么传达信息
   - tips：3~6 条用这个模板拍摄和剪辑时的要点（字符串数组）
用{lang}填写。"""


def shot_row(i: int, s: dict) -> str:
    t = s.get("tags") or {}
    head = f"#{i} {s['start']:.1f}–{s['end']:.1f}s（{s['duration']:.1f}s）"
    if not t:
        parts = [head, "（画面分析失败）"]
    else:
        parts = [f"{head} {SIZE_ZH.get(t.get('shot_size'), '')} {CAM_ZH.get(t.get('camera'), '')}",
                 "画面：" + t["content"]]
        if t.get("presenter"):
            parts.append("有人出镜")
        for key, label in (("overlay_text", "花字"), ("caption_text", "字幕")):
            if t.get(key):
                parts.append(f"{label}：「{t[key]}」")
        for key, label in (("text_style", "文字样式"), ("technique", "手法")):
            if t.get(key):
                parts.append(f"{label}：{t[key]}")
    if s.get("transcript"):
        parts.append(f"口播：「{s['transcript']}」")
    return " | ".join(parts)


def stats_text(st: dict) -> str:
    out = (f"整体数据：时长 {st['duration']} 秒，{st['shot_count']} 个镜头，平均每个镜头 {st['avg_shot']} 秒"
           f"（最短 {st['min_shot']} 秒，最长 {st['max_shot']} 秒），前 3 秒切换 {st['first3_cuts']} 次，"
           f"{ORIENT_ZH.get(st['orientation'], '')}画面。")
    if st["speech_cps"]:
        out += f"口播语速每秒约 {st['speech_cps']} 字，有口播的时间约占全片 {round(st['speech_ratio'] * 100)}%。"
    else:
        out += "几乎没有口播。"
    return out


def build_summary(lib: dict, st: dict, lang: str) -> list:
    rows = "\n".join(shot_row(i, s) for i, s in enumerate(ordered_shots(lib), 1))
    n = st["shot_count"]
    parts = " 1 段" if n == 1 else f" {min(2, n)}~{min(8, n)} 段"
    text = SUMMARY_PROMPT.format(stats=stats_text(st), rows=rows, n=n, parts=parts,
                                 lang=U.LANG_NAME.get(lang, "简体中文"))
    return [{"role": "user", "content": text}]


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text or "").lower()


def source_texts(lib: dict) -> list[str]:
    """Everything said or written in the reference video, normalized (no punctuation or spaces)."""
    out = []
    for s in lib["shots"]:
        t = s.get("tags") or {}
        out += [_norm(x) for x in (s.get("transcript"), t.get("overlay_text"), t.get("caption_text")) if x]
    return [x for x in out if len(x) >= COPY_RUN]


def copied(draft: TemplateDraft, sources: list[str]) -> str | None:
    """The first run of COPY_RUN+ characters in the draft that also appears in the video's own text, if any."""
    fields = [draft.name, draft.summary, draft.rhythm, draft.caption_style, draft.overlay_style, draft.voiceover,
              *draft.tips, *(x for sec in draft.sections for x in (sec.role, sec.visual, sec.copy_pattern, sec.overlay))]
    for f in fields:
        n = _norm(f)
        for i in range(len(n) - COPY_RUN + 1):
            win = n[i:i + COPY_RUN]
            if any(win in src for src in sources):
                return win
    return None


def fit_sections(draft: TemplateDraft, shots: list[dict]) -> list[dict]:
    """Sections as saved: the model's shot ranges made contiguous over all shots (sorted, no gaps or overlaps),
    with duration and shot count measured from the video."""
    n = len(shots)
    out, nxt = [], 1
    for sec in sorted(draft.sections, key=lambda x: x.first):
        if nxt > n:
            break
        last = min(max(sec.last, nxt), n)
        out.append([sec, nxt, last])
        nxt = last + 1
    out[-1][2] = n
    return [{"role": sec.role, "duration": round(shots[b - 1]["end"] - shots[a - 1]["start"], 1), "shots": b - a + 1,
             "visual": sec.visual, "copy_pattern": sec.copy_pattern, "overlay": sec.overlay, "first": a, "last": b}
            for sec, a, b in out]


# ---------------------------------------------------------------------------
# Estimate and job
# ---------------------------------------------------------------------------
def estimate(lid: str, lang: str) -> dict:
    """What making a template would cost: tagging the shots not yet tagged (vision) plus the summary (text)."""
    lib = L.load_library(lid)
    check_ready(lib)
    und = U.estimate(lid, lang)
    tcfg = text_config()
    tu = Usage(tcfg)
    tu.prompt = EST_SUM_BASE + EST_SUM_PER_SHOT * len(lib["shots"])
    tu.completion = EST_SUM_OUT
    summary = {"prompt": tu.prompt, "completion": tu.completion, "cost": tu.as_dict()["cost"], "model": tcfg["model"]}
    paid_shots = und["shots"] - und["cached"]
    vcost = 0.0 if not paid_shots else und["cost"]
    cost = None if vcost is None or summary["cost"] is None else round(vcost + summary["cost"], 4)
    tokens = und["prompt"] + und["completion"] + tu.prompt + tu.completion
    return {"understand": und, "summary": summary, "tokens": tokens, "cost": cost}


def task_template(job: dict, lid: str, vcfg: dict, tcfg: dict) -> None:
    """Tag the shots that have no tags yet, then summarize the video into a template (a new one, or the
    reference's existing template is overwritten, keeping its name). job["result"] = template id."""
    lang = job["lang"]
    stop = U.STOPS.setdefault(job["id"], threading.Event())
    vu, tu = Usage(vcfg), Usage(tcfg)
    failed = 0
    tokens = lambda: f"{vu.prompt + vu.completion + tu.prompt + tu.completion:,}"  # noqa: E731
    try:
        todo = U.targets(L.load_library(lid), None)
        if todo:
            _, failed = U.run_shots(job, lid, todo, vcfg, vu, stop, lo=0.0, hi=0.8)
        if stop.is_set():
            say(job, "tpl.stopped", tokens=tokens())
            return
        lib = L.load_library(lid)
        if not any(s.get("tags") for s in lib["shots"]):
            raise AppError("tpl.allFailed")
        job["progress"] = 0.85
        say(job, "tpl.summarizing", model=tcfg["model"])
        st = ref_stats(lib)
        sources = source_texts(lib)

        def check(draft: TemplateDraft) -> str | None:
            run = copied(draft, sources)
            if run:
                return (f"模板里有一段和原视频的口播或画面文字一样（“{run}”）。模板只能写抽象的套路，"
                        "请改写成描述，或者用“……”代替具体内容。")
            return None
        try:
            draft = chat_json(tcfg, build_summary(lib, st, lang), TemplateDraft, tu, stop, check=check)
        except LLMError as e:
            if e.key == "llm.stopped":
                say(job, "tpl.stopped", tokens=tokens())
                return
            raise
        doc = save_draft(lib, st, draft, tcfg, lang)
        job["result"] = doc["id"]
        job["progress"] = 1.0
        if failed:
            say(job, "tpl.doneFailed", name=doc["name"], failed=failed, tokens=tokens())
        else:
            say(job, "tpl.done", name=doc["name"], tokens=tokens())
    finally:
        U.STOPS.pop(job["id"], None)
        U.add_usage(lid, vu)
        U.add_usage(lid, tu)


def save_draft(lib: dict, st: dict, draft: TemplateDraft, tcfg: dict, lang: str) -> dict:
    old = template_exists(lib.get("template"))
    now = time.time()
    doc = {"id": old["id"] if old else uuid.uuid4().hex[:10],
           "name": old["name"] if old else draft.name,
           "summary": draft.summary, "rhythm": draft.rhythm,
           "sections": fit_sections(draft, ordered_shots(lib)),
           "caption_style": draft.caption_style, "overlay_style": draft.overlay_style,
           "voiceover": draft.voiceover, "tips": [x for x in draft.tips if x.strip()],
           "stats": st, "reference": lib["id"], "reference_name": lib["name"],
           "model": tcfg["model"], "version": SUMMARY_VERSION, "lang": lang,
           "created": old["created"] if old else now, "updated": now, "edited": False}
    write_template(doc)

    def link(lb):
        lb["template"] = doc["id"]
    L.update_library(lib["id"], link)
    return doc


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def tfile(tid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", tid or ""):
        raise AppError("tpl.notFound", status=404)
    return TEMPLATES / tid / "template.json"


def template_exists(tid: str | None) -> dict | None:
    try:
        return load_template(tid) if tid else None
    except AppError:
        return None


def load_template(tid: str) -> dict:
    f = tfile(tid)
    if not f.exists():
        raise AppError("tpl.notFound", status=404)
    return json.loads(f.read_text(encoding="utf-8"))


def write_template(doc: dict) -> None:
    f = tfile(doc["id"])
    with _LOCK:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)


def list_templates() -> list[dict]:
    out = []
    for f in TEMPLATES.glob("*/template.json"):
        doc = json.loads(f.read_text(encoding="utf-8"))
        out.append({k: doc.get(k) for k in ("id", "name", "summary", "reference", "reference_name",
                                            "created", "updated", "edited")}
                   | {"duration": doc["stats"]["duration"], "shot_count": doc["stats"]["shot_count"],
                      "sections": len(doc["sections"])})
    return sorted(out, key=lambda x: x["updated"], reverse=True)


def get_template(tid: str) -> dict:
    doc = load_template(tid)
    ref = doc.get("reference")
    doc["reference_exists"] = bool(ref) and (L.LIBS / ref / "library.json").exists()
    return doc


def edit_template(tid: str, body: dict) -> dict:
    """Changes made on the page. Checked against TemplateEdit; measured stats and the reference link are kept."""
    doc = load_template(tid)
    try:
        clean = TemplateEdit.model_validate(body).model_dump()
    except ValidationError as e:
        raise AppError("tpl.badEdit", detail=str(e)[:300]) from None
    clean["tips"] = [x.strip() for x in clean["tips"] if x.strip()]
    doc.update(clean, edited=True, updated=time.time())
    write_template(doc)
    return doc


def delete_template(tid: str) -> None:
    f = tfile(tid)
    if not f.exists():
        raise AppError("tpl.notFound", status=404)
    with _LOCK:
        for x in f.parent.iterdir():
            x.unlink()
        f.parent.rmdir()
