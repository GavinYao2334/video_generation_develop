"""Edit suggestions for a subtitle project: what could be cut, for the person to accept or ignore one by one.

Two sources:
  - local rules (free, instant), from the per-character timestamps in words.json:
      filler   a filler sound on its own (呃, 嗯 ...), with a pause or punctuation on at least one side
      stutter  the same word said twice or more in a row (我我我, 就是就是, 我觉得我觉得); the last one stays
      retake   the same phrase of 5-8 characters said again right away (今天我们去今天我们去)
  - the text model (paid), from the numbered subtitle lines. It only answers with line numbers, a kind and a
    reason; the times are looked up here (so a made-up time can't cut the wrong place). Two modes:
      trim  cut retakes (keep the last take), lines broken off halfway, lines that are only filler, off-topic parts
      best  keep only the best few runs of lines, about `target` seconds in all; the rest become suggestions

Suggestions are stored by time in project["review"], not by line number, so they still fit after the lines are
re-broken. Accepting one is an ordinary text cut in the editor; whether it is cut is worked out from the cut
ranges, and the editor only remembers which ones were ignored (edit.ignored).

project["review"] = {mode, note, target, model, created, usage, highlights: [{a, b, text, reason}],
                     items: [{id, source: rule|ai, kind, level: word|line, a, b, text, reason, fix?}]}
"""
from __future__ import annotations

import json
import threading
import time
from typing import Literal

from pydantic import BaseModel, ValidationError

from .i18n import AppError
from .jobs import JOBS, say
from .llm import Usage, chat_json, client
from .projects import WORK, load_project, pdir, save_project

PROMPT_VERSION = "review-v1"
MODES = ("trim", "best")
GAP = 0.2                 # seconds of silence that count as a boundary around a filler
FILLERS = set("呃嗯唔呣")
FILLER_STRICT = set("额")  # also a real character (金额, 额外): only when both sides are boundaries
# Single characters that are never doubled on purpose (unlike 看看, 慢慢, 妈妈): 我我 is a stutter
REPEAT_ONE = set("我你他她它这那就在的把被也都还")
# Two-character words often stuttered; other doubled words (研究研究, 休息休息) are left alone
REPEAT_TWO = {"就是", "然后", "这个", "那个", "我们", "你们", "他们", "其实", "因为", "所以", "但是", "可是",
              "还是", "这样", "那样", "这里", "那里", "现在", "今天", "我觉", "觉得", "一个", "什么", "怎么"}
MAX_REPEAT = 8            # longest repeated phrase the rules look for, in characters
MAX_KEEP = 10             # most runs the model may keep in "best" mode
NOTE_MAX = 200

_LOCK = threading.Lock()  # one review write at a time (the job and the "local check" button)


# ---------------------------------------------------------------------------
# Lines and words
# ---------------------------------------------------------------------------
def lines_of(p: dict) -> list[dict]:
    return [c for c in sorted(p.get("cues", []), key=lambda c: c["start"]) if str(c["text"]).strip()]


def load_words(pid: str) -> list[list[dict]]:
    f = WORK / pid / "words.json"
    if not f.exists():
        raise AppError("review.noWords")
    return json.loads(f.read_text(encoding="utf-8"))["sentences"]


def cue_at(lines: list[dict], x: float) -> dict | None:
    return next((c for c in lines if c["start"] <= x < c["end"]), None)


def snippet(units: list[dict], i: int, j: int, around: int = 5) -> str:
    """Text of units i..j-1 in 【】 with a few units of context on each side."""
    def txt(us):
        return "".join(u["text"] + (" " if u["text"].isascii() else "") for u in us).strip()
    lo = max(0, i - around)
    hi = min(len(units), j + around)
    return ("…" if lo else "") + txt(units[lo:i]) + "【" + txt(units[i:j]) + "】" + txt(units[j:hi]) + ("…" if hi < len(units) else "")


# ---------------------------------------------------------------------------
# Local rules
# ---------------------------------------------------------------------------
def rule_items(p: dict, sentences: list[list[dict]]) -> list[dict]:
    lines = lines_of(p)
    out = []
    for us in sentences:
        out += fillers(us, lines) + stutters(us, lines)
    return sorted(out, key=lambda x: x["a"])


def _edge_before(us: list[dict], i: int) -> bool:
    return i == 0 or bool(us[i - 1].get("punct_after")) or us[i]["start"] - us[i - 1]["end"] >= GAP


def _edge_after(us: list[dict], j: int) -> bool:
    """Boundary after unit j-1."""
    return j >= len(us) or bool(us[j - 1].get("punct_after")) or us[j]["start"] - us[j - 1]["end"] >= GAP


def fillers(us: list[dict], lines: list[dict]) -> list[dict]:
    out = []
    i = 0
    while i < len(us):
        ch = us[i]["text"]
        if ch not in FILLERS and ch not in FILLER_STRICT:
            i += 1
            continue
        j = i
        while j < len(us) and us[j]["text"] in FILLERS | FILLER_STRICT:
            j += 1
        before, after = _edge_before(us, i), _edge_after(us, j)
        strict = all(u["text"] in FILLER_STRICT for u in us[i:j])
        if (before and after) if strict else (before or after):
            out.append(_word_item(us, i, j, "filler", "".join(u["text"] for u in us[i:j]), "", lines))
        i = j
    return out


def stutters(us: list[dict], lines: list[dict]) -> list[dict]:
    out = []
    texts = [u["text"] for u in us]
    i = 0
    while i < len(us):
        hit = None
        for size in range(MAX_REPEAT, 0, -1):
            seq = texts[i:i + size]
            if len(seq) < size:
                continue
            k = 1
            while texts[i + k * size:i + (k + 1) * size] == seq:
                k += 1
            if k >= 2 and _stutter(seq):
                hit = (size, k)
                break
        if not hit:
            i += 1
            continue
        size, k = hit
        word = "".join(texts[i:i + size])
        # Cut the earlier copies: from the first copy's start to the last copy's start.
        # A repeated phrase (今天我们去今天我们去) is a restart rather than a stutter.
        kind = "retake" if size >= 5 else "stutter"
        out.append(_word_item(us, i, i + (k - 1) * size, kind, word * k, word, lines,
                              b=us[i + (k - 1) * size]["start"]))
        i += k * size
    return out


def _stutter(seq: list[str]) -> bool:
    if not all(len(x) == 1 and "一" <= x <= "鿿" for x in seq):
        return False                       # Chinese characters only (English words, numbers: leave alone)
    if len(seq) == 1:
        return seq[0] in REPEAT_ONE
    if len(set(seq)) == 1:
        return False                       # 哈哈哈哈 is laughing, not a stutter
    if len(seq) == 2:
        return "".join(seq) in REPEAT_TWO
    return True                            # 我觉得我觉得


def _word_item(us, i, j, kind, frm, to, lines, b=None) -> dict:
    a = us[i]["start"]
    b = us[j - 1]["end"] if b is None else b
    cue = cue_at(lines, (a + b) / 2)
    # A line that is nothing but this filler: cut the whole line
    level = "line" if cue and kind == "filler" and not str(cue["text"]).replace(frm, "").strip() else "word"
    return {"id": f"r{a:.2f}", "source": "rule", "kind": kind, "level": level, "a": round(a, 3), "b": round(b, 3),
            "text": snippet(us, i, j), "reason": "", "fix": {"from": frm, "to": to}}


def local_check(pid: str) -> tuple[dict, int]:
    """Run the local rules now; replaces earlier rule suggestions, keeps the model's.
    Returns the review and how many the rules found (some may be inside a line the model already suggests cutting)."""
    p = load_project(pid)
    items = rule_items(p, load_words(pid))
    with _LOCK:
        p = load_project(pid)
        rv = p.get("review") or {"mode": None, "items": [], "highlights": []}
        ai = [x for x in rv["items"] if x["source"] == "ai"]
        rv["items"] = sorted(ai + not_covered(items, ai), key=lambda x: x["a"])
        rv["checked"] = time.time()
        p["review"] = rv
        save_project(p)
    return rv, len(items)


def not_covered(rules: list[dict], ai: list[dict]) -> list[dict]:
    """Rule suggestions that don't fall inside a line the model already suggests cutting."""
    def inside(r):
        return any(x["a"] - 0.01 <= (r["a"] + r["b"]) / 2 <= x["b"] + 0.01 for x in ai)
    return [r for r in rules if not inside(r)]


def clear(pid: str) -> None:
    with _LOCK:
        p = load_project(pid)
        p.pop("review", None)
        save_project(p)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------
class Cut(BaseModel):
    first: int
    last: int
    kind: Literal["retake", "incomplete", "filler", "offtopic"]
    reason: str = ""


class TrimReply(BaseModel):
    cuts: list[Cut]


class Keep(BaseModel):
    first: int
    last: int
    reason: str = ""


class BestReply(BaseModel):
    keep: list[Keep]


class Options(BaseModel):
    mode: Literal["trim", "best"] = "trim"
    note: str = ""
    target: float | None = None


def parse_options(body: dict, p: dict) -> dict:
    try:
        o = Options.model_validate(body).model_dump()
    except ValidationError as e:
        raise AppError("review.badOptions", detail=str(e)[:300]) from None
    o["note"] = " ".join(o["note"].split())[:NOTE_MAX]
    if o["mode"] == "best":
        dur = sum(c["end"] - c["start"] for c in lines_of(p))
        o["target"] = round(max(5.0, min(o["target"] or min(60.0, dur * 0.4), dur)), 1)
    else:
        o["target"] = None
    return o


PROMPT_HEAD = """你是短视频剪辑师，正在精剪一条口播视频（vlog）。下面是语音识别出的字幕，每行是：[行号] 开始时间 时长 文字。{clips}"""

PROMPT_TRIM = """
请找出应该删掉的行：
- retake 重录：同一个意思说了好几遍，只留最后一遍完整、通顺的，删掉前面的几遍；
- incomplete 说一半：话说到一半断掉、后面也没有接上的；
- filler 口头禅：整行只是“呃”“那个”“就是”“然后”这类没有内容的话；
- offtopic 跑题：{offtopic}

原则：
- 宁可少删，不要误删。有信息量的话一律保留，不要因为口语化、不够精彩就删；
- 连续几行属于同一处问题，合成一条（first 到 last）；
- 识别可能有错别字，按意思判断，不要因为错别字删。
{note}
只输出 JSON，不要别的文字：
{{"cuts": [{{"first": 行号, "last": 行号, "kind": "retake 或 incomplete 或 filler 或 offtopic", "reason": "一句话原因"}}]}}
没有要删的就输出 {{"cuts": []}}。{lang}

字幕：
{lines}"""

PROMPT_BEST = """
请挑出最精彩的几段留下，其余的都剪掉：
- 留下的内容合起来大约 {target} 秒（每行的时长写在行首），最多 {max_keep} 段；
- 每段由连续的行组成，要能独立看懂，不要从半句话开始或结束；
- 挑有信息量、有情绪、有画面感的内容；第一段最好能一下子抓住人；
- 同一个意思说了几遍的，只挑说得最好的那遍。
{note}
只输出 JSON，不要别的文字，段落按时间顺序：
{{"keep": [{{"first": 行号, "last": 行号, "reason": "一句话说明为什么留"}}]}}{lang}

字幕：
{lines}"""

LANG_LINE = {"zh": "\nreason 用中文写。", "en": "\nWrite each reason in English."}


def mmss(x: float) -> str:
    return f"{int(x // 60)}:{x % 60:04.1f}"


def line_rows(p: dict, lines: list[dict], cut: set[int] | None = None) -> str:
    """Numbered lines; in a vlog project, a marker where each clip starts (a new take often starts there).
    cut: 0-based indices of lines that are cut now, marked （已删）."""
    starts = [(c["start"], k + 1, c["name"]) for k, c in enumerate((p.get("vlog") or {}).get("clips", []))]
    rows, s = [], 0
    for n, c in enumerate(lines, 1):
        while s < len(starts) and starts[s][0] <= c["start"] + 0.05:
            rows.append(f"—— 片段 {starts[s][1]}：{starts[s][2]} ——")
            s += 1
        mark = "（已删）" if cut and n - 1 in cut else ""
        rows.append(f"[{n}] {mmss(c['start'])} {c['end'] - c['start']:.1f}秒 {mark}{c['text']}")
    return "\n".join(rows)


def prompt_head(p: dict) -> str:
    has_clips = len((p.get("vlog") or {}).get("clips", [])) > 1
    return PROMPT_HEAD.format(clips="“—— 片段 ——”是素材的分界：一段素材通常是重新按了一次录制键，重录常常出现在分界前后。"
                              if has_clips else "")


def build_messages(p: dict, o: dict, lang: str) -> list:
    lines = lines_of(p)
    head = prompt_head(p)
    note = f"\n这条视频的要求：{o['note']}\n" if o["note"] else ""
    rows = line_rows(p, lines)
    if o["mode"] == "best":
        body = PROMPT_BEST.format(target=round(o["target"]), max_keep=MAX_KEEP, note=note, lang=LANG_LINE[lang], lines=rows)
    else:
        offtopic = ("和要求无关的内容（要求见下）。" if o["note"]
                    else "明显和整条视频的主题无关的内容；拿不准就不要删。")
        body = PROMPT_TRIM.format(offtopic=offtopic, note=note, lang=LANG_LINE[lang], lines=rows)
    return [{"role": "user", "content": head + body}]


# Rough token counts for the estimate (Qwen: about 0.75 tokens per Chinese character; row prefix about 10 tokens)
EST_BASE, EST_PER_CHAR, EST_PER_LINE = 650, 0.75, 10
EST_OUT_BASE, EST_OUT_PER_CUT = 30, 40


def estimate(pid: str, body: dict, cfg: dict) -> dict:
    """body: the check options, or {mode: "refine", text} for a follow-up request."""
    p = load_project(pid)
    lines = lines_of(p)
    if not lines:
        raise AppError("review.noLines")
    u = Usage(cfg)
    u.prompt = round(EST_BASE + EST_PER_CHAR * sum(len(c["text"]) for c in lines) + EST_PER_LINE * len(lines))
    if body.get("mode") == "refine":
        o = {"mode": "refine", "target": None}
        hist = ((p.get("review") or {}).get("requests") or [])[-HISTORY:]
        u.prompt += round(EST_PER_CHAR * (len(str(body.get("text", ""))) + sum(len(h["text"]) + len(h["reply"]) for h in hist)))
        guess = 3
    else:
        o = parse_options(body, p)
        guess = MAX_KEEP if o["mode"] == "best" else max(2, round(len(lines) * 0.15))
    u.completion = EST_OUT_BASE + EST_OUT_PER_CUT * guess
    return {"lines": len(lines), "prompt": u.prompt, "completion": u.completion, "cost": u.as_dict()["cost"],
            "model": cfg["model"], "mode": o["mode"], "target": o["target"]}


# ---------------------------------------------------------------------------
# Follow-up requests ("再提要求"): one sentence at a time, against what is cut now
# ---------------------------------------------------------------------------
REQUEST_MAX = 300
HISTORY = 6               # earlier requests sent along, so "那句也删了" can refer back

PROMPT_REFINE = """
用户在看剪辑结果，提了一条新要求。字幕里标“（已删）”的行现在是剪掉的，其余的行会留在成片里。{before}
请按新要求给出调整：
- cut：要再删掉的行（只能是现在没删的行）；
- keep：要恢复的行（只能是现在标了“（已删）”的行）；
- reply：用一句话告诉用户你做了什么。看不懂要求、或者要求做不到（比如要加字幕里没有的内容），就在 reply 里说明，cut 和 keep 留空。
连续几行合成一条（first 到 last）。只动和这条要求有关的行，别的行保持现状。
{history}
新要求：{text}

只输出 JSON，不要别的文字：
{{"reply": "一句话", "cut": [{{"first": 行号, "last": 行号, "reason": "一句话原因"}}], "keep": [{{"first": 行号, "last": 行号, "reason": "一句话原因"}}]}}{lang}

字幕：
{lines}"""

LANG_REPLY = {"zh": "\nreply 和 reason 用中文写。", "en": "\nWrite reply and each reason in English."}


class Ask(BaseModel):
    first: int
    last: int
    reason: str = ""


class RefineReply(BaseModel):
    reply: str = ""
    cut: list[Ask] = []
    keep: list[Ask] = []


def cut_lines(p: dict, lines: list[dict]) -> set[int]:
    """0-based indices of lines that are at least half inside a text cut."""
    cuts = sorted((float(a), float(b)) for a, b in (p.get("edit") or {}).get("cuts", []))
    out = set()
    for k, c in enumerate(lines):
        over = sum(max(0.0, min(b, c["end"]) - max(a, c["start"])) for a, b in cuts)
        if over >= (c["end"] - c["start"]) * 0.5:
            out.add(k)
    return out


def clean_request(text: str) -> str:
    text = " ".join(str(text or "").split())[:REQUEST_MAX]
    if not text:
        raise AppError("review.noRequest")
    return text


def build_refine(p: dict, text: str, lang: str, cut: set[int]) -> list:
    lines = lines_of(p)
    rv = p.get("review") or {}
    before = ""
    if rv.get("mode"):
        before = "\n之前已经按“" + ("精剪：去掉重录、说一半、口头禅、跑题" if rv["mode"] == "trim" else
                                     f"精华：只留最好的几段，合计约 {round(rv.get('target') or 0)} 秒") + "”检查过一遍"
        before += f"，当时的要求是：{rv['note']}。" if rv.get("note") else "。"
    hist = (rv.get("requests") or [])[-HISTORY:]
    history = ("\n之前提过的要求（按先后）：\n" + "\n".join(f"- {h['text']}（你的回答：{h['reply']}）" for h in hist) + "\n"
               if hist else "")
    body = PROMPT_REFINE.format(before=before, history=history, text=text, lang=LANG_REPLY[lang],
                                lines=line_rows(p, lines, cut))
    return [{"role": "user", "content": prompt_head(p) + body}]


def task_refine(job: dict, pid: str, text: str, cfg: dict) -> None:
    """Turn one follow-up request into suggestions: kind "request" (cut these lines) and kind "keep" (restore
    these cut lines). They replace the suggestions of the previous request; the cuts already made stay."""
    lang = job["lang"]
    p = load_project(pid)
    lines = lines_of(p)
    if not lines:
        raise AppError("review.noLines")
    n = len(lines)
    cut = cut_lines(p, lines)
    usage = Usage(cfg)
    say(job, "review.refining", model=cfg["model"])
    job["progress"] = 0.1
    reply = chat_json(cfg, build_refine(p, text, lang, cut), RefineReply, usage, cl=client(cfg),
                      check=lambda r: "\n".join(check_ids(r.cut + r.keep, n)) or None, lenient=True)
    items = []
    for ranges, kind, want_cut in ((reply.cut, "request", False), (reply.keep, "keep", True)):
        why = {}
        for r in ranges:
            if 1 <= r.first <= r.last <= n:
                for k in range(r.first - 1, r.last):
                    why.setdefault(k, r.reason.strip())
        # Only lines whose state would change: cut suggestions on kept lines, keep suggestions on cut lines
        idx = [k for k in sorted(why) if (k in cut) == want_cut]
        items += [line_item(lines, a, b, kind, why[a]) for a, b in runs(idx)]
    for it in items:   # own id prefixes, so an ignore flag never carries over from another check's suggestion
        it["id"] = ("k" if it["kind"] == "keep" else "q") + it["id"][1:]
    answer = reply.reply.strip() or "-"
    with _LOCK:
        p = load_project(pid)
        rv = p.get("review") or {"mode": None, "items": [], "highlights": []}
        rv["items"] = sorted([x for x in rv["items"] if x["kind"] not in ("request", "keep")] + items, key=lambda x: x["a"])
        rv["requests"] = ((rv.get("requests") or []) + [{"text": text, "reply": answer, "n": len(items),
                                                        "created": time.time(), "usage": usage.as_dict()}])[-20:]
        p["review"] = rv
        save_project(p)
    job["result"] = len(items)
    say(job, "review.refined", reply=answer, n=len(items))


def running_job(pid: str) -> str | None:
    return next((j["id"] for j in JOBS.values()
                 if j["kind"] == "review" and j["project"] == pid and j["status"] == "running"), None)


def check_ids(ranges, n: int) -> list[str]:
    bad = [f"{r.first}-{r.last}" for r in ranges if not (1 <= r.first <= r.last <= n)]
    return [f"这些行号范围不对：{', '.join(bad)}（只有第 1 到第 {n} 行，first 不能大于 last）"] if bad else []


def task_review(job: dict, pid: str, o: dict, cfg: dict) -> None:
    """job["result"] = number of suggestions; the review itself is saved in the project."""
    lang = job["lang"]
    p = load_project(pid)
    lines = lines_of(p)
    if not lines:
        raise AppError("review.noLines")
    n = len(lines)
    usage = Usage(cfg)
    say(job, "review.asking", n=n, model=cfg["model"])
    job["progress"] = 0.1
    msgs = build_messages(p, o, lang)

    if o["mode"] == "best":
        total = sum(c["end"] - c["start"] for c in lines)

        def check(r: BestReply) -> str | None:
            probs = check_ids(r.keep, n)
            if not probs:
                if not r.keep:
                    probs.append("至少要留一段")
                if len(r.keep) > MAX_KEEP:
                    probs.append(f"最多 {MAX_KEEP} 段，现在是 {len(r.keep)} 段")
                kept = sum(lines[k]["end"] - lines[k]["start"] for k in covered(r.keep))
                if total > o["target"] * 1.2 and not (0.6 * o["target"] <= kept <= 1.4 * o["target"]):
                    probs.append(f"留下的内容合计约 {kept:.0f} 秒，要求大约 {o['target']:.0f} 秒，请增减")
            return "\n".join(probs) or None
        reply = chat_json(cfg, msgs, BestReply, usage, cl=client(cfg), check=check, lenient=True)
        keep = {k for k in covered(reply.keep) if 0 <= k < n}
        highlights = [{"a": round(lines[r.first - 1]["start"], 3), "b": round(lines[r.last - 1]["end"], 3),
                       "text": joined(lines, r.first - 1, r.last - 1), "reason": r.reason.strip()}
                      for r in sorted(reply.keep, key=lambda r: r.first) if 1 <= r.first <= r.last <= n]
        ai = [line_item(lines, a, b, "notbest", "") for a, b in runs([k for k in range(n) if k not in keep])]
    else:
        reply = chat_json(cfg, msgs, TrimReply, usage, cl=client(cfg),
                          check=lambda r: "\n".join(check_ids(r.cuts, n)) or None, lenient=True)
        highlights = []
        seen, ai = set(), []
        for c in sorted(reply.cuts, key=lambda c: c.first):
            if 1 <= c.first <= c.last <= n and (c.first, c.last) not in seen:
                seen.add((c.first, c.last))
                ai.append(line_item(lines, c.first - 1, c.last - 1, c.kind, c.reason.strip()))

    job["progress"] = 0.9
    rules = rule_items(p, load_words(pid)) if (WORK / pid / "words.json").exists() else []
    rv = {"mode": o["mode"], "note": o["note"], "target": o["target"], "model": cfg["model"], "version": PROMPT_VERSION,
          "lang": lang, "created": time.time(), "usage": usage.as_dict(), "highlights": highlights,
          "items": sorted(ai + not_covered(rules, ai), key=lambda x: x["a"])}
    with _LOCK:
        p = load_project(pid)
        p["review"] = rv
        save_project(p)
    job["result"] = len(rv["items"])
    tokens = f"{usage.prompt + usage.completion:,}"
    cost = usage.as_dict()["cost"]
    if cost is None:
        say(job, "review.done", n=len(rv["items"]), tokens=tokens)
    else:
        say(job, "review.doneCost", n=len(rv["items"]), tokens=tokens, cost=f"{cost:.3f}")


def covered(ranges) -> list[int]:
    """0-based line indices inside any first..last range."""
    out = set()
    for r in ranges:
        out.update(range(r.first - 1, r.last))
    return sorted(out)


def runs(idx: list[int]) -> list[tuple[int, int]]:
    """Consecutive runs of indices -> [(first, last)]."""
    out = []
    for k in idx:
        if out and out[-1][1] == k - 1:
            out[-1] = (out[-1][0], k)
        else:
            out.append((k, k))
    return out


def joined(lines: list[dict], i: int, j: int, limit: int = 60) -> str:
    """The lines' text; when long, the start and the end, cut at a line boundary where possible."""
    text = " ".join(str(c["text"]) for c in lines[i:j + 1])
    if len(text) <= limit:
        return text
    head, tail = text[:limit // 2], text[-(limit // 2):]
    if " " in head[limit // 4:]:
        head = head[:head.rindex(" ")]
    if " " in tail[:limit // 4]:
        tail = tail[tail.index(" ") + 1:]
    return f"{head} … {tail}"


def line_item(lines: list[dict], i: int, j: int, kind: str, reason: str) -> dict:
    a = lines[i]["start"]
    return {"id": f"a{a:.2f}", "source": "ai", "kind": kind, "level": "line", "a": round(a, 3),
            "b": round(lines[j]["end"], 3), "text": joined(lines, i, j), "reason": reason, "lines": j - i + 1}


def get_review(pid: str) -> dict | None:
    pdir(pid)
    return load_project(pid).get("review")
