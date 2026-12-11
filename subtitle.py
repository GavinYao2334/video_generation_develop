"""
Subtitle tool: speech recognition -> short-video line breaking -> SRT/ASS -> (optional) FFmpeg burn-in

Usage:
  python subtitle.py gen  video-or-folder [...]   recognize and write .srt/.ass/.json
  python subtitle.py burn video [...]             burn the matching .srt (may be hand-edited) into *_字幕.mp4
  python subtitle.py run  video-or-folder [...]   gen + burn in one go
  python subtitle.py resplit video [...]          re-break lines after changing options (no re-recognition)
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".flv", ".mp3", ".wav", ".m4a"}
BURN_SUFFIX = "_字幕"

# In-sentence punctuation (possible line-break points) and sentence-final punctuation
PUNCT = set("，。！？、；：,.!?;:…—~～\"'“”‘’（）()《》【】")
KEEP_PUNCT = set("？！?!")  # punctuation kept in subtitles; the rest is dropped on display (short-video style)


# ----------------------------------------------------------------------------
# Data structures
# ----------------------------------------------------------------------------
@dataclass
class Unit:
    """Smallest display unit: one Chinese character or one English word, with times (seconds)."""
    text: str
    start: float
    end: float
    punct_after: str = ""  # punctuation right after it


@dataclass
class Cue:
    start: float
    end: float
    text: str
    en: str = ""  # English translation (made in the studio); which of the two show is the style's "lang"


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def log(msg: str) -> None:
    print(msg, flush=True)


def run_cmd(cmd: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{r.stderr[-2000:]}")


def probe_size(video: Path) -> tuple[int, int]:
    """Displayed width/height of the video (honoring the rotation of phone footage); audio files get a portrait default."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:stream_side_data=rotation:stream_tags=rotate",
         "-of", "json", str(video)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        s = json.loads(r.stdout)["streams"][0]
    except (json.JSONDecodeError, KeyError, IndexError):
        return 1080, 1920
    w, h = int(s["width"]), int(s["height"])
    rot = 0
    for sd in s.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    rot = rot or int(s.get("tags", {}).get("rotate", 0) or 0)
    if abs(rot) % 180 == 90:
        w, h = h, w
    return w, h


def extract_audio(video: Path, wav: Path) -> None:
    run_cmd(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video),
             "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])


def display_len(s: str) -> float:
    """Display width: a Chinese character counts 1, English letters/digits 0.5."""
    return sum(1 if ord(c) > 0x2E80 else 0.5 for c in s)


def ensure_user_files() -> None:
    """hotwords.txt / corrections.txt / styles.json are each user's own settings and stay out of git.
    On first run they are copied from the *.example.* templates in the repo."""
    for name in ("hotwords.txt", "corrections.txt", "styles.json"):
        f = ROOT / name
        if not f.exists():
            stem, ext = name.rsplit(".", 1)
            shutil.copyfile(ROOT / f"{stem}.example.{ext}", f)


def load_hotwords(path: Path | None) -> str:
    if not path or not path.exists():
        return ""
    words = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            words.append(line)
    return " ".join(words)


def load_corrections(path: Path | None) -> list[tuple[str, str]]:
    """Corrections: one `wrong => right` per line, applied after recognition."""
    if not path or not path.exists():
        return []
    pairs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "=>" in line:
            a, b = (x.strip() for x in line.split("=>", 1))
            if a:
                pairs.append((a, b))
    return pairs


# ----------------------------------------------------------------------------
# Speech recognition
# ----------------------------------------------------------------------------
_MODEL = None


MODELS = {
    "model": ("paraformer-zh", "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch"),
    "vad_model": ("fsmn-vad", "iic/speech_fsmn_vad_zh-cn-16k-common-pytorch"),
    "punc_model": ("ct-punc", "iic/punc_ct-transformer_cn-en-common-vocab471067-large"),
}


def local_model_dir(repo: str) -> str | None:
    """Use the local path once the model is downloaded, so startup doesn't check online every time."""
    import os
    cache = Path(os.environ.get("MODELSCOPE_CACHE") or Path.home() / ".cache" / "modelscope")
    d = cache / "models" / repo.replace("/", "--") / "snapshots" / "master"
    return str(d) if (d / "config.yaml").exists() else None


def get_model():
    global _MODEL
    if _MODEL is None:
        import logging
        logging.disable(logging.WARNING)
        from funasr import AutoModel
        log("加载识别模型(首次运行会自动下载，约 2GB)…")
        kw = {k: (local_model_dir(repo) or alias) for k, (alias, repo) in MODELS.items()}
        _MODEL = AutoModel(**kw, disable_update=True, disable_log=True)
    return _MODEL


TOKEN_RE = re.compile(r"[A-Za-z0-9']+|[⺀-鿿豈-﫿]|.", re.S)


def sentence_to_units(sent: dict) -> list[Unit]:
    """Align one FunASR sentence (punctuated text + per-character timestamps) into a list of Units."""
    text = sent.get("text", "")
    stamps = sent.get("timestamp") or []
    s0, s1 = sent["start"] / 1000, sent["end"] / 1000

    units: list[Unit] = []
    for tok in TOKEN_RE.findall(text):
        if tok.isspace():
            continue
        if tok in PUNCT:
            if units:
                units[-1].punct_after += tok
            continue
        units.append(Unit(tok, 0, 0))

    if len(stamps) == len(units):
        for u, (a, b) in zip(units, stamps):
            u.start, u.end = a / 1000, b / 1000
    else:
        # Counts don't match: spread the time evenly by character count (fallback)
        total = sum(max(display_len(u.text), 0.5) for u in units) or 1
        t = s0
        for u in units:
            d = (s1 - s0) * max(display_len(u.text), 0.5) / total
            u.start, u.end = t, t + d
            t += d
    return units


def recognize(wav: Path, hotwords: str) -> list[list[Unit]]:
    model = get_model()
    kw = dict(input=str(wav), sentence_timestamp=True, batch_size_s=300, disable_pbar=True)
    if hotwords:
        kw["hotword"] = hotwords
    res = model.generate(**kw)
    sentences = []
    for r in res:
        for sent in r.get("sentence_info", []):
            units = sentence_to_units(sent)
            if units:
                sentences.append(units)
    return sentences


# ----------------------------------------------------------------------------
# Line breaking
# ----------------------------------------------------------------------------
def word_boundaries(units: list[Unit]) -> set[int]:
    """Segment with jieba; return the set of indices i such that a line may break after unit i."""
    import logging
    import jieba
    jieba.setLogLevel(logging.ERROR)
    joined = "".join(u.text if len(u.text) == 1 else f"\x00{u.text}\x00" for u in units)
    # Map character positions -> unit indices
    char2unit = []
    for i, u in enumerate(units):
        n = len(u.text) + (0 if len(u.text) == 1 else 2)
        char2unit += [i] * n
    ok, pos = set(), 0
    for w in jieba.cut(joined.replace("\x00", " ")):
        pos += len(w)
        if 0 < pos <= len(char2unit):
            i = char2unit[pos - 1]
            # Only a boundary if the word ends exactly where this unit ends
            if pos == len(char2unit) or char2unit[pos] != i:
                ok.add(i)
    return ok


def _len(units: list[Unit]) -> float:
    return display_len("".join(x.text for x in units))


def split_sentence(units: list[Unit], max_chars: float, min_chars: float) -> list[list[Unit]]:
    """Split at punctuation into clauses first, then recursively split long clauses at the "best break"."""
    bounds = word_boundaries(units)
    # 1) Split at punctuation: break only when the clause is long enough; very short ones (like "好，") merge with the next
    chunks, cur = [], []
    for i, u in enumerate(units):
        cur.append(u)
        if u.punct_after and _len(cur) >= min_chars and i < len(units) - 1:
            chunks.append(cur); cur = []
    if cur:
        chunks.append(cur)
    # 2) Recursively split clauses that are too long
    lines: list[list[Unit]] = []
    for ch in chunks:
        lines += _split_long(ch, units.index(ch[0]), bounds, max_chars)
    return lines


def _split_long(seg: list[Unit], offset: int, bounds: set[int], max_chars: float) -> list[list[Unit]]:
    total = _len(seg)
    if total <= max_chars or len(seg) < 2:
        return [seg]
    best, best_score, acc = None, None, 0.0
    for j in range(len(seg) - 1):
        acc += display_len(seg[j].text)
        if acc < 2 or total - acc < 2:          # never leave a one-character line
            continue
        on_word = (offset + j) in bounds
        gap = max(0.0, seg[j + 1].start - seg[j].end)   # speaking pause (seconds)
        score = abs(acc - total / 2) / total            # more balanced is better (0~0.5)
        score -= min(gap, 1.0) * 1.2                    # big bonus for a pause
        score += 0 if on_word else 1.0                  # heavy penalty for splitting a word
        if seg[j].punct_after:
            score -= 0.5
        if best_score is None or score < best_score:
            best, best_score = j, score
    if best is None:
        return [seg]
    return (_split_long(seg[:best + 1], offset, bounds, max_chars)
            + _split_long(seg[best + 1:], offset + best + 1, bounds, max_chars))


def join_units(units: list[Unit], keep_punct: bool) -> str:
    out = ""
    for k, u in enumerate(units):
        if out and u.text[0].isascii() and u.text[0].isalnum():
            out += " "  # space before an English word
        elif out and out[-1].isascii() and out[-1].isalnum():
            out += " "  # also a space between an English word and following Chinese, easier to read
        out += u.text
        p = u.punct_after
        if p and k < len(units) - 1:
            out += p if keep_punct else (" " if p[-1] not in KEEP_PUNCT else p[-1])
        elif p:
            out += p if keep_punct else "".join(c for c in p if c in KEEP_PUNCT)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def build_cues(sentences: list[list[Unit]], args) -> list[Cue]:
    cues: list[Cue] = []
    for units in sentences:
        for line in split_sentence(units, args.max_chars, args.min_chars):
            cues.append(Cue(line[0].start, line[-1].end, join_units(line, args.keep_punct)))
    # Timing cleanup: minimum display time, joining up with the next cue
    for i, c in enumerate(cues):
        nxt = cues[i + 1].start if i + 1 < len(cues) else c.end + 10
        if c.end - c.start < args.min_dur:
            c.end = min(c.start + args.min_dur, nxt)
        # If the gap to the next cue is tiny, close it to avoid flicker
        if 0 < nxt - c.end < 0.3:
            c.end = nxt
    return cues


def apply_corrections(cues: list[Cue], pairs: list[tuple[str, str]]) -> None:
    for c in cues:
        for a, b in pairs:
            c.text = c.text.replace(a, b)


# ----------------------------------------------------------------------------
# Output: SRT / ASS
# ----------------------------------------------------------------------------
def fmt_srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600_000); m, ms = divmod(ms, 60_000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def cue_lines(c: Cue, lang: str = "zh", en_first: bool = False) -> list[str]:
    """What a cue shows: lang "zh" the subtitle text, "en" its English translation, "both" Chinese then English
    (English then Chinese with en_first)."""
    zh, en = c.text.strip(), c.en.strip()
    if lang == "en":
        return [en] if en else []
    if lang == "both":
        return [x for x in ((en, zh) if en_first else (zh, en)) if x]
    return [zh] if zh else []


def write_srt(cues: list[Cue], path: Path, lang: str = "zh", en_first: bool = False) -> None:
    lines, i = [], 0
    for c in cues:
        rows = cue_lines(c, lang, en_first)
        if not rows:
            continue                                     # e.g. a line without English when exporting English only
        i += 1
        lines += [str(i), f"{fmt_srt_time(c.start)} --> {fmt_srt_time(c.end)}", "\n".join(rows), ""]
    path.write_text("\n".join(lines), encoding="utf-8-sig")  # with BOM so CapCut/Premiere don't garble it


def read_srt(path: Path) -> list[Cue]:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        rows = block.strip().split("\n")
        for k, row in enumerate(rows):
            m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", row)
            if m:
                g = list(map(int, m.groups()))
                st = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                en = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                cues.append(Cue(st, en, "\n".join(rows[k + 1:]).strip()))
                break
    return cues


def load_style(name: str) -> dict:
    styles = json.loads((ROOT / "styles.json").read_text(encoding="utf-8"))
    if name not in styles:
        raise SystemExit(f"没有名为 {name!r} 的样式，可选: {', '.join(styles)}")
    return styles[name]


EN_SCALE = 0.7   # default English font size as a fraction of the Chinese one
SUB_LANGS = ("zh", "en", "both")


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    """#RRGGBB → &HAABBGGRR"""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def write_ass(cues: list[Cue], path: Path, size: tuple[int, int], style: dict) -> None:
    w, h = size
    short = min(w, h)
    fs = round(short * style["font_size"])          # font size as a fraction of the short side
    outline = round(fs * style["outline"])
    shadow = round(fs * style.get("shadow", 0))
    margin_v = round(h * style["margin_bottom"])    # distance from the bottom as a fraction (portrait: avoid the platform's buttons)
    bold = -1 if style.get("bold", True) else 0
    border_style = 3 if style.get("box") else 1     # 3 = background box
    # Note: libass's box (BorderStyle=3) uses OutlineColour, and the outline width is the box padding
    outline_col = ass_color(style.get("box_color", "#000000"), style.get("box_alpha", 128)) if style.get("box") \
        else ass_color(style["outline_color"])
    back = ass_color(style.get("shadow_color", "#000000"), 100)

    def t(x: float) -> str:
        cs = int(round(x * 100))
        hh, cs = divmod(cs, 360000); mm, cs = divmod(cs, 6000); ss, cs = divmod(cs, 100)
        return f"{hh}:{mm:02d}:{ss:02d}.{cs:02d}"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{style['font']},{fs},{ass_color(style['color'])},&H000000FF,{outline_col},{back},{bold},0,0,0,100,100,{style.get('spacing', 0)},0,{border_style},{outline},{shadow},2,{round(w*0.06)},{round(w*0.06)},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    def esc(x: str) -> str:
        return x.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")

    # English lines: their own size (a fraction of the Chinese size) and smart wrapping (\q0), since a translation
    # is often longer than the line is wide; Chinese lines are already broken to length and never wrap.
    # Bilingual with en_first: English on top, then the Chinese at the normal size again
    lang = style.get("lang", "zh")
    en_first = lang == "both" and bool(style.get("en_first"))
    en_tag = "{\\fs%d}" % round(fs * style.get("en_scale", EN_SCALE))
    events = []
    for c in cues:
        zh, en = c.text.strip(), c.en.strip()
        parts = [esc(zh)] if lang in ("zh", "both") and zh else []
        if lang in ("en", "both") and en:
            if en_first:
                parts = [en_tag + esc(en)] + ["{\\fs%d}" % fs + x for x in parts]
            else:
                parts.append(en_tag + esc(en))
        if not parts:
            continue
        txt = ("{\\q0}" if lang != "zh" and en else "") + "\\N".join(parts)
        events.append(f"Dialogue: 0,{t(c.start)},{t(c.end)},Default,,0,0,0,,{txt}")
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")


# ----------------------------------------------------------------------------
# Burn-in
# ----------------------------------------------------------------------------
def burn(video: Path, ass: Path, out: Path, crf: int) -> None:
    # Run ffmpeg in the subtitle's folder with a relative file name, avoiding escaping of the Windows drive colon
    run_cmd(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video.resolve()),
             "-vf", f"ass={ass.name}", "-c:v", "libx264", "-crf", str(crf), "-preset", "medium",
             "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out.resolve())],
            cwd=ass.parent)


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------
def collect(paths: list[str]) -> list[Path]:
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(x for x in p.iterdir() if x.suffix.lower() in VIDEO_EXTS and BURN_SUFFIX not in x.stem)
        elif p.exists():
            out.append(p)
        else:
            log(f"找不到文件: {p}")
    return out


def outputs_for(video: Path, args) -> dict[str, Path]:
    d = Path(args.out_dir) if args.out_dir else video.parent
    d.mkdir(parents=True, exist_ok=True)
    return {k: d / f"{video.stem}{ext}" for k, ext in
            [("srt", ".srt"), ("ass", ".ass"), ("json", ".words.json"), ("mp4", f"{BURN_SUFFIX}.mp4")]}


def cmd_gen(video: Path, args) -> None:
    o = outputs_for(video, args)
    if o["srt"].exists() and not args.force:
        log(f"  已有字幕 {o['srt'].name}，跳过识别(加 --force 重新识别)")
        return
    t0 = time.time()
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        extract_audio(video, wav)
        sentences = recognize(wav, load_hotwords(Path(args.hotwords)))
    cues = build_cues(sentences, args)
    apply_corrections(cues, load_corrections(Path(args.corrections)))
    write_srt(cues, o["srt"])
    write_ass(cues, o["ass"], probe_size(video), load_style(args.style))
    # Keep the per-character timestamps for later pipelines (shot library, AI proofreading)
    o["json"].write_text(json.dumps(
        {"source": video.name, "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"  识别完成 {len(cues)} 条字幕，用时 {time.time() - t0:.1f}s → {o['srt'].name}")


def cmd_resplit(video: Path, args) -> None:
    """Re-break lines from the saved per-character timestamps (after changing --max-chars etc.; no re-recognition)."""
    o = outputs_for(video, args)
    if not o["json"].exists():
        raise SystemExit(f"找不到 {o['json'].name}，请先运行 gen")
    data = json.loads(o["json"].read_text(encoding="utf-8"))
    sentences = [[Unit(**u) for u in s] for s in data["sentences"]]
    cues = build_cues(sentences, args)
    apply_corrections(cues, load_corrections(Path(args.corrections)))
    write_srt(cues, o["srt"])
    write_ass(cues, o["ass"], probe_size(video), load_style(args.style))
    log(f"  重新断句 {len(cues)} 条 → {o['srt'].name}(注意：会覆盖你对 .srt 的手动修改)")


def cmd_burn(video: Path, args) -> None:
    o = outputs_for(video, args)
    if not o["srt"].exists():
        raise SystemExit(f"找不到 {o['srt']}，请先运行 gen")
    cues = read_srt(o["srt"])  # the SRT wins, so your manual edits take effect
    write_ass(cues, o["ass"], probe_size(video), load_style(args.style))
    t0 = time.time()
    burn(video, o["ass"], o["mp4"], args.crf)
    log(f"  烧录完成，用时 {time.time() - t0:.1f}s → {o['mp4'].name}")


def main() -> None:
    ap = argparse.ArgumentParser(description="语音识别生成字幕 / 烧录字幕")
    ap.add_argument("cmd", choices=["gen", "burn", "run", "resplit"])
    ap.add_argument("inputs", nargs="+", help="视频文件或文件夹")
    ap.add_argument("--style", default="默认", help="styles.json 里的样式名")
    ap.add_argument("--max-chars", type=float, default=14, help="每行最多字数(英文按半个字)")
    ap.add_argument("--min-chars", type=float, default=4, help="遇到标点时，行长至少多少才断开")
    ap.add_argument("--min-dur", type=float, default=0.8, help="每条字幕最短显示秒数")
    ap.add_argument("--keep-punct", action="store_true", help="保留逗号句号(默认去掉，只留？！)")
    ap.add_argument("--hotwords", default=str(ROOT / "hotwords.txt"))
    ap.add_argument("--corrections", default=str(ROOT / "corrections.txt"))
    ap.add_argument("--out-dir", default="", help="输出目录(默认与视频同目录)")
    ap.add_argument("--crf", type=int, default=18, help="烧录画质，越小越清晰(18 接近无损)")
    ap.add_argument("--force", action="store_true", help="已有 .srt 也重新识别")
    args = ap.parse_args()
    ensure_user_files()

    videos = collect(args.inputs)
    if not videos:
        raise SystemExit("没有找到可处理的视频")
    for i, v in enumerate(videos, 1):
        log(f"[{i}/{len(videos)}] {v.name}")
        try:
            if args.cmd in ("gen", "run"):
                cmd_gen(v, args)
            if args.cmd == "resplit":
                cmd_resplit(v, args)
            if args.cmd in ("burn", "run"):
                cmd_burn(v, args)
        except Exception as e:  # one failure doesn't stop the batch
            log(f"  失败: {e}")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    main()
