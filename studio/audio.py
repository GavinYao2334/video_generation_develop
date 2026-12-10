"""Audio edits on a subtitle project: re-recorded lines and voice-over.

project["audio"] = {"takes": [...], "mutes": [[a, b, "mute" | "duck"], ...]}; the files are in
workspace/projects/<id>/audio/: t01_raw.webm (the recording as it arrived) and t01_1.wav (processed; a new number each
time it is processed again, so the browser never plays a stale copy).

- A re-recorded line ("fix") replaces the original sound of one line. It sits in source time: at..at+dur covers the
  line, the original is muted there and the file plays instead. The file is made to sound like the original:
  the microphone's tone is matched to the original voice with an equaliser, the loudness to the original speech, and a
  bed of the original's own background noise (taken from the pauses around it) runs under it, so the room does not go
  silent. The speech is placed where the original speech started and, when it is longer, squeezed into the room up to
  the next line (time-stretched without changing the pitch). It is cut with the video, like the rest of the sound.
- A voice-over ("voice") goes on top, and should sound like it was added: only noise reduction, a gentle compressor
  and the same loudness as the talking. It is anchored at a source time `at`, but laid on the output timeline: it plays
  on from where `at` lands in the cut video, whatever is cut after that. The original under it is kept, lowered
  ("duck") or muted.
- "mutes" lower or silence the original over a source range, by hand.
Nothing here changes the source video; export mixes everything (export_plan) and the page previews it (web/audio.js).
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

import subtitle as core

from .config import ROOT
from .i18n import AppError
from .projects import WORK

SR = 48000
HOP = 960                 # 20 ms analysis frames
PEAK_RATE = 100           # waveform values per second
NFFT = 4096               # spectrum and equaliser size
KINDS = ("fix", "voice")
UNDER = ("keep", "duck", "mute")
DUCK = 0.25               # the original under a voice-over set to "duck" (-12 dB)
MUTE_DUCK = 0.2           # a range lowered by hand (-14 dB)
FIX_FADE = 0.03           # crossfade between the original and a re-recorded line
VOICE_FADE = 0.2          # how quickly the original goes down under a voice-over
MUTE_FADE = 0.05
MAX_STRETCH = 1.25        # squeeze a long take at most this much (faster is audible)
EQ_BOOST = 10             # most the equaliser lifts a band, dB (more lifts the microphone's noise too)
MAX_RAW = 300 * 1024 * 1024
EXTS = ("webm", "ogg", "wav", "m4a", "mp4", "mp3", "aac", "flac")
# Third-octave bands the equaliser works in, 50 Hz .. 16 kHz
BANDS = 1000 * 2 ** (np.arange(-13, 13) / 3)


def adir(pid: str) -> Path:
    d = WORK / pid / "audio"
    d.mkdir(exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Reading and writing sound
# ---------------------------------------------------------------------------
def decode(src: Path, start: float | None = None, dur: float | None = None, af: str | None = None,
           sr: int = SR) -> np.ndarray:
    """Mono float samples of a file (or a part of it), optionally through an FFmpeg audio filter."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    if dur is not None:
        cmd += ["-t", f"{max(0.0, dur):.3f}"]
    cmd += ["-i", str(src), "-vn", "-ac", "1", "-ar", str(sr)]
    if af:
        cmd += ["-af", af]
    r = subprocess.run([*cmd, "-f", "f32le", "-"], capture_output=True)
    if r.returncode != 0:
        raise AppError("take.unreadable", detail=r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout, dtype="<f4").astype(np.float32)


def write_wav(path: Path, x: np.ndarray, sr: int = SR) -> None:
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def ffmpeg_filter(x: np.ndarray, af: str) -> np.ndarray:
    """Run samples through an FFmpeg audio filter (used for the time stretch)."""
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "in.wav"
        write_wav(f, x)
        return decode(f, af=af)


def fade(x: np.ndarray, a: float, b: float) -> np.ndarray:
    """Fade in over a seconds and out over b seconds (in place)."""
    na, nb = min(len(x), int(a * SR)), min(len(x), int(b * SR))
    if na:
        x[:na] *= np.linspace(0, 1, na, dtype=np.float32)
    if nb:
        x[len(x) - nb:] *= np.linspace(1, 0, nb, dtype=np.float32)
    return x


def soft_limit(x: np.ndarray, knee: float = 0.9) -> np.ndarray:
    """Keep peaks under 1 without a hard clip"""
    over = np.abs(x) > knee
    if over.any():
        x = x.copy()
        x[over] = np.sign(x[over]) * (knee + (1 - knee) * np.tanh((np.abs(x[over]) - knee) / (1 - knee)))
    return x


def peaks_b64(x: np.ndarray) -> str:
    """Waveform for the page: the loudest sample of every 10 ms, square-rooted (quiet speech stays visible), 0..255"""
    n = SR // PEAK_RATE
    m = -(-len(x) // n)
    buf = np.zeros(m * n, np.float32)
    buf[:len(x)] = np.abs(x)
    pk = buf.reshape(m, n).max(axis=1)
    return base64.b64encode((np.sqrt(np.clip(pk, 0, 1)) * 255).astype(np.uint8).tobytes()).decode()


# ---------------------------------------------------------------------------
# Speech, noise and tone
# ---------------------------------------------------------------------------
def frame_db(x: np.ndarray) -> np.ndarray:
    m = len(x) // HOP
    if not m:
        return np.full(1, -120.0)
    f = x[:m * HOP].reshape(m, HOP)
    return 10 * np.log10(np.mean(f * f, axis=1) + 1e-12)


def speech_mask(db: np.ndarray) -> np.ndarray:
    """Frames loud enough to be speech, judged against the quietest and loudest parts of the same recording"""
    floor, top = np.percentile(db, 10), np.percentile(db, 97)
    thr = min(max(floor + 10, top - 35), top - 6)
    return db > thr


def segments(mask: np.ndarray, gap: int = 12, shortest: int = 3) -> list[tuple[int, int]]:
    """Runs of speech frames [start, end), joining gaps up to 240 ms and dropping blips under 60 ms"""
    runs, i, n = [], 0, len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        if runs and i - runs[-1][1] <= gap:
            runs[-1] = (runs[-1][0], j)
        else:
            runs.append((i, j))
        i = j
    return [r for r in runs if r[1] - r[0] >= shortest]


def level_db(x: np.ndarray, frames: np.ndarray) -> float | None:
    """Average loudness of the chosen frames (active speech level)"""
    db = frame_db(x)
    sel = db[frames[:len(db)]] if len(frames) else db[:0]
    if len(sel) < 10:
        return None
    return float(10 * np.log10(np.mean(10 ** (sel / 10))))


def avg_spectrum(x: np.ndarray, frames: np.ndarray) -> np.ndarray | None:
    """Average power spectrum of the windows whose centre falls in a chosen frame"""
    if len(x) < NFFT:
        return None
    idx = np.arange(0, len(x) - NFFT + 1, NFFT // 4)
    centre = np.minimum((idx + NFFT // 2) // HOP, len(frames) - 1)
    idx = idx[frames[centre]]
    if len(idx) < 4:
        return None
    win = np.hanning(NFFT).astype(np.float32)
    view = np.lib.stride_tricks.sliding_window_view(x, NFFT)
    acc = np.zeros(NFFT // 2 + 1)
    for part in np.array_split(idx, max(1, len(idx) // 256)):
        acc += (np.abs(np.fft.rfft(view[part] * win, axis=1)) ** 2).sum(axis=0)
    return acc / len(idx)


def band_power(spec: np.ndarray) -> np.ndarray:
    f = np.fft.rfftfreq(NFFT, 1 / SR)
    out = []
    for c in BANDS:
        m = (f >= c * 2 ** (-1 / 6)) & (f < c * 2 ** (1 / 6))
        out.append(spec[m].mean() if m.any() else 0.0)
    return np.array(out)


def match_gains(ref_s, ref_n, take_s, take_n) -> np.ndarray:
    """Equaliser (dB per band) that gives the take the tone of the original voice. Noise is taken out of both
    spectra first, so a hissy room does not read as a bright voice. The overall level is left alone (set apart)."""
    rs, ts = band_power(ref_s), band_power(take_s)
    rn = band_power(ref_n) if ref_n is not None else np.zeros_like(rs)
    tn = band_power(take_n) if take_n is not None else np.zeros_like(ts)
    rc = np.maximum(rs - rn, rs * 0.05) + 1e-14
    tc = np.maximum(ts - tn, ts * 0.05) + 1e-14
    g = 10 * np.log10(rc / tc)
    g -= g[(BANDS >= 200) & (BANDS <= 4000)].mean()
    g = np.convolve(np.pad(g, 1, mode="edge"), [0.25, 0.5, 0.25], "valid")
    g = np.clip(g, -24, EQ_BOOST)
    g[BANDS < 80] = np.minimum(g[BANDS < 80], 0)   # never boost rumble
    return g


def fft_convolve(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    n = len(x) + len(h) - 1
    size = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[:n].astype(np.float32)


def equalise(x: np.ndarray, gains: np.ndarray) -> np.ndarray:
    """Linear-phase FIR equaliser from the band gains (no phase smear on the voice)"""
    f = np.fft.rfftfreq(NFFT, 1 / SR)
    g = np.interp(np.log2(np.maximum(f, 1.0)), np.log2(BANDS), gains)
    h = np.fft.irfft(10 ** (g / 20), NFFT)
    h = (np.roll(h, NFFT // 2) * np.hanning(NFFT)).astype(np.float32)
    return fft_convolve(x, h)[NFFT // 2:NFFT // 2 + len(x)]


def noise_bed(pieces: list[np.ndarray], n: int) -> np.ndarray:
    """Background noise n samples long, chained from the given pieces with equal-power crossfades"""
    xf = int(0.04 * SR)
    pieces = [p for p in pieces if len(p) > 3 * xf]
    if not pieces or n <= 0:
        return np.zeros(max(0, n), np.float32)
    t = np.linspace(0, np.pi / 2, xf, dtype=np.float32)
    fin, fout = np.sin(t), np.cos(t)
    out, i = pieces[0].copy(), 1
    while len(out) < n:
        p = pieces[i % len(pieces)]
        i += 1
        out[-xf:] = out[-xf:] * fout + p[:xf] * fin
        out = np.concatenate([out, p[xf:]])
    return out[:n]


# ---------------------------------------------------------------------------
# The original around a line
# ---------------------------------------------------------------------------
def load_words(pid: str) -> list[tuple[float, float]]:
    f = WORK / pid / "words.json"
    if not f.exists():
        return []
    words = json.loads(f.read_text(encoding="utf-8"))
    return sorted((float(u["start"]), float(u["end"])) for s in words["sentences"] for u in s)


def source_file(p: dict) -> Path:
    return WORK / p["id"] / p["source"]


class Ref:
    """The original sound over r0..r1: its speech (from the recognised words) and its background noise (the pauses)."""

    def __init__(self, p: dict, words: list[tuple[float, float]], r0: float, r1: float):
        self.ok = bool(p["meta"].get("acodec"))
        self.x = decode(source_file(p), r0, r1 - r0) if self.ok else np.zeros(0, np.float32)
        self.r0 = r0
        db = frame_db(self.x)
        n = len(db)
        times = r0 + (np.arange(n) + 0.5) * HOP / SR
        inside = [w for w in words if w[1] > r0 and w[0] < r1]
        in_word = np.zeros(n, bool)
        for s, e in inside:
            in_word[int(max(0, (s - r0) * SR / HOP)):int(max(0, (e - r0) * SR / HOP)) + 1] = True
        loud = speech_mask(db) if n > 10 else np.zeros(n, bool)
        self.speech = in_word & loud if inside else loud
        # Noise: the pauses between words, keeping clear of the words; the quietest frames when there are no words
        quiet = np.zeros(n, bool)
        if inside:
            prev = r0 - 1
            for s, e in inside + [(r1 + 1, r1 + 1)]:
                if s - prev >= 0.3:
                    quiet[(times > prev + 0.08) & (times < s - 0.08)] = True
                prev = max(prev, e)
        else:
            quiet = db < np.percentile(db, 20) if n else quiet
        if quiet.any():   # leave out loud "pauses" (laughs, music, speech the recogniser missed)
            quiet &= db <= np.median(db[quiet]) + 6
        self.quiet = quiet
        self.db = db
        self.times = times

    def near(self, a: float, b: float) -> np.ndarray:
        """Speech frames of a..b itself, widened to the lines around it until there is enough to judge by.
        A re-recording mostly says the same words again, and one line's sounds (lots of "s", say) colour its
        spectrum, so the original version of the same line is the fairest thing to compare the new one with."""
        for pad in (0.3, 3, 8, 25):
            m = self.speech & (self.times >= a - pad) & (self.times <= b + pad)
            if m.sum() * HOP / SR >= 0.8:
                return m
        return self.speech

    def noise_pieces(self) -> list[np.ndarray]:
        out, k, n = [], 0, len(self.quiet)
        while k < n:
            if not self.quiet[k]:
                k += 1
                continue
            j = k
            while j < n and self.quiet[j]:
                j += 1
            out.append(self.x[k * HOP:j * HOP].copy())
            k = j
        return out

    def noise_secs(self) -> float:
        return float(self.quiet.sum()) * HOP / SR

    def level(self, frames: np.ndarray | None = None) -> float | None:
        return level_db(self.x, self.speech if frames is None else frames) if self.ok else None


# ---------------------------------------------------------------------------
# Processing a recording
# ---------------------------------------------------------------------------
def trim(y: np.ndarray, lead: float, tail: float) -> tuple[np.ndarray, float]:
    """Cut the silence before and after the speech, leaving lead / tail seconds; returns (samples, seconds cut at the start)"""
    segs = segments(speech_mask(frame_db(y)))
    if not segs:
        raise AppError("take.noSpeech")
    a = max(0, segs[0][0] * HOP - int(lead * SR))
    b = min(len(y), segs[-1][1] * HOP + int(tail * SR))
    return y[a:b], a / SR


def speech_segs(y: np.ndarray, offset: float) -> list[list[float]]:
    """Where the speech is in a processed take (seconds from the start of its file); the page finds pauses with it"""
    return [[round(offset + a * HOP / SR, 3), round(offset + b * HOP / SR, 3)]
            for a, b in segments(speech_mask(frame_db(y)), gap=8)]


def recognise(y: np.ndarray) -> str | None:
    """Text of a re-recorded line, for its subtitle (the speech model is loaded first if need be; None if it can't be)"""
    from .asr import MODEL_LOCK, MODEL_STATE, ensure_model
    if len(y) < SR // 4:
        return ""
    if MODEL_STATE["status"] != "ready":
        try:
            ensure_model()
        except Exception:
            return None
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "take.wav"
        write_wav(f, resample(y, 16000), 16000)
        with MODEL_LOCK:
            sentences = core.recognize(f, core.load_hotwords(ROOT / "hotwords.txt"))
    text = ""
    for u in (u for s in sentences for u in s):
        if text and u.text[:1].isascii() and u.text[:1].isalnum() and text[-1:].isascii() and text[-1:].isalnum():
            text += " "
        text += u.text
    cue = [core.Cue(0, 1, text)]
    core.apply_corrections(cue, core.load_corrections(ROOT / "corrections.txt"))
    return cue[0].text


def resample(y: np.ndarray, sr: int) -> np.ndarray:
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "in.wav"
        write_wav(f, y)
        return decode(f, sr=sr)


def process_fix(p: dict, raw: Path, a: float, b: float, punch: float, opts: dict,
                lo: float = 0.0, hi: float | None = None) -> dict:
    """A re-recording of the line a..b (source seconds). punch: seconds into the recording where the line began
    (what came before was the lead-in played from the original). lo..hi: the room left by the re-recorded lines
    around it, which it must not run into. Returns the take's placement and its sound."""
    dur = float(p["meta"]["duration"])
    words = load_words(p["id"])
    inside = [w for w in words if a - 0.02 <= (w[0] + w[1]) / 2 <= b + 0.02]
    s0, s1 = (inside[0][0], inside[-1][1]) if inside else (a, b)
    prev_end = max([w[1] for w in words if w[1] <= s0 - 1e-3 and w not in inside] or [0.0])
    next_start = min([w[0] for w in words if w[0] >= s1 + 1e-3 and w not in inside] or [dur])
    A = max(0.0, lo, prev_end + 0.03, min(a, s0 - 0.12))
    bmax = max(min(dur, next_start - 0.03), s1)
    if hi is not None:
        bmax = min(bmax, hi)
    bmax = max(bmax, A + 0.3)
    warn: list[list] = []

    af = "highpass=f=70" + (",afftdn=nr=14:nf=-50:tn=1" if opts.get("denoise", True) else "")
    y = decode(raw, af=af)[int(max(0.0, punch) * SR):]
    y, _ = trim(y, 0.12, 0.2)
    y_db = frame_db(y)
    y_speech = speech_mask(y_db)

    ref = Ref(p, words, max(0.0, a - 25), min(dur, b + 25))
    near = ref.near(s0, s1)
    match = opts.get("match", True) and ref.ok
    if match:
        rs, ts = avg_spectrum(ref.x, near), avg_spectrum(y, y_speech)
        if rs is not None and ts is not None:
            rn = avg_spectrum(ref.x, ref.quiet) if ref.noise_secs() > 0.3 else None
            tn = avg_spectrum(y, ~y_speech) if (~y_speech).sum() > 20 else None
            y = equalise(y, match_gains(rs, rn, ts, tn))
        else:
            warn.append(["noTone", {}])
    # As loud as the original line; without an original voice, a usual speech level
    target = ref.level(near)
    have = level_db(y, speech_mask(frame_db(y)))
    if have is not None:
        y = y * np.float32(10 ** ((min(max(target if target is not None else -20.0, -45.0), -6.0) - have) / 20))

    # Timing: the speech starts where the original speech started and ends before the next line
    lead = (segments(speech_mask(frame_db(y)))[0][0] * HOP) / SR
    start = s0 - lead
    if start < A:
        y = y[int((A - start) * SR):]
        lead -= A - start
        start = A
    over = start + len(y) / SR - bmax
    if over > 0:   # first drop the silence after the last word, then squeeze, then cut what is left
        segs = segments(speech_mask(frame_db(y)))
        spare = max(0.0, len(y) / SR - segs[-1][1] * HOP / SR - 0.05)
        cut = min(over, spare)
        y = y[:len(y) - int(cut * SR)]
        over -= cut
    if over > 0.01:
        total = len(y) / SR
        tempo = min(MAX_STRETCH, total / max(0.1, total - over))
        y = ffmpeg_filter(y, f"rubberband=tempo={tempo:.4f}")
        warn.append(["stretch", {"pct": round((tempo - 1) * 100)}])
        room = bmax - start
        if len(y) / SR > room + 0.01:
            warn.append(["truncated", {"s": round(len(y) / SR - room, 1)}])
            y = fade(y[:int(room * SR)], 0, 0.08)
    new_len = sum(e - s for s, e in segments(speech_mask(frame_db(y)))) * HOP / SR
    old_len = sum(min(e, s1) - max(s, s0) for s, e in inside) if inside else s1 - s0
    if old_len - new_len > 0.6 and new_len < old_len * 0.75:
        warn.append(["short", {"s": round(old_len - new_len, 1)}])

    end = start + len(y) / SR
    B = min(bmax, max(s1 + 0.12, end + 0.05))
    B = max(B, end)
    n = int(round((B - A) * SR))
    pieces = ref.noise_pieces() if match else []
    if match and ref.noise_secs() < 0.2:
        warn.append(["noNoise", {}])
    out = noise_bed(pieces, n)
    y = fade(y.copy(), 0.015, 0.015)
    off = int(round((start - A) * SR))
    out[off:off + len(y)] += y[:max(0, n - off)]
    out = soft_limit(fade(out, FIX_FADE, FIX_FADE))
    text = recognise(y) if opts.get("asr", True) else ""
    if text is None:
        warn.append(["noAsr", {}])
        text = ""
    return {"at": round(A, 4), "dur": round(n / SR, 4), "segs": speech_segs(out[off:off + len(y)], (start - A)),
            "peaks": peaks_b64(out), "warn": warn, "text": text, "_samples": out}


def process_voice(p: dict, raw: Path, at: float, opts: dict) -> dict:
    """A voice-over recorded from `at`. Returns its sound and `lead`, the silence cut from its start (the page
    moves the anchor by that much on the output timeline)."""
    dur = float(p["meta"]["duration"])
    af = "highpass=f=80" + (",afftdn=nr=14:nf=-50:tn=1" if opts.get("denoise", True) else "") + \
         ",acompressor=threshold=0.125:ratio=2.5:attack=8:release=150"
    y, lead = trim(decode(raw, af=af), 0.1, 0.3)
    ref = Ref(p, load_words(p["id"]), max(0.0, at - 60), min(dur, at + 60))
    target = ref.level()
    have = level_db(y, speech_mask(frame_db(y)))
    if have is not None:
        y = y * np.float32(10 ** ((min(max(target if target is not None else -20.0, -40.0), -8.0) - have) / 20))
    y = soft_limit(fade(y, 0.015, 0.03))
    return {"lead": round(lead, 4), "dur": round(len(y) / SR, 4), "segs": speech_segs(y, 0.0),
            "peaks": peaks_b64(y), "warn": [], "_samples": y}


# ---------------------------------------------------------------------------
# Takes: new, processed again, checked when saved
# ---------------------------------------------------------------------------
def _num(x, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return default if v != v else min(hi, max(lo, v))


def _opts(o: dict) -> dict:
    return {k: bool(o.get(k, True)) for k in ("denoise", "match", "asr")}


def _process(p: dict, kind: str, raw: Path, place: dict, opts: dict) -> dict:
    if kind == "fix":
        return process_fix(p, raw, place["a"], place["b"], place.get("punch", 0.0), opts,
                           place.get("lo", 0.0), place.get("hi"))
    return process_voice(p, raw, place["at"], opts)


def _save(d: Path, tid: str, res: dict) -> str:
    n = 1
    while (d / f"{tid}_{n}.wav").exists():
        n += 1
    name = f"{tid}_{n}.wav"
    write_wav(d / name, res.pop("_samples"))
    return name


def new_take(p: dict, kind: str, data: bytes, ext: str, place: dict, opts: dict) -> dict:
    if kind not in KINDS:
        raise AppError("take.bad")
    if not data:
        raise AppError("take.empty")
    if len(data) > MAX_RAW:
        raise AppError("take.tooBig")
    ext = ext.lower() if ext.lower() in EXTS else "webm"
    d = adir(p["id"])
    used = [int(m.group(1)) for f in d.iterdir() if (m := re.fullmatch(r"t(\d+)_raw\.\w+", f.name))]
    tid = f"t{max(used, default=0) + 1:02d}"
    raw = d / f"{tid}_raw.{ext}"
    raw.write_bytes(data)
    dur = float(p["meta"]["duration"])
    place = {"a": _num(place.get("a"), 0, dur), "b": _num(place.get("b"), 0, dur),
             "at": _num(place.get("at"), 0, dur), "punch": _num(place.get("punch"), 0, 3600),
             "lo": _num(place.get("lo"), 0, dur), "hi": _num(place.get("hi"), 0, dur, dur)}
    opts = _opts(opts)
    res = _process(p, kind, raw, place, opts)
    take = {"id": tid, "kind": kind, "raw": raw.name, "file": _save(d, tid, res), "gain": 0.0, "opts": opts,
            "made": round(time.time())}
    if kind == "fix":
        take.update(a=place["a"], b=place["b"], punch=place["punch"])
    else:
        take.update(at=place["at"], under=opts_under(place.get("under")))
    take.update(res)
    return take


def opts_under(u) -> str:
    return u if u in UNDER else "duck"


def reprocess(p: dict, take: dict, opts: dict) -> dict:
    """Process a take again from its recording with other settings (the page sends the take as it has it)"""
    tid = str(take.get("id", ""))
    if not re.fullmatch(r"t\d{2,4}", tid) or take.get("kind") not in KINDS:
        raise AppError("take.bad")
    d = adir(p["id"])
    raw = d / str(take.get("raw", ""))
    if not re.fullmatch(rf"{tid}_raw\.\w+", raw.name) or not raw.exists():
        raise AppError("take.bad")
    dur = float(p["meta"]["duration"])
    kind = take["kind"]
    opts = _opts({**take.get("opts", {}), **opts})
    if kind == "fix":
        place = {"a": _num(take.get("a"), 0, dur), "b": _num(take.get("b"), 0, dur), "punch": _num(take.get("punch"), 0, 3600),
                 "lo": _num(take.get("lo"), 0, dur), "hi": _num(take.get("hi"), 0, dur, dur)}
    else:   # the voice-over keeps its place: the anchor it has is already after the cut silence
        place = {"at": _num(take.get("at"), 0, dur)}
    res = _process(p, kind, raw, place, opts)
    out = {k: v for k, v in take.items() if k not in ("warn", "lo", "hi")}
    out.update(opts=opts, file=_save(d, tid, res))
    if kind == "voice":
        res.pop("lead", None)
    out.update(res)
    return out


def clean_audio(a: dict, p: dict) -> dict:
    """The audio edits as the page sends them, checked: known fields only, files that exist, times inside the video"""
    dur = float(p["meta"]["duration"])
    d = WORK / p["id"] / "audio"
    takes = []
    for k in (a or {}).get("takes", [])[:500]:
        tid = str(k.get("id", ""))
        if not re.fullmatch(r"t\d{2,4}", tid) or k.get("kind") not in KINDS:
            continue
        f, raw = str(k.get("file", "")), str(k.get("raw", ""))
        if not re.fullmatch(rf"{tid}_\d+\.wav", f) or not (d / f).exists() or not re.fullmatch(rf"{tid}_raw\.\w+", raw):
            continue
        t = {"id": tid, "kind": k["kind"], "file": f, "raw": raw, "at": _num(k.get("at"), 0, dur),
             "dur": _num(k.get("dur"), 0, 3600), "gain": _num(k.get("gain"), -20, 20), "opts": _opts(k.get("opts") or {}),
             "segs": [[_num(s[0], 0, 3600), _num(s[1], 0, 3600)] for s in (k.get("segs") or [])[:5000]
                      if isinstance(s, (list, tuple)) and len(s) == 2],
             "peaks": str(k.get("peaks", ""))[:4_000_000], "made": int(_num(k.get("made"), 0, 1e11))}
        if not re.fullmatch(r"[A-Za-z0-9+/=]*", t["peaks"]):
            t["peaks"] = ""
        if k["kind"] == "fix":
            t.update(a=_num(k.get("a"), 0, dur), b=_num(k.get("b"), 0, dur), punch=_num(k.get("punch"), 0, 3600),
                     text=str(k.get("text", ""))[:500])
        else:
            t["under"] = opts_under(k.get("under"))
        if k.get("warn"):
            t["warn"] = [w for w in k["warn"] if isinstance(w, list) and len(w) == 2 and isinstance(w[1], dict)][:10]
        takes.append(t)
    mutes = []
    for m in (a or {}).get("mutes", [])[:2000]:
        if isinstance(m, (list, tuple)) and len(m) == 3 and m[2] in ("mute", "duck"):
            x, y = _num(m[0], 0, dur), _num(m[1], 0, dur)
            if y > x:
                mutes.append([round(x, 3), round(y, 3), m[2]])
    return {"takes": takes, "mutes": sorted(mutes)}


# ---------------------------------------------------------------------------
# Waveform of the original
# ---------------------------------------------------------------------------
def source_peaks(p: dict) -> dict:
    """Waveform of the original sound for the timeline, cached next to the project"""
    if not p["meta"].get("acodec"):
        return {"rate": PEAK_RATE, "data": ""}
    src = source_file(p)
    d = adir(p["id"])
    cache, stamp = d / "peaks.u8", d / "peaks.json"
    key = {"size": src.stat().st_size, "mtime": int(src.stat().st_mtime)}
    if cache.exists() and stamp.exists() and json.loads(stamp.read_text(encoding="utf-8")) == key:
        return {"rate": PEAK_RATE, "data": base64.b64encode(cache.read_bytes()).decode()}
    sr, n = 8000, 8000 // PEAK_RATE
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-i", str(src), "-vn", "-ac", "1", "-ar", str(sr),
                             "-f", "f32le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out, rest = [], np.zeros(0, np.float32)
    while True:
        chunk = proc.stdout.read(n * 4 * 4096)
        if not chunk:
            break
        x = np.concatenate([rest, np.frombuffer(chunk[:len(chunk) // 4 * 4], dtype="<f4")])
        m = len(x) // n
        out.append(np.abs(x[:m * n]).reshape(m, n).max(axis=1))
        rest = x[m * n:]
    proc.wait()
    if len(rest):
        out.append(np.abs(rest).max(keepdims=True))
    pk = np.concatenate(out) if out else np.zeros(0, np.float32)
    data = (np.sqrt(np.clip(pk, 0, 1)) * 255).astype(np.uint8).tobytes()
    cache.write_bytes(data)
    stamp.write_text(json.dumps(key), encoding="utf-8")
    return {"rate": PEAK_RATE, "data": base64.b64encode(data).decode()}


# ---------------------------------------------------------------------------
# Export: mix everything (FFmpeg filter graph)
# ---------------------------------------------------------------------------
def out_time(t: float, keep: list[tuple[float, float]]) -> float:
    """Source seconds -> seconds in the cut video (a cut part maps to where it was cut out), like timeline.js tlX"""
    o = 0.0
    for a, b in keep:
        if t < a:
            return o
        if t <= b:
            return o + t - a
        o += b - a
    return o


def envelope(spans: list[tuple[float, float, float, float]]) -> str | None:
    """Gain over time as an FFmpeg expression of t: each span (start, end, level, ramp) brings the sound down to level
    inside it, ramping down and back up inside its ends"""
    terms = []
    for s, e, lv, d in spans:
        if e - s <= 1e-3:
            continue
        d = max(1e-3, min(d, (e - s) / 2))
        terms.append(f"(1-{1 - lv:.4f}*clip((t-{s:.4f})/{d:.4f},0,1)*clip(({e:.4f}-t)/{d:.4f},0,1))")
    return "*".join(terms) or None


def has_edits(p: dict) -> bool:
    a = p.get("audio") or {}
    return bool(a.get("takes") or a.get("mutes"))


def export_plan(p: dict, keep: list[tuple[float, float]]) -> dict | None:
    """Filter graph pieces for the export, or None when there are no audio edits.
    pre: [0:a] -> [asrc], the source-time sound (original with the re-recorded lines in and the muted ranges down);
    the cut runs [asrc] -> [acut]; post: [acut] -> [aout], the voice-overs laid on the cut timeline.
    inputs: the take files, FFmpeg inputs 1, 2, ..."""
    if not has_edits(p):
        return None
    d = WORK / p["id"] / "audio"
    au = p["audio"]
    takes = [k for k in au.get("takes", []) if (d / k["file"]).exists() and k.get("dur", 0) > 0]
    fmt = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    inputs: list[Path] = []
    pre: list[str] = []
    post: list[str] = []
    if p["meta"].get("acodec"):
        pre.append(f"[0:a]{fmt}[a_in]")
    else:   # a video without sound still gets the voice
        pre.append(f"aevalsrc=0:c=stereo:s=48000:d={float(p['meta']['duration']):.3f},{fmt}[a_in]")
    fixes = [k for k in takes if k["kind"] == "fix"]
    voices = [k for k in takes if k["kind"] == "voice"]
    spans = [(k["at"], k["at"] + k["dur"], 0.0, FIX_FADE) for k in fixes]
    spans += [(a, b, 0.0 if kind == "mute" else MUTE_DUCK, MUTE_FADE) for a, b, kind in au.get("mutes", [])]
    cur, env = "[a_in]", envelope(spans)
    if env:   # small frames, so the gain changes smoothly
        pre.append(f"{cur}asetnsamples=n=256:p=0,volume='{env}':eval=frame[a_env]")
        cur = "[a_env]"
    labels = []
    for k in fixes:
        inputs.append(d / k["file"])
        i = len(inputs)
        pre.append(f"[{i}:a]{fmt},volume={k.get('gain', 0):.2f}dB,adelay=delays={round(k['at'] * 48000)}S:all=1[fx{i}]")
        labels.append(f"[fx{i}]")
    pre.append(f"{cur}{''.join(labels)}amix=inputs={len(labels) + 1}:normalize=0:duration=first[asrc]" if labels
               else f"{cur}anull[asrc]")
    out_len = sum(b - a for a, b in keep)
    vspans, labels = [], []
    for k in voices:
        x = out_time(k["at"], keep)
        if x >= out_len - 0.05:
            continue
        if k.get("under", "duck") != "keep":
            vspans.append((x, x + k["dur"], 0.0 if k["under"] == "mute" else DUCK, VOICE_FADE))
        inputs.append(d / k["file"])
        i = len(inputs)
        post.append(f"[{i}:a]{fmt},volume={k.get('gain', 0):.2f}dB,adelay=delays={round(x * 48000)}S:all=1[vo{i}]")
        labels.append(f"[vo{i}]")
    cur, env = "[acut]", envelope(vspans)
    if env:
        post.append(f"{cur}asetnsamples=n=256:p=0,volume='{env}':eval=frame[a_duck]")
        cur = "[a_duck]"
    if labels:
        post.append(f"{cur}{''.join(labels)}amix=inputs={len(labels) + 1}:normalize=0:duration=first[a_mix]")
        cur = "[a_mix]"
    post.append(f"{cur}alimiter=limit=0.95:level=0:latency=1[aout]" if takes else f"{cur}anull[aout]")
    return {"inputs": inputs, "pre": pre, "post": post, "n": len(takes)}
