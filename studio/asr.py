"""Speech recognition -> subtitles: model loading, the recognition job, re-breaking lines. The actual recognition and line-breaking logic lives in subtitle.py."""
from __future__ import annotations

import json
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import subtitle as core

from .config import ROOT
from .jobs import say
from .projects import WORK, load_project, save_project

MODEL_LOCK = threading.Lock()
MODEL_STATE = {"status": "idle"}  # idle / loading / ready / error


def ensure_model() -> None:
    with MODEL_LOCK:
        if MODEL_STATE["status"] == "ready":
            return
        MODEL_STATE["status"] = "loading"
        try:
            core.get_model()
            MODEL_STATE["status"] = "ready"
        except Exception:
            MODEL_STATE["status"] = "error"
            raise


def split_opts(max_chars: float) -> SimpleNamespace:
    return SimpleNamespace(max_chars=max_chars, min_chars=4, min_dur=0.8, keep_punct=False)


def cues_from_words(pid: str, max_chars: float) -> list[dict]:
    words = json.loads((WORK / pid / "words.json").read_text(encoding="utf-8"))
    sentences = [[core.Unit(**u) for u in s] for s in words["sentences"]]
    cues = core.build_cues(sentences, split_opts(max_chars))
    core.apply_corrections(cues, core.load_corrections(ROOT / "corrections.txt"))
    return [asdict(c) for c in cues]


def recognize_to(d: Path, video: Path, label: str) -> None:
    """Speech recognition on video; writes d/words.json (per-character timestamps) like a normal project.
    label: what words.json records as its source."""
    ensure_model()
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        core.extract_audio(video, wav)
        with MODEL_LOCK:
            sentences = core.recognize(wav, core.load_hotwords(ROOT / "hotwords.txt"))
    (d / "words.json").write_text(json.dumps(
        {"source": label, "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False), encoding="utf-8")


def task_transcribe(job: dict, pid: str, max_chars: float) -> None:
    p = load_project(pid)
    d = WORK / pid
    if MODEL_STATE["status"] != "ready":
        say(job, "asr.loadingModel")
    job["progress"] = 0.05
    ensure_model()
    say(job, "asr.extracting")
    job["progress"] = 0.4
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "audio.wav"
        core.extract_audio(d / p["source"], wav)
        say(job, "asr.recognizing")
        job["progress"] = 0.55
        with MODEL_LOCK:
            sentences = core.recognize(wav, core.load_hotwords(ROOT / "hotwords.txt"))
    (d / "words.json").write_text(json.dumps(
        {"source": p["name"], "sentences": [[asdict(u) for u in s] for s in sentences]},
        ensure_ascii=False), encoding="utf-8")
    say(job, "asr.splitting")
    job["progress"] = 0.9
    p = load_project(pid)
    p["cues"] = cues_from_words(pid, max_chars)
    p["max_chars"] = max_chars
    save_project(p)
    say(job, "asr.done", n=len(p["cues"]))
