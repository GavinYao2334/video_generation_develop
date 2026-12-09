"""AI help with the subtitle text itself: proofreading (characters the recognizer got wrong, judged by context;
or mistakes in the English translation) and translating the subtitles into English. Both send numbered lines to
the text model and get line numbers back; times and text positions are looked up and checked here.

Proofreading suggestions: project["fixes"] = {lang, model, created, usage, items: [{id, lang, n, a, b, line, wrong,
right, reason}]}. a / b = the line's start and end (so a suggestion still finds its line after lines are moved);
`wrong` is checked to occur exactly once in that line, so the editor can tell whether a suggestion is pending (the
line still has `wrong`), done (it has `right` instead) or out of date (the line was edited). Ignored ones are in
edit.ignored (ids start with "f").

Translations go straight into the lines: en, and en_from = the Chinese it was translated from (the editor marks a
line whose Chinese changed afterwards, and "translate" does it again).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Literal

from pydantic import BaseModel

from . import review as RV
from .config import ROOT
from .i18n import AppError, t
from .jobs import JOBS, say
from .llm import Usage, chat_json, client
from .projects import load_project, pdir, save_project

import subtitle as core

KINDS = ("fix", "translate")
FIX_LANGS = ("zh", "en", "both")
BATCH = 60          # lines translated per request; longer videos go in several requests
CONTEXT = 8         # lines of context on each side of a batch
TERMS_MAX = 60
CJK = re.compile(r"[一-鿿]")

_LOCK = threading.Lock()


def lines_of(p: dict) -> list[dict]:
    """Lines with any text, in time order."""
    return [c for c in sorted(p.get("cues", []), key=lambda c: c["start"])
            if str(c["text"]).strip() or str(c.get("en") or "").strip()]


def fix_lines(p: dict) -> tuple[list[dict], list[int], int]:
    """Lines to proofread: only those left in the cut (cut lines never show, so checking them is wasted money).
    Returns the lines, their 1-based numbers among all lines, and how many cut lines were skipped."""
    lines = lines_of(p)
    if not lines:
        raise AppError("review.noLines")
    cut = RV.cut_lines(p, lines)
    keep = [k for k in range(len(lines)) if k not in cut]
    if not keep:
        raise AppError("fix.allCut")
    return [lines[k] for k in keep], [k + 1 for k in keep], len(cut)


def terms() -> str:
    """Proper nouns from the hotword list: the model may correct near-sounding words back to these."""
    words = core.load_hotwords(ROOT / "hotwords.txt").split()[:TERMS_MAX]
    return f"\n常出现的专有名词（这些写法是对的）：{'、'.join(words)}\n" if words else ""


def running_job(pid: str) -> dict | None:
    return next((j for j in JOBS.values()
                 if j["kind"] in KINDS and j["project"] == pid and j["status"] == "running"), None)


def get_fixes(pid: str) -> dict | None:
    pdir(pid)
    return load_project(pid).get("fixes")


def clear_fixes(pid: str) -> None:
    with _LOCK:
        p = load_project(pid)
        p.pop("fixes", None)
        save_project(p)


def stamp() -> str:
    """Three base-36 characters that differ between runs, so ids (and ignore flags) never carry over."""
    n, s = int(time.time()) % 46656, ""
    for _ in range(3):
        n, r = divmod(n, 36)
        s = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + s
    return s


# ---------------------------------------------------------------------------
# Proofreading
# ---------------------------------------------------------------------------
class Fix(BaseModel):
    n: int
    lang: Literal["zh", "en"] = "zh"
    wrong: str
    right: str
    reason: str = ""


class FixReply(BaseModel):
    fixes: list[Fix]


FIX_HEAD = "你是短视频字幕的校对。下面的中文字幕是语音识别出来的{en}，每行是：[行号] {fmt}。\n"
FIX_ZH = """
检查中文：
- 语音识别常把同音字、近音字认错（比如“洱海”认成“二海”，“在”和“再”混用），专有名词（地名、店名、人名、品牌）更容易错，偶尔有漏字、多字；
- 只改这类识别错误。不要改口语说法、语气词、方言用词，不要润色、不要改得更书面，不要改标点；
- 根据上下文判断，拿不准就不改。
"""
FIX_EN = """
检查英文（它是中文那一行的翻译）：
- 拼写、语法错误；和中文意思明显不符的地方（包括中文改正以后）；同一个名字前后译法不一致；
- 不要为了更地道、更好听就重写，不要改风格；拿不准就不改。
"""
FIX_TAIL = """{terms}
每处改动写：行号 n、语言 lang（"zh" 或 "en"）、这一行里错的那一段 wrong、改成的 right、一句话原因 reason。
wrong 必须从这一行原文里原样抄下来，带上前后一两个字，让它在这一行里只出现一次；right 是把 wrong 整段替换以后的样子。
只输出 JSON，不要别的文字：
{{"fixes": [{{"n": 行号, "lang": "zh", "wrong": "原文片段", "right": "改后片段", "reason": "一句话原因"}}]}}
没有要改的就输出 {{"fixes": []}}。{lang}

字幕：
{lines}"""
LANG_REASON = {"zh": "\nreason 用中文写。", "en": "\nWrite each reason in English."}


def fix_lang(body: dict, lines: list[dict]) -> str:
    lang = body.get("lang") or "zh"
    if lang not in FIX_LANGS:
        raise AppError("fix.badLang")
    if lang != "zh" and not any(str(c.get("en") or "").strip() for c in lines):
        raise AppError("fix.noEn")
    return lang


def fix_messages(lines: list[dict], lang: str, ui: str) -> list:
    with_en = lang != "zh"
    head = FIX_HEAD.format(en="，英文是翻译" if with_en else "", fmt="中文 ｜ 英文" if with_en else "文字")
    rules = (FIX_ZH if lang in ("zh", "both") else "") + (FIX_EN if with_en else "")
    if lang == "en":
        rules += "这次只检查英文，lang 都写 \"en\"。\n"
    rows = []
    for n, c in enumerate(lines, 1):
        row = f"[{n}] {str(c['text']).strip()}"
        if with_en:
            row += f" ｜ {str(c.get('en') or '').strip() or '（没有英文）'}"
        rows.append(row)
    body = FIX_TAIL.format(terms=terms(), lang=LANG_REASON[ui], lines="\n".join(rows))
    return [{"role": "user", "content": head + rules + body}]


def fix_problems(r: FixReply, lines: list[dict], lang: str) -> list[str]:
    """What is wrong with each suggested fix (empty = all fine). Also used to drop bad ones in the end."""
    n = len(lines)
    out = []
    for f in r.fixes:
        if not 1 <= f.n <= n:
            out.append(f"第 {f.n} 行不存在（只有第 1 到第 {n} 行）")
            continue
        if lang != "both" and f.lang != lang:
            out.append(f"这次只检查{'英文' if lang == 'en' else '中文'}，第 {f.n} 行那处的 lang 不对")
            continue
        text = str(lines[f.n - 1]["text"] if f.lang == "zh" else lines[f.n - 1].get("en") or "")
        side = "中文" if f.lang == "zh" else "英文"
        k = text.count(f.wrong) if f.wrong else 0
        if k != 1:
            out.append(f"第 {f.n} 行的{side}里{'找不到' if k == 0 else '不止一处'}“{f.wrong}”，wrong 要从原文原样抄，"
                       f"并带上前后的字让它只出现一次（这一行是：{text}）")
        elif f.wrong == f.right:
            out.append(f"第 {f.n} 行：wrong 和 right 一样，没有改动的就不要列出来")
        elif f.wrong in f.right:
            out.append(f"第 {f.n} 行：right（{f.right}）里包含了整个 wrong（{f.wrong}），请让 wrong 多带上后面的字")
    return out


def good_fixes(r: FixReply, lines: list[dict], lang: str) -> list[Fix]:
    return [f for f in r.fixes if not fix_problems(FixReply(fixes=[f]), lines, lang)]


def task_fix(job: dict, pid: str, lang: str, cfg: dict) -> None:
    """job["result"] = number of suggestions; they are saved in project["fixes"]."""
    ui = job["lang"]
    p = load_project(pid)
    lines, nums, _ = fix_lines(p)
    usage = Usage(cfg)
    say(job, "fix.asking", n=len(lines), model=cfg["model"])
    job["progress"] = 0.1
    reply = chat_json(cfg, fix_messages(lines, lang, ui), FixReply, usage, cl=client(cfg),
                      check=lambda r: "\n".join(fix_problems(r, lines, lang)) or None, lenient=True)
    tag, items, seen = stamp(), [], set()
    for f in good_fixes(reply, lines, lang):
        if (f.n, f.lang, f.wrong) in seen:
            continue
        seen.add((f.n, f.lang, f.wrong))
        c = lines[f.n - 1]
        items.append({"id": f"f{tag}{len(items)}", "lang": f.lang, "n": nums[f.n - 1], "a": c["start"], "b": c["end"],
                      "line": str(c["text"] if f.lang == "zh" else c.get("en") or ""),
                      "wrong": f.wrong, "right": f.right, "reason": f.reason.strip()})
    fx = {"lang": lang, "model": cfg["model"], "created": time.time(), "usage": usage.as_dict(), "items": items}
    with _LOCK:
        p = load_project(pid)
        p["fixes"] = fx
        save_project(p)
    job["result"] = len(items)
    done(job, "fix.done", usage, n=len(items))


def done(job: dict, key: str, usage: Usage, **kw) -> None:
    tokens = f"{usage.prompt + usage.completion:,}"
    cost = usage.as_dict()["cost"]
    if cost is None:
        say(job, key, tokens=tokens, **kw)
    else:
        say(job, key + "Cost", tokens=tokens, cost=f"{cost:.3f}", **kw)


# ---------------------------------------------------------------------------
# Translation
# ---------------------------------------------------------------------------
class Tr(BaseModel):
    n: int
    en: str


class TrReply(BaseModel):
    lines: list[Tr]


PROMPT_TRANSLATE = """你是短视频字幕翻译，把中文字幕翻成英文字幕，给不懂中文的观众看。每行是：[行号] 中文。
- 每行翻成一行英文，和中文一一对应；可以参考上下文、调整语序，但这一行的意思留在这一行；
- 口语、简洁、自然，像英语母语的博主在说话；不要逐字硬译，不要加解释；
- 句末不加句号，问号、感叹号保留；
- 人名、地名、店名用通用的英文名，没有的用拼音（比如 大理 → Dali，洱海 → Erhai Lake），同一个名字前后译法一致；
- 识别可能有错别字，按上下文理解意思来翻。
{terms}{todo}
只输出 JSON，不要别的文字：
{{"lines": [{{"n": 行号, "en": "英文"}}]}}

字幕：
{lines}"""


def to_translate(p: dict, mode: str) -> tuple[list[dict], list[int]]:
    """All lines with Chinese text, and the 0-based indices to translate: lines left in the cut (cut lines don't
    show), and in "missing" mode only those without English or whose Chinese changed since."""
    if mode not in ("missing", "all"):
        raise AppError("trans.badMode")
    lines = [c for c in sorted(p.get("cues", []), key=lambda c: c["start"]) if str(c["text"]).strip()]
    cut = RV.cut_lines(p, lines)
    todo = [k for k, c in enumerate(lines) if k not in cut and
            (mode == "all" or not str(c.get("en") or "").strip() or c.get("en_from") != c["text"])]
    return lines, todo


def ranges_text(idx: list[int]) -> str:
    return ", ".join(f"{a + 1}" if a == b else f"{a + 1}-{b + 1}" for a, b in RV.runs(idx))


def translate_messages(lines: list[dict], batch: list[int]) -> list:
    lo, hi = max(0, batch[0] - CONTEXT), min(len(lines), batch[-1] + CONTEXT + 1)
    every = lo == batch[0] and hi == batch[-1] + 1 and len(batch) == hi - lo
    todo = ("\n每一行都要翻。\n" if every else
            f"\n只翻这些行：{ranges_text(batch)}。其余的行只是上下文，不用翻。\n")
    rows = "\n".join(f"[{k + 1}] {str(lines[k]['text']).strip()}" for k in range(lo, hi))
    return [{"role": "user", "content": PROMPT_TRANSLATE.format(terms=terms(), todo=todo, lines=rows)}]


def translate_problems(r: TrReply, batch: list[int]) -> list[str]:
    want = {k + 1 for k in batch}
    got = {t.n for t in r.lines if t.n in want and t.en.strip()}
    out = []
    if want - got:
        out.append(f"这些行没有翻：{ranges_text(sorted(k - 1 for k in want - got))}")
    zh_left = [t.n for t in r.lines if t.n in want and CJK.search(t.en)]
    if zh_left:
        out.append(f"这些行的英文里还有中文字：{', '.join(map(str, zh_left))}（地名人名用英文名或拼音）")
    return out


def task_translate(job: dict, pid: str, mode: str, cfg: dict) -> None:
    """job["result"] = number of lines translated; written into the lines (en, en_from)."""
    p = load_project(pid)
    lines, todo = to_translate(p, mode)
    if not todo:
        raise AppError("trans.nothing")
    usage = Usage(cfg)
    cl = client(cfg)
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    result: dict[int, str] = {}
    for k, batch in enumerate(batches):
        say(job, "trans.asking", n=len(todo), model=cfg["model"], k=k + 1, total=len(batches))
        job["progress"] = 0.05 + 0.85 * k / len(batches)
        reply = chat_json(cfg, translate_messages(lines, batch), TrReply, usage, cl=cl,
                          check=lambda r, b=batch: "\n".join(translate_problems(r, b)) or None, lenient=True)
        want = {i + 1 for i in batch}
        for t in reply.lines:
            if t.n in want and t.en.strip() and not CJK.search(t.en):
                result[t.n - 1] = " ".join(t.en.split())[:500]
    # Write into the saved lines; a line edited in the meantime (different text) is left alone
    written = 0
    with _LOCK:
        p = load_project(pid)
        for k, en in result.items():
            src = lines[k]
            c = next((c for c in p["cues"] if abs(c["start"] - src["start"]) < 0.002 and c["text"] == src["text"]), None)
            if c is not None:
                c["en"], c["en_from"] = en, c["text"]
                written += 1
        save_project(p)
    job["result"] = written
    if written < len(todo):
        job["note"] = t("trans.missing", job["lang"], n=len(todo) - written)
    done(job, "trans.done", usage, n=written)


# ---------------------------------------------------------------------------
# Estimates (Qwen: about 0.75 tokens per Chinese character; an English word is about 1.3 tokens)
# ---------------------------------------------------------------------------
def estimate(pid: str, kind: str, body: dict, cfg: dict) -> dict:
    p = load_project(pid)
    u = Usage(cfg)
    skipped = 0
    if kind == "fix":
        lines, _, skipped = fix_lines(p)
        lang = fix_lang(body, lines)
        zh = sum(len(str(c["text"])) for c in lines)
        en = sum(len(str(c.get("en") or "")) for c in lines) if lang != "zh" else 0
        u.prompt = round(700 + 0.75 * zh + 0.3 * en + 8 * len(lines) + 2 * len(terms()))
        u.completion = round(30 + 45 * max(2, len(lines) * 0.1))
        n = len(lines)
    else:
        lines, todo = to_translate(p, body.get("mode") or "missing")
        if not todo:
            raise AppError("trans.nothing")
        n_batches = -(-len(todo) // BATCH)
        ctx = min(len(lines), len(todo) + 2 * CONTEXT * n_batches)
        avg = sum(len(str(c["text"])) for c in lines) / len(lines)
        u.prompt = round(n_batches * (450 + 2 * len(terms())) + ctx * (0.75 * avg + 8))
        u.completion = round(15 + len(todo) * (1.2 * avg + 10))
        n = len(todo)
    return {"lines": n, "skipped": skipped, "prompt": u.prompt, "completion": u.completion, "cost": u.as_dict()["cost"],
            "model": cfg["model"]}
