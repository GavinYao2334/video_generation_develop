"""Shot understanding: the vision model looks at each shot's keyframes (plus its speech) and returns tags.

Later stages (editing plans) only read these tags, never the pictures, so each shot is looked at once.
- Tags must match ShotTags; fixed-choice fields use English keys (the page translates them),
  free-text fields are written in the language of the request that started the job.
- A fingerprint of (keyframes, speech, prompt version, model, language) is the cache key in
  workspace/cache/understand/: the same shot is never paid for twice, even in another batch.
- Excluded shots are skipped. Shots whose tags were edited by hand are never overwritten,
  except when the user asks for that one shot again.
"""
from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import BaseModel, Field

from . import library as L
from .config import WORKSPACE
from .i18n import AppError
from .jobs import say
from .llm import LLMError, Usage, chat_json, client, image_part, vision_config

PROMPT_VERSION = "shot-v1"   # change when the prompt or schema changes, so old cache entries aren't reused
CACHE = WORKSPACE / "cache" / "understand"
CACHE.mkdir(parents=True, exist_ok=True)

# Rough size of one request, for the estimate shown before starting (real numbers come back in usage)
EST_TEXT_TOKENS, EST_OUT_TOKENS = 900, 220

STOPS: dict[str, threading.Event] = {}   # job id -> "stop" flag, set by the Stop button

ShotSize = Literal["closeup", "close", "medium", "full", "wide"]
Camera = Literal["static", "pan", "tilt", "push", "pull", "follow", "handheld", "aerial", "other"]
UseFor = Literal["opening", "selling_point", "atmosphere", "transition", "ending"]


class ShotTags(BaseModel):
    content: str = Field(min_length=1, max_length=200)
    scene: str = Field("", max_length=40)
    subjects: list[str] = Field(default_factory=list, max_length=8)
    shot_size: ShotSize
    camera: Camera
    mood: list[str] = Field(default_factory=list, max_length=5)
    use_for: list[UseFor] = Field(default_factory=list)
    appeal: int = Field(ge=1, le=5)
    has_face: bool = False
    has_plate: bool = False
    text_in_frame: str = Field("", max_length=200)
    note: str = Field("", max_length=200)


PROMPT = """你是短视频剪辑助理，负责整理拍摄素材。{what}{speech}

请只根据画面和口播描述这个镜头，不要猜测画面里看不出来的东西（比如人名、店名，除非画面上有字写着）。
只输出一个 JSON 对象，不要其他文字。字段：
- content：一句话描述画面内容和主体在做什么，30 字以内
- scene：场景或地点类型，比如 庭院、客房、餐厅、街道、湖边
- subjects：画面主体，1~5 个词
- shot_size：景别，只能是 closeup（特写）、close（近景）、medium（中景）、full（全景）、wide（远景）之一
- camera：运镜，只能是 static（固定）、pan（横摇）、tilt（竖摇）、push（推近）、pull（拉远）、follow（跟拍）、handheld（手持晃动）、aerial（航拍）、other（其他）之一。照片填 static
- mood：氛围，1~3 个词，比如 温暖、安静、热闹
- use_for：在一条宣传短视频里适合放的位置，可以多选：opening（开头抓眼球）、selling_point（展示卖点）、atmosphere（氛围空镜）、transition（过渡）、ending（结尾）
- appeal：作为短视频素材的吸引力，1~5 的整数，5 最好
- has_face：有没有能看清的人脸，true 或 false
- has_plate：有没有能看清的车牌，true 或 false
- text_in_frame：画面里出现的文字，照原样抄写，没有就填空字符串
- note：画面问题或需要注意的地方，比如 略暗、有路人入镜、构图偏，没有就填空字符串
content、scene、subjects、mood、note 用{lang}填写。"""

LANG_NAME = {"zh": "简体中文", "en": "英文"}


def build_messages(shot: dict, d, lang: str) -> list:
    if shot["type"] == "photo":
        what = "下面是一张照片。"
    else:
        what = f"下面是同一个镜头按时间顺序的 {len(shot['keyframes'])} 张画面（开头、中间、结尾），这个镜头长 {shot['duration']:.1f} 秒。"
    speech = f"\n这段画面里的口播：「{shot['transcript']}」" if shot.get("transcript") else "\n这段画面里没有口播。"
    text = PROMPT.format(what=what, speech=speech, lang=LANG_NAME.get(lang, "简体中文"))
    parts = [image_part(d / k) for k in shot["keyframes"]] + [{"type": "text", "text": text}]
    return [{"role": "user", "content": parts}]


def fingerprint(shot: dict, d, cfg: dict, lang: str) -> str:
    h = hashlib.sha256()
    for part in (PROMPT_VERSION, cfg["model"], lang, shot.get("transcript") or ""):
        h.update(part.encode("utf-8") + b"\0")
    for k in shot["keyframes"]:
        h.update((d / k).read_bytes())
    return h.hexdigest()[:24]


def image_tokens(w: int, h: int) -> int:
    """Qwen3-VL: one token per 32x32 pixel block, plus 2 (per the Bailian vision docs)."""
    return round(w / 32) * round(h / 32) + 2


def targets(lib: dict, shot_ids: list[str] | None) -> list[dict]:
    """Shots to look at: the ones asked for, or else every kept shot that has no tags yet."""
    if shot_ids:
        return [s for s in lib["shots"] if s["id"] in shot_ids]
    return [s for s in lib["shots"] if s["status"] == "keep" and not s.get("tags")]


def estimate(lid: str, lang: str) -> dict:
    """What a run would cost, before starting it. Shots already in the cache cost nothing."""
    lib = L.load_library(lid)
    cfg = vision_config()
    d = L.ldir(lid)
    metas = {s["id"]: s["meta"] for s in lib["sources"]}
    todo = targets(lib, None)
    cached = prompt = 0
    for s in todo:
        if (CACHE / f"{fingerprint(s, d, cfg, lang)}.json").exists():
            cached += 1
            continue
        kw, kh = L.fit(metas[s["source"]]["w"], metas[s["source"]]["h"], L.KF_LONG)
        prompt += len(s["keyframes"]) * image_tokens(kw, kh) + EST_TEXT_TOKENS
    paid = len(todo) - cached
    completion = paid * EST_OUT_TOKENS
    u = Usage(cfg)
    u.prompt, u.completion = prompt, completion
    return {"shots": len(todo), "cached": cached, "prompt": prompt, "completion": completion,
            "cost": u.as_dict()["cost"], "model": cfg["model"], "provider": cfg["provider"]}


def task_understand(job: dict, lid: str, shot_ids: list[str] | None, cfg: dict) -> None:
    lang = job["lang"]
    d = L.ldir(lid)
    stop = STOPS.setdefault(job["id"], threading.Event())
    usage = Usage(cfg)
    job["usage"] = usage.as_dict()
    todo = targets(L.load_library(lid), shot_ids)
    force = bool(shot_ids)   # asked for by hand: ask the model again, even if cached or edited
    total = len(todo)
    done, failed, fatal = [0], [0], []
    cl = client(cfg)
    progress_lock = threading.Lock()

    def report():
        job["usage"] = usage.as_dict()
        job["progress"] = done[0] / max(total, 1)
        key = "und.progressCost" if job["usage"]["cost"] is not None else "und.progress"
        say(job, key, i=done[0], n=total, tokens=f"{usage.prompt + usage.completion:,}",
            cost=f"{job['usage']['cost'] or 0:.2f}")

    def one(shot: dict):
        if stop.is_set():
            return
        fp = fingerprint(shot, d, cfg, lang)
        cache = CACHE / f"{fp}.json"
        try:
            if cache.exists() and not force:
                tags = json.loads(cache.read_text(encoding="utf-8"))
            else:
                tags = chat_json(cfg, build_messages(shot, d, lang), ShotTags, usage, stop, cl).model_dump()
                cache.write_text(json.dumps(tags, ensure_ascii=False), encoding="utf-8")
            save_tags(lid, shot["id"], tags, by="model", fp=fp, model=cfg["model"], force=force)
        except LLMError as e:
            if e.key == "llm.stopped":
                return
            msg = e.text(lang)
            if e.fatal:
                fatal.append(e)
                stop.set()   # bad key, no connection...: every other request would fail the same way
            else:
                failed[0] += 1
                mark_error(lid, shot["id"], msg)
        with progress_lock:
            done[0] += 1
            report()

    report()
    try:
        with ThreadPoolExecutor(cfg["concurrency"]) as ex:
            list(ex.map(one, todo))
    finally:
        STOPS.pop(job["id"], None)
        add_usage(lid, usage)
        job["usage"] = usage.as_dict()
    if fatal:
        raise fatal[0]
    tokens = f"{usage.prompt + usage.completion:,}"
    if stop.is_set():
        say(job, "und.stopped", i=done[0], n=total, tokens=tokens)
    elif failed[0]:
        say(job, "und.doneFailed", n=done[0] - failed[0], failed=failed[0], tokens=tokens)
    else:
        say(job, "und.done", n=done[0], tokens=tokens)


def save_tags(lid: str, sid: str, tags: dict, by: str, fp: str | None = None, model: str | None = None,
              force: bool = False) -> None:
    def put(lib):
        shot = next((s for s in lib["shots"] if s["id"] == sid), None)
        if not shot:   # file removed meanwhile
            return
        if shot.get("tags_by") == "manual" and by == "model" and not force:
            return
        shot.update(tags=tags, tags_by=by, tags_fp=fp, tags_model=model, tags_error=None)
    L.update_library(lid, put)


def mark_error(lid: str, sid: str, msg: str) -> None:
    def put(lib):
        for s in lib["shots"]:
            if s["id"] == sid:
                s["tags_error"] = msg
    L.update_library(lid, put)


def add_usage(lid: str, usage: Usage) -> None:
    """Keep a running total per batch, so the page can show what this batch has cost so far."""
    def put(lib):
        u = lib.setdefault("usage", {"calls": 0, "prompt": 0, "completion": 0, "cost": None})
        u["calls"] += usage.calls
        u["prompt"] += usage.prompt
        u["completion"] += usage.completion
        c = usage.cost()
        if c is not None:
            u["cost"] = round((u["cost"] or 0) + c, 4)
    if usage.calls:
        L.update_library(lid, put)


def edit_tags(lid: str, sid: str, tags: dict) -> dict:
    """Tags edited by hand on the page. Checked against the same schema as the model's."""
    try:
        clean = ShotTags.model_validate(tags).model_dump()
    except Exception as e:  # noqa: BLE001
        raise AppError("und.badTags", detail=str(e)[:200]) from None
    save_tags(lid, sid, clean, by="manual")
    return clean


def stop_job(jid: str) -> None:
    if jid in STOPS:
        STOPS[jid].set()
