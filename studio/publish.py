"""Titles, descriptions and tags for publishing a video, written by the text model from the subtitles left in the cut.
Three versions, each with its own candidates, choice, requests, description and tags:
- bili (Bilibili): a Chinese title and description;
- yt (YouTube): each in Chinese and in English. The English is written for viewers who don't read Chinese (not a
  word-for-word translation); they can be copied apart or together ("中文 | English" for the title), and
  publishing sets the English as the video's English version (autopub.py);
- xhs (Xiaohongshu / RED): a short title (20 characters at most) and a post body, with topics (#话题) as its tags.
Tags are written together with the description (one ask), and can be edited by hand.

Titles: a handful of candidates from different angles; the user picks one (or edits it). Asking again sends the
earlier candidates along so they aren't repeated, and adds the new ones on top. Description: the main content of the
video, in its order. Both take an optional request ("prompt") from the user that overrides the defaults below.

Kept in the project folder as publish.json (publishing reads it):
{bili: {title, titles: [str], description, tags: [str], title_prompt, desc_prompt, usage},
 yt: {title_zh, title_en, titles: [{zh, en}], desc_zh, desc_en, tags, title_prompt, desc_prompt, usage},
 xhs: {title, titles: [str], description, tags, title_prompt, desc_prompt, usage}}
"""
from __future__ import annotations

import copy
import json
import re
import threading
from pathlib import Path

from pydantic import BaseModel

from .i18n import AppError
from .llm import Usage, chat_json, client
from .projects import load_project, pdir
from .proofread import fix_lines

PLATFORMS = ("bili", "yt", "xhs")
N_TITLES = 5
TITLES_MAX = 20         # candidates kept
TITLE_MAX = 100         # characters (YouTube's limit for the whole title; Bilibili allows 80)
DESC_MAX = 5000         # characters (YouTube's limit; Bilibili allows 2000)
PROMPT_MAX = 500
TEXT_MAX = 12000        # characters of subtitles sent; longer videos send evenly spaced lines
TAGS_MAX = 20           # tags kept per platform (each platform's own limit is applied when publishing)
TAG_MAX = 40            # characters per tag

EMPTY = {
    "bili": {"title": "", "titles": [], "description": "", "tags": [], "title_prompt": "", "desc_prompt": "",
             "usage": {}},
    "yt": {"title_zh": "", "title_en": "", "titles": [], "desc_zh": "", "desc_en": "", "tags": [], "title_prompt": "",
           "desc_prompt": "", "usage": {}},
    "xhs": {"title": "", "titles": [], "description": "", "tags": [], "title_prompt": "", "desc_prompt": "",
            "usage": {}},
}
TEXT_FIELDS = {
    "bili": {"title": TITLE_MAX, "description": DESC_MAX, "title_prompt": PROMPT_MAX, "desc_prompt": PROMPT_MAX},
    "yt": {"title_zh": TITLE_MAX, "title_en": TITLE_MAX, "desc_zh": DESC_MAX, "desc_en": DESC_MAX,
           "title_prompt": PROMPT_MAX, "desc_prompt": PROMPT_MAX},
    "xhs": {"title": TITLE_MAX, "description": DESC_MAX, "title_prompt": PROMPT_MAX, "desc_prompt": PROMPT_MAX},
}

_LOCK = threading.Lock()
_BUSY: set[tuple[str, str, str]] = set()


def _platform(p: str) -> str:
    if p not in PLATFORMS:
        raise AppError("publish.badPlatform")
    return p


# ---------------------------------------------------------------------------
# publish.json
# ---------------------------------------------------------------------------
def _file(pid: str) -> Path:
    return pdir(pid) / "publish.json"


def load(pid: str) -> dict:
    f = _file(pid)
    d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if "bili" not in d and "yt" not in d and d:   # the first version kept one (Bilibili-style) set at the top level
        d = {"bili": d}
    return {p: {**copy.deepcopy(EMPTY[p]), **(d.get(p) or {})} for p in PLATFORMS}


def _write(pid: str, d: dict) -> None:
    f = _file(pid)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def update(pid: str, platform: str, **kw) -> dict:
    with _LOCK:
        d = load(pid)
        d[platform].update(kw)
        _write(pid, d)
        return d


def _clean_title(s: str) -> str:
    s = re.sub(r"^\s*(?:\d+[.、)）]|[-•*])\s*", "", str(s)).strip()
    return s.strip("\"'“”‘’「」『』《》").strip()[:TITLE_MAX]


def clean_tags(xs) -> list[str]:
    """Tags as kept: no "#", no commas (Bilibili splits on them), single spaces, no repeats."""
    out = []
    for x in xs if isinstance(xs, list) else []:
        t = re.sub(r"[#＃,，、;；]", " ", str(x))
        t = " ".join(t.split())[:TAG_MAX]
        if t and t.lower() not in (o.lower() for o in out):
            out.append(t)
    return out[:TAGS_MAX]


def save_fields(pid: str, body: dict) -> dict:
    """What the page edits by hand, per platform ({bili: {...}, yt: {...}, xhs: {...}}): the chosen title(s), the
    description(s), the tags, the two requests, and the candidate list (to clear it)."""
    with _LOCK:
        d = load(pid)
        for p in PLATFORMS:
            b = body.get(p)
            if not isinstance(b, dict):
                continue
            d[p].update({k: str(b[k])[:n] for k, n in TEXT_FIELDS[p].items() if isinstance(b.get(k), str)})
            if isinstance(b.get("titles"), list):
                d[p]["titles"] = [t for t in (_cand(p, x) for x in b["titles"]) if t][:TITLES_MAX]
            if isinstance(b.get("tags"), list):
                d[p]["tags"] = clean_tags(b["tags"])
        _write(pid, d)
        return d


def _cand(platform: str, x):
    """One candidate as stored: a string (bili, xhs) or {zh, en} (yt); None when empty."""
    if platform != "yt":
        return _clean_title(x) or None
    if isinstance(x, dict):
        zh, en = _clean_title(x.get("zh") or ""), _clean_title(x.get("en") or "")
        return {"zh": zh, "en": en} if zh or en else None
    return None


# ---------------------------------------------------------------------------
# Subtitles sent to the model
# ---------------------------------------------------------------------------
def subtitle_text(pid: str) -> tuple[str, bool]:
    """The lines left in the cut, one per line (the Chinese, or the English where a line has only that).
    Very long videos: evenly spaced lines up to TEXT_MAX characters. Returns the text and whether it was shortened."""
    lines, _, _ = fix_lines(load_project(pid))
    rows = [(str(c["text"]).strip() or str(c.get("en") or "").strip()) for c in lines]
    rows = [r for r in rows if r]
    if not rows:
        raise AppError("review.noLines")
    total = sum(len(r) + 1 for r in rows)
    if total <= TEXT_MAX:
        return "\n".join(rows), False
    keep = max(1, int(len(rows) * TEXT_MAX / total))
    step = len(rows) / keep
    return "\n".join(rows[int(i * step)] for i in range(keep)), True


def _extra(prompt: str) -> str:
    prompt = " ".join(str(prompt or "").split())[:PROMPT_MAX]
    return f"\n\n作者的额外要求（和上面冲突时，以这里为准）：\n{prompt}" if prompt else ""


def _part(part: bool) -> str:
    return "，较长，只取了其中一部分" if part else ""


def joined_title(zh: str, en: str) -> str:
    """A YouTube title with both languages, English first: "English | 中文"."""
    return " | ".join(x for x in (en.strip(), zh.strip()) if x)


# ---------------------------------------------------------------------------
# Titles
# ---------------------------------------------------------------------------
HEAD = "你是视频博主的运营助手。下面是一条视频的字幕（只有剪辑后保留的部分{part}），按时间顺序，一行一句。\n"
RULES = """- 只用字幕里真实出现的内容，不编造地名、数字、人物和经历；
- 不用“震惊”“必看”“绝了”这类夸张的词，不加话题标签（#），不加引号和序号；"""

PROMPT_TITLES_BILI = HEAD + """这条视频要投到 B 站（哔哩哔哩），请起标题。

要求：
- 给出 {n} 个标题，角度各不相同：比如直接说清楚内容的、引起好奇的、突出最打动人的细节或情绪的、带上地名或事物名方便搜索的；
- 每个标题不超过 30 个字，口语、自然，像真人 UP 主自己起的；
""" + RULES + """
- 字幕是什么语言，标题就用什么语言。{extra}{avoid}

只输出 JSON：{{"titles": ["标题1", "标题2"]}}

字幕：
{text}"""

PROMPT_TITLES_YT = HEAD + """这条视频要发到 YouTube，请起标题，每个标题都要中文、英文各一个。

要求：
- 给出 {n} 组标题，角度各不相同：比如直接说清楚内容的、引起好奇的、突出最打动人的细节或情绪的、带上地名或事物名方便搜索的；
- 每组的中文标题不超过 30 个字；英文标题不超过 60 个字符，和中文说的是同一件事，但要像英语母语的博主自己起的，写给不懂中文的观众看，不要逐字翻译；
- 中文、英文合在一起（中间是“ | ”）不能超过 100 个字符；
- 最容易被搜到的词（地名、事物名）尽量放在前面；地名用拼音或通用的英文名（比如 Dali、Cangshan Mountains）；
""" + RULES + """
- 英文标题也不用 SHOCKING、MUST WATCH 这类夸张说法，也不要全大写。{extra}{avoid}

只输出 JSON：{{"titles": [{{"zh": "中文标题", "en": "English title"}}]}}

字幕：
{text}"""

XHS_TITLE_MAX = 20
PROMPT_TITLES_XHS = HEAD + """这条视频要发到小红书，请起标题。

要求：
- 给出 {n} 个标题，角度各不相同：比如真实分享的、实用干货的、引起好奇的、突出最打动人的细节或情绪的、带上地名或事物名方便搜索的；
- 每个标题不超过 20 个字（小红书的上限，表情符号和标点也算）；
- 像真人博主自己写的：口语、有画面感；可以在合适的地方用 1 个表情符号，不要每个都用；
""" + RULES + """
- 字幕是什么语言，标题就用什么语言。{extra}{avoid}

只输出 JSON：{{"titles": ["标题1", "标题2"]}}

字幕：
{text}"""


class TitlesReply(BaseModel):
    titles: list[str]


class YtTitle(BaseModel):
    zh: str
    en: str


class YtTitlesReply(BaseModel):
    titles: list[YtTitle]


def titles_messages(platform: str, text: str, part: bool, prompt: str, avoid: list) -> list:
    if platform != "yt":
        lines = [f"- {a}" for a in avoid]
        tpl = PROMPT_TITLES_BILI if platform == "bili" else PROMPT_TITLES_XHS
    else:
        lines = [f"- {joined_title(a.get('zh', ''), a.get('en', ''))}" for a in avoid]
        tpl = PROMPT_TITLES_YT
    av = ("\n\n下面这些标题已经给过了，换新的说法和角度，不要重复，也不要只改几个字：\n" + "\n".join(lines)) if lines else ""
    return [{"role": "user", "content": tpl.format(n=N_TITLES, part=_part(part), extra=_extra(prompt), avoid=av,
                                                    text=text)}]


def titles_problems(platform: str, r) -> str | None:
    got = [c for c in (_cand(platform, x if platform != "yt" else x.model_dump()) for x in r.titles) if c]
    if len(got) < N_TITLES - 1:
        return f"需要 {N_TITLES} 个标题，只给了 {len(got)} 个。"
    if platform == "xhs":
        long = [c for c in got if len(c) > XHS_TITLE_MAX]
        if long:
            return f"这些标题超过了 {XHS_TITLE_MAX} 个字，请缩短：\n" + "\n".join(long)
    if platform == "yt":
        if any(not c["zh"] or not c["en"] for c in got):
            return "每组都要有中文标题和英文标题。"
        long = [joined_title(c["zh"], c["en"]) for c in got if len(joined_title(c["zh"], c["en"])) > TITLE_MAX]
        if long:
            return "这些标题中英文合起来超过了 100 个字符，请缩短：\n" + "\n".join(long)
    keys = [json.dumps(c, ensure_ascii=False) for c in got]
    if len(set(keys)) < len(keys):
        return "有重复的标题。"
    return None


def gen_titles(pid: str, cfg: dict, platform: str, prompt: str, more: bool) -> dict:
    """New candidates on top of the list (more=False starts the list over). Saves the request with them."""
    platform = _platform(platform)
    text, part = subtitle_text(pid)
    old = load(pid)[platform]["titles"] if more else []
    usage = Usage(cfg)
    schema = TitlesReply if platform != "yt" else YtTitlesReply
    with _busy(pid, platform, "titles"):
        r = chat_json(cfg, titles_messages(platform, text, part, prompt, old[:TITLES_MAX]), schema, usage,
                      cl=client(cfg), check=lambda r: titles_problems(platform, r), lenient=True, temperature=0.9)
    new = []
    for c in (_cand(platform, x if platform != "yt" else x.model_dump()) for x in r.titles):
        if c and c not in new and c not in old:
            new.append(c)
    d = update(pid, platform, titles=(new + old)[:TITLES_MAX], title_prompt=str(prompt or "")[:PROMPT_MAX],
               usage={**load(pid)[platform]["usage"], "titles": usage.as_dict()})
    return {"new": new, "publish": d, "usage": usage.as_dict(), "model": cfg["model"], "part": part}


# ---------------------------------------------------------------------------
# Description
# ---------------------------------------------------------------------------
DESC_RULES = """- 用博主自己的口吻（第一人称），自然、具体，写出字幕里提到的地点、事物和感受；
- 只写字幕里真实出现的内容，不编造；
- 不写“大家好”“欢迎收看”“记得点赞关注”这类套话，不加话题标签（#）；"""

PROMPT_DESC_BILI = HEAD + """这条视频要投到 B 站（哔哩哔哩），请写简介和标签。{title}

要求：
- 简介：概括视频的主要内容，按视频里的先后顺序写，分 2～4 段，一共 100～300 字；
""" + DESC_RULES + """
- 标签：6～10 个，是别人在 B 站会搜的词（地名、事物、活动、视频类型），每个不超过 10 个字，不带 # 号，不编造视频里没有的内容；
- 字幕是什么语言，简介和标签就用什么语言。{extra}

只输出 JSON：{{"description": "简介正文，分段处用换行", "tags": ["标签1", "标签2"]}}

字幕：
{text}"""

PROMPT_DESC_XHS = HEAD + """这条视频要发到小红书，请写正文和话题。{title}

要求：
- 正文：用博主自己的口吻分享视频里的内容和感受，按视频里的先后顺序写，分几小段，一共 150～500 字；可以用少量表情符号点缀或分段，不要堆砌；
""" + DESC_RULES + """
- 话题：5～8 个，是大家在小红书上会搜、会用的说法（地名、事物、玩法、感受），每个不超过 15 个字，不带 # 号，不编造视频里没有的内容；
- 字幕是什么语言，正文和话题就用什么语言。{extra}

只输出 JSON：{{"description": "正文，分段处用换行", "tags": ["话题1", "话题2"]}}

字幕：
{text}"""


class DescReply(BaseModel):
    description: str
    tags: list[str] = []


PROMPT_TRANSLATE_YT = """把下面这段视频简介翻译成英文，发在 YouTube 上，给不懂中文的观众看。

要求：
- 忠实原文：意思不增不减，不加原文没有的经历、细节和评价，也不删内容；
- 读起来像英语母语的人写的，不要生硬的逐字翻译；
- 保留原文的分段和换行；表情符号、链接、账号名、数字照原样保留；
- 地名用拼音或通用的英文名（比如 Dali、Cangshan Mountains、Erhai Lake）；
- 标签：把下面每个标签换成英文里大家在 YouTube 上会搜的说法，每个不超过 30 个字符，不带 # 号；本来就是英文的照原样；没有标签就给空列表。

只输出 JSON：{{"en": "English description, paragraphs separated by line breaks", "tags": ["tag 1", "tag 2"]}}

简介：
{zh}

标签：
{tags}"""


class TranslateReply(BaseModel):
    en: str
    tags: list[str] = []


def desc_messages(platform: str, text: str, part: bool, prompt: str, title: str) -> list:
    title = " ".join(str(title or "").split())[:TITLE_MAX * 2]
    tpl = {"bili": PROMPT_DESC_BILI, "xhs": PROMPT_DESC_XHS}[platform]
    return [{"role": "user", "content": tpl.format(
        part=_part(part), title=f"\n\n视频标题：{title}" if title else "", extra=_extra(prompt), text=text)}]


def _tidy(s: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", str(s).strip())[:DESC_MAX]


def gen_description(pid: str, cfg: dict, platform: str, prompt: str, title: str) -> dict:
    """Bilibili and Xiaohongshu (YouTube's is the Bilibili one translated: translate_yt)."""
    platform = _platform(platform)
    if platform == "yt":
        raise AppError("publish.badPlatform")
    text, part = subtitle_text(pid)
    usage = Usage(cfg)
    with _busy(pid, platform, "description"):
        r = chat_json(cfg, desc_messages(platform, text, part, prompt, title), DescReply, usage, cl=client(cfg),
                      check=lambda r: None if r.description.strip() else "简介是空的。", temperature=0.6)
    out = {"description": _tidy(r.description)}
    if clean_tags(r.tags):
        out["tags"] = clean_tags(r.tags)
    d = update(pid, platform, **out, desc_prompt=str(prompt or "")[:PROMPT_MAX],
               usage={**load(pid)[platform]["usage"], "description": usage.as_dict()})
    return {"publish": d, "usage": usage.as_dict(), "model": cfg["model"], "part": part}


def translate_yt(pid: str, cfg: dict, zh: str, tags) -> dict:
    """YouTube's description: the Chinese one (usually the Bilibili one) translated into English, and the tags with
    English ones added in front (the Chinese ones are kept after them)."""
    zh, tags = _tidy(zh), clean_tags(tags)
    if not zh:
        raise AppError("publish.noZh")
    usage = Usage(cfg)
    msgs = [{"role": "user", "content": PROMPT_TRANSLATE_YT.format(zh=zh, tags="\n".join(tags) or "（没有）")}]
    with _busy(pid, "yt", "description"):
        r = chat_json(cfg, msgs, TranslateReply, usage, cl=client(cfg),
                      check=lambda r: None if r.en.strip() else "英文简介是空的。", temperature=0.3)
    d = update(pid, "yt", desc_zh=zh, desc_en=_tidy(r.en), tags=clean_tags([*clean_tags(r.tags), *tags]),
               usage={**load(pid)["yt"]["usage"], "description": usage.as_dict()})
    return {"publish": d, "usage": usage.as_dict(), "model": cfg["model"]}


class _busy:
    """One request of a kind per project and platform at a time (a second click while the first is out is refused)."""

    def __init__(self, *key: str):
        self.k = key

    def __enter__(self):
        with _LOCK:
            if self.k in _BUSY:
                raise AppError("publish.busy", status=409)
            _BUSY.add(self.k)

    def __exit__(self, *exc):
        with _LOCK:
            _BUSY.discard(self.k)


# ---------------------------------------------------------------------------
# Estimate (Qwen: about 0.75 tokens per Chinese character; YouTube writes two languages, so more comes back)
# ---------------------------------------------------------------------------
OUT_TOKENS = {"bili": {"titles": 220, "description": 520}, "yt": {"titles": 480},
              "xhs": {"titles": 200, "description": 640}}
PROMPT_TOKENS = {"bili": 420, "yt": 600, "xhs": 460}   # the request's own text


def estimate(pid: str, cfg: dict) -> dict:
    text, part = subtitle_text(pid)
    base = round(0.8 * len(text)) + 60
    out = {}
    for p in PLATFORMS:
        out[p] = {}
        for kind, completion in OUT_TOKENS[p].items():
            u = Usage(cfg)
            u.prompt, u.completion = base + PROMPT_TOKENS[p], completion
            out[p][kind] = {"tokens": u.prompt + u.completion, "cost": u.as_dict()["cost"]}
    # YouTube's description is a translation: of its Chinese one, or of the Bilibili one (about 300 characters if none)
    saved = load(pid)
    n = len(saved["yt"]["desc_zh"].strip() or saved["bili"]["description"].strip()) or 300
    u = Usage(cfg)
    u.prompt, u.completion = round(0.8 * n) + 330, round(1.1 * n) + 120
    out["yt"]["description"] = {"tokens": u.prompt + u.completion, "cost": u.as_dict()["cost"]}
    return {**out, "model": cfg["model"], "chars": len(text), "part": part}
