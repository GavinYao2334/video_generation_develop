"""Titles and descriptions for publishing a video, written by the text model from the subtitles left in the cut.
Two versions, each with its own candidates, choice, requests and description:
- bili (Bilibili): a Chinese title and description;
- yt (YouTube): each in Chinese and in English. The English is written for viewers who don't read Chinese (not a
  word-for-word translation); they can be copied apart or together ("中文 | English" for the title), and
  auto-publishing can later set the English as the video's English version.

Titles: a handful of candidates from different angles; the user picks one (or edits it). Asking again sends the
earlier candidates along so they aren't repeated, and adds the new ones on top. Description: the main content of the
video, in its order. Both take an optional request ("prompt") from the user that overrides the defaults below.

Kept in the project folder as publish.json (auto-publishing will read it):
{bili: {title, titles: [str], description, title_prompt, desc_prompt, usage},
 yt: {title_zh, title_en, titles: [{zh, en}], desc_zh, desc_en, title_prompt, desc_prompt, usage}}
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

PLATFORMS = ("bili", "yt")
N_TITLES = 5
TITLES_MAX = 20         # candidates kept
TITLE_MAX = 100         # characters (YouTube's limit for the whole title; Bilibili allows 80)
DESC_MAX = 5000         # characters (YouTube's limit; Bilibili allows 2000)
PROMPT_MAX = 500
TEXT_MAX = 12000        # characters of subtitles sent; longer videos send evenly spaced lines

EMPTY = {
    "bili": {"title": "", "titles": [], "description": "", "title_prompt": "", "desc_prompt": "", "usage": {}},
    "yt": {"title_zh": "", "title_en": "", "titles": [], "desc_zh": "", "desc_en": "", "title_prompt": "",
           "desc_prompt": "", "usage": {}},
}
TEXT_FIELDS = {
    "bili": {"title": TITLE_MAX, "description": DESC_MAX, "title_prompt": PROMPT_MAX, "desc_prompt": PROMPT_MAX},
    "yt": {"title_zh": TITLE_MAX, "title_en": TITLE_MAX, "desc_zh": DESC_MAX, "desc_en": DESC_MAX,
           "title_prompt": PROMPT_MAX, "desc_prompt": PROMPT_MAX},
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


def save_fields(pid: str, body: dict) -> dict:
    """What the page edits by hand, per platform ({bili: {...}, yt: {...}}): the chosen title(s), the description(s),
    the two requests, and the candidate list (to clear it)."""
    with _LOCK:
        d = load(pid)
        for p in PLATFORMS:
            b = body.get(p)
            if not isinstance(b, dict):
                continue
            d[p].update({k: str(b[k])[:n] for k, n in TEXT_FIELDS[p].items() if isinstance(b.get(k), str)})
            if isinstance(b.get("titles"), list):
                d[p]["titles"] = [t for t in (_cand(p, x) for x in b["titles"]) if t][:TITLES_MAX]
        _write(pid, d)
        return d


def _cand(platform: str, x):
    """One candidate as stored: a string (bili) or {zh, en} (yt); None when empty."""
    if platform == "bili":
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
    """A YouTube title with both languages, as it is copied and counted: "中文 | English"."""
    return " | ".join(x for x in (zh.strip(), en.strip()) if x)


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


class TitlesReply(BaseModel):
    titles: list[str]


class YtTitle(BaseModel):
    zh: str
    en: str


class YtTitlesReply(BaseModel):
    titles: list[YtTitle]


def titles_messages(platform: str, text: str, part: bool, prompt: str, avoid: list) -> list:
    if platform == "bili":
        lines = [f"- {a}" for a in avoid]
        tpl = PROMPT_TITLES_BILI
    else:
        lines = [f"- {joined_title(a.get('zh', ''), a.get('en', ''))}" for a in avoid]
        tpl = PROMPT_TITLES_YT
    av = ("\n\n下面这些标题已经给过了，换新的说法和角度，不要重复，也不要只改几个字：\n" + "\n".join(lines)) if lines else ""
    return [{"role": "user", "content": tpl.format(n=N_TITLES, part=_part(part), extra=_extra(prompt), avoid=av,
                                                    text=text)}]


def titles_problems(platform: str, r) -> str | None:
    got = [c for c in (_cand(platform, x if platform == "bili" else x.model_dump()) for x in r.titles) if c]
    if len(got) < N_TITLES - 1:
        return f"需要 {N_TITLES} 个标题，只给了 {len(got)} 个。"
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
    schema = TitlesReply if platform == "bili" else YtTitlesReply
    with _busy(pid, platform, "titles"):
        r = chat_json(cfg, titles_messages(platform, text, part, prompt, old[:TITLES_MAX]), schema, usage,
                      cl=client(cfg), check=lambda r: titles_problems(platform, r), lenient=True, temperature=0.9)
    new = []
    for c in (_cand(platform, x if platform == "bili" else x.model_dump()) for x in r.titles):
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

PROMPT_DESC_BILI = HEAD + """这条视频要投到 B 站（哔哩哔哩），请写简介。{title}

要求：
- 概括视频的主要内容，按视频里的先后顺序写，分 2～4 段，一共 100～300 字；
""" + DESC_RULES + """
- 字幕是什么语言，简介就用什么语言。{extra}

只输出 JSON：{{"description": "简介正文，分段处用换行"}}

字幕：
{text}"""

PROMPT_DESC_YT = HEAD + """这条视频要发到 YouTube，请写简介，中文、英文各一份。{title}

要求：
- 中文简介：概括视频的主要内容，按视频里的先后顺序写，分 2～4 段，一共 100～300 字；第一句就说清楚这条视频是什么（YouTube 只先显示开头一两行）；
- 英文简介：内容和中文简介一致，但要像英语母语的博主自己写的，写给不懂中文的观众看，不要逐字翻译；地名用拼音或通用的英文名，第一次出现时可以用几个词说明它是什么（比如 Xizhou, an old town near Dali），但不要加字幕里没有的经历和细节；
""" + DESC_RULES + """
- 英文简介也同样不写套话（比如 Don't forget to like and subscribe）。{extra}

只输出 JSON：{{"zh": "中文简介，分段处用换行", "en": "English description, paragraphs separated by line breaks"}}

字幕：
{text}"""


class DescReply(BaseModel):
    description: str


class YtDescReply(BaseModel):
    zh: str
    en: str


def desc_messages(platform: str, text: str, part: bool, prompt: str, title: str) -> list:
    title = " ".join(str(title or "").split())[:TITLE_MAX * 2]
    tpl = PROMPT_DESC_BILI if platform == "bili" else PROMPT_DESC_YT
    return [{"role": "user", "content": tpl.format(
        part=_part(part), title=f"\n\n视频标题：{title}" if title else "", extra=_extra(prompt), text=text)}]


def _tidy(s: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", str(s).strip())[:DESC_MAX]


def gen_description(pid: str, cfg: dict, platform: str, prompt: str, title: str) -> dict:
    platform = _platform(platform)
    text, part = subtitle_text(pid)
    usage = Usage(cfg)
    if platform == "bili":
        schema, check = DescReply, (lambda r: None if r.description.strip() else "简介是空的。")
    else:
        schema, check = YtDescReply, (lambda r: None if r.zh.strip() and r.en.strip() else "中文简介和英文简介都要写。")
    with _busy(pid, platform, "description"):
        r = chat_json(cfg, desc_messages(platform, text, part, prompt, title), schema, usage, cl=client(cfg),
                      check=check, temperature=0.6)
    out = {"description": _tidy(r.description)} if platform == "bili" else {"desc_zh": _tidy(r.zh), "desc_en": _tidy(r.en)}
    d = update(pid, platform, **out, desc_prompt=str(prompt or "")[:PROMPT_MAX],
               usage={**load(pid)[platform]["usage"], "description": usage.as_dict()})
    return {"publish": d, "usage": usage.as_dict(), "model": cfg["model"], "part": part}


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
OUT_TOKENS = {"bili": {"titles": 220, "description": 450}, "yt": {"titles": 480, "description": 1000}}


def estimate(pid: str, cfg: dict) -> dict:
    text, part = subtitle_text(pid)
    base = round(0.8 * len(text)) + 60
    out = {}
    for p in PLATFORMS:
        out[p] = {}
        for kind, completion in OUT_TOKENS[p].items():
            u = Usage(cfg)
            u.prompt, u.completion = base + (380 if p == "bili" else 520), completion
            out[p][kind] = {"tokens": u.prompt + u.completion, "cost": u.as_dict()["cost"]}
    return {**out, "model": cfg["model"], "chars": len(text), "part": part}
