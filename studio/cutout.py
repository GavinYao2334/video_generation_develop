"""Cutting the subject out of a cover picture (web/cover.js: the Cut out window), on this computer: the picture is
not uploaded and its pixels are kept as they are.

Two models in models/ (downloaded once; models/SOURCES.md says where from):
- BiRefNet lite (onnxruntime): finds the main subject by itself, with soft, fine edges (hair). About 7 s per
  picture on an 8-core laptop CPU.
- SAM 2.1 small (transformers on torch): cuts out what is clicked on (points to keep or leave out) or boxed. It reads
  a picture once (about 2 s, kept for the next clicks) and then answers each click in about 0.1 s. Its edges are
  coarser, so the final cut runs BiRefNet again on just that area and keeps BiRefNet's edges inside (a little
  around) what SAM picked, when the two agree on what the thing is.
- Asked in words ("the man on the right"), the vision model (Qwen-VL) gives the box of that thing first; SAM cuts
  inside it.

The result is a new PNG with transparency, cropped to the subject, next to the source in cover/ (c_*.png).
"""
from __future__ import annotations

import base64
import io
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image
from pydantic import BaseModel

from .config import ROOT
from .i18n import AppError

MODEL_DIR = ROOT / "models"
BIREFNET = MODEL_DIR / "birefnet-lite" / "model.onnx"
SAM_DIR = MODEL_DIR / "sam2.1-hiera-small"
SIDE = 1024                      # both models read the picture at 1024 x 1024
PREVIEW = 1024                   # longest side of the mask sent to the page
MAX_POINTS = 60
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)

_LOCK = threading.Lock()         # one model run at a time (each already uses every core)
_M: dict = {}
_EMB: OrderedDict = OrderedDict()    # (file, mtime) -> SAM's reading of the picture; the last 3 pictures
_AUTO: OrderedDict = OrderedDict()   # (file, mtime) -> BiRefNet's mask of the whole picture (uint8); the last 3


def status() -> dict:
    """Which ways of cutting this computer has (the models are downloaded separately)."""
    try:
        import onnxruntime  # noqa: F401
        ort = True
    except ImportError:
        ort = False
    return {"auto": ort and BIREFNET.is_file(), "pick": (SAM_DIR / "model.safetensors").is_file()}


def _remember(cache: OrderedDict, key, value):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > 3:
        cache.popitem(last=False)


def _key(f: Path):
    return (str(f), f.stat().st_mtime_ns)


def load_rgb(f: Path) -> tuple[Image.Image, np.ndarray | None]:
    """The picture as RGB, and its own transparency (0..1) when it has some (a PNG, a cutout cut again)."""
    im = Image.open(f)
    im.load()
    alpha = None
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        alpha = np.asarray(im.getchannel("A"), np.float32) / 255
    return im.convert("RGB"), alpha


def _pixels(img: Image.Image) -> np.ndarray:
    x = np.asarray(img.resize((SIDE, SIDE), Image.BILINEAR), np.float32) / 255
    return ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)


# ---------------------------------------------------------------------------
# BiRefNet: the main subject
# ---------------------------------------------------------------------------
def _birefnet_session():
    if "bi" not in _M:
        if not status()["auto"]:
            raise AppError("cutout.noModel")
        import onnxruntime as ort
        _M["bi"] = ort.InferenceSession(str(BIREFNET), providers=["CPUExecutionProvider"])
    return _M["bi"]


def birefnet(img: Image.Image) -> np.ndarray:
    """How much each pixel belongs to the main subject, 0..1, at the picture's size."""
    sess = _birefnet_session()
    y = sess.run(None, {sess.get_inputs()[0].name: _pixels(img)})[-1][0, 0]
    a = 1 / (1 + np.exp(-y))
    return np.asarray(Image.fromarray(a.astype(np.float32), "F").resize(img.size, Image.BILINEAR)).clip(0, 1)


def auto_mask(f: Path) -> np.ndarray:
    k = _key(f)
    if k not in _AUTO:
        img, own = load_rgb(f)
        with _LOCK:
            a = birefnet(img)
        if own is not None:
            a = a * own
        _remember(_AUTO, k, (a * 255).astype(np.uint8))
    return _AUTO[k].astype(np.float32) / 255


# ---------------------------------------------------------------------------
# SAM 2.1: what was clicked or boxed
# ---------------------------------------------------------------------------
def _sam():
    if "sam" not in _M:
        if not status()["pick"]:
            raise AppError("cutout.noModel")
        from transformers import Sam2Model
        from transformers.utils import logging as hf_logging
        hf_logging.set_verbosity_error()   # its checkpoint is the video model's; the picture part is the same
        _M["sam"] = Sam2Model.from_pretrained(str(SAM_DIR)).eval()
    return _M["sam"]


def _embedding(f: Path, img: Image.Image):
    k = _key(f)
    if k not in _EMB:
        import torch
        model = _sam()
        with torch.inference_mode():
            _remember(_EMB, k, model.get_image_embeddings(torch.from_numpy(_pixels(img))))
    return _EMB[k]


def sam_mask(f: Path, img: Image.Image, points: list, box: list | None) -> tuple[np.ndarray, float]:
    """The thing picked: points [[x, y, 1 keep / 0 leave out]] and / or a box [x1, y1, x2, y2], in the picture's
    pixels. Returns a 0/1 mask at the picture's size and SAM's own guess of how good it is."""
    import torch
    import torch.nn.functional as F
    W, H = img.size
    sx, sy = SIDE / W, SIDE / H
    kw = {}
    if points:
        kw["input_points"] = torch.tensor([[[[x * sx, y * sy] for x, y, _ in points]]], dtype=torch.float32)
        kw["input_labels"] = torch.tensor([[[int(v) for _, _, v in points]]], dtype=torch.long)
    if box:
        kw["input_boxes"] = torch.tensor([[[box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]]], dtype=torch.float32)
    # One click is ambiguous (a shirt or the whole person?): take the best of SAM's three answers
    multi = len(points) == 1 and not box
    with _LOCK:
        emb = _embedding(f, img)
        with torch.inference_mode():
            o = _sam()(image_embeddings=emb, multimask_output=multi, **kw)
    scores = o.iou_scores[0, 0]
    i = int(scores.argmax())
    low = o.pred_masks[0, 0, i]
    m = F.interpolate(low[None, None], size=(H, W), mode="bilinear", align_corners=False)[0, 0] > 0
    return m.numpy().astype(np.float32), float(scores[i])


def refine(img: Image.Image, m: np.ndarray) -> np.ndarray:
    """Finer edges for what SAM picked: BiRefNet on that area alone (with a margin), kept within SAM's mask grown a
    little. When BiRefNet sees something else as the subject there, SAM's mask stays (edges softened a pixel)."""
    import cv2
    ys, xs = np.nonzero(m > 0.5)
    H, W = m.shape
    bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    pad = max(16, int(0.12 * max(bw, bh)))
    x0, y0 = max(0, xs.min() - pad), max(0, ys.min() - pad)
    x1, y1 = min(W, xs.max() + 1 + pad), min(H, ys.max() + 1 + pad)
    mc = m[y0:y1, x0:x1]
    with _LOCK:
        a = birefnet(img.crop((x0, y0, x1, y1)))
    agree = float((a[mc > 0.5] > 0.5).mean())
    out = np.zeros_like(m)
    if agree >= 0.6:
        r = max(3, int(0.02 * max(x1 - x0, y1 - y0)))
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
        grown = cv2.GaussianBlur(cv2.dilate(mc.astype(np.uint8), k).astype(np.float32), (0, 0), r / 2)
        out[y0:y1, x0:x1] = a * grown.clip(0, 1)
    else:
        out[y0:y1, x0:x1] = cv2.GaussianBlur(mc, (0, 0), 1.0)
    return out


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def mask_png(a: np.ndarray) -> str:
    """The mask as a white picture whose transparency is the mask, small enough for the page (a data URL)."""
    h, w = a.shape
    k = min(1.0, PREVIEW / max(w, h))
    al = Image.fromarray((a * 255).astype(np.uint8), "L")
    if k < 1:
        al = al.resize((max(1, round(w * k)), max(1, round(h * k))), Image.BILINEAR)
    im = Image.new("RGBA", al.size, (255, 255, 255, 0))
    im.putalpha(al)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _clean(img: Image.Image, points, box) -> tuple[list, list | None]:
    W, H = img.size
    pts = []
    for p in (points or [])[:MAX_POINTS]:
        if isinstance(p, (list, tuple)) and len(p) == 3 and all(isinstance(v, (int, float)) for v in p):
            pts.append([min(max(float(p[0]), 0), W - 1), min(max(float(p[1]), 0), H - 1), 1 if p[2] else 0])
    b = None
    if isinstance(box, (list, tuple)) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
        x1, x2 = sorted((min(max(float(box[0]), 0), W), min(max(float(box[2]), 0), W)))
        y1, y2 = sorted((min(max(float(box[1]), 0), H), min(max(float(box[3]), 0), H)))
        if x2 - x1 >= 4 and y2 - y1 >= 4:
            b = [x1, y1, x2, y2]
    if not b and not any(p[2] for p in pts):
        raise AppError("cutout.needPick")
    return pts, b


def preview(f: Path, mode: str, points, box) -> dict:
    """The mask to show while picking: BiRefNet's for "auto", SAM's (fast) for "pick"."""
    if mode == "auto":
        a, score = auto_mask(f), None
    else:
        img, own = load_rgb(f)
        pts, b = _clean(img, points, box)
        a, score = sam_mask(f, img, pts, b)
        if own is not None:
            a = a * own
    if float(a.max()) < 0.5:
        raise AppError("cutout.nothing")
    return {"mask": mask_png(a), "score": score, "area": round(float((a > 0.5).mean()), 4)}


def apply(f: Path, out_dir: Path, name: str, mode: str, points, box, fine: bool) -> dict:
    """Cut it: a PNG of the subject only (cropped to it). Returns its name, size and where it sat in the source."""
    img, own = load_rgb(f)
    if mode == "auto":
        a = auto_mask(f)
    else:
        pts, b = _clean(img, points, box)
        m, _ = sam_mask(f, img, pts, b)
        if m.max() < 0.5:
            raise AppError("cutout.nothing")
        a = refine(img, m) if fine and status()["auto"] else m
        if own is not None:
            a = a * own
    ys, xs = np.nonzero(a > 0.02)
    if not len(xs):
        raise AppError("cutout.nothing")
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    rgba = img.crop((x0, y0, x1, y1)).convert("RGBA")
    rgba.putalpha(Image.fromarray((a[y0:y1, x0:x1] * 255).round().astype(np.uint8), "L"))
    rgba.save(out_dir / name, "PNG", optimize=True)
    return {"name": name, "w": x1 - x0, "h": y1 - y0, "x": x0, "y": y0}


# ---------------------------------------------------------------------------
# In words: the vision model gives the box
# ---------------------------------------------------------------------------
FIND_PROMPT = """在这张图里找到：{text}

框住这个东西的整体（比如找的是一个人，就框住这个人露出来的全部）。坐标用相对坐标，左上角是 (0, 0)，右下角是 (1000, 1000)。
只输出 JSON：{{"bbox_2d": [x1, y1, x2, y2]}}；图里没有这个东西就输出 {{"bbox_2d": null}}。"""
FIND_SIDE = 1280     # the picture is sent at most this big


class FindReply(BaseModel):
    bbox_2d: list[float] | None = None


def find_estimate(cfg: dict) -> dict:
    """Roughly what one ask costs (a 1280 x 720 picture: about 900 tokens of picture)."""
    from .llm import Usage
    u = Usage(cfg)
    u.prompt, u.completion = 1100, 40
    return {"model": cfg["model"], "tokens": u.prompt + u.completion, "cost": u.as_dict()["cost"]}


def find_box(f: Path, text: str, cfg: dict) -> dict:
    from .llm import Usage, chat_json, client
    img, _ = load_rgb(f)
    W, H = img.size
    k = min(1.0, FIND_SIDE / max(W, H))
    small = img.resize((round(W * k), round(H * k)), Image.BILINEAR) if k < 1 else img
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=88)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    messages = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": FIND_PROMPT.format(text=text)},
    ]}]
    usage = Usage(cfg)

    def check(r: FindReply):
        b = r.bbox_2d
        if b is not None and (len(b) != 4 or b[2] <= b[0] or b[3] <= b[1]):
            return "bbox_2d 要是 [x1, y1, x2, y2]，而且 x2 > x1、y2 > y1。"
        return None

    r = chat_json(cfg, messages, FindReply, usage, cl=client(cfg), check=check)
    if not r.bbox_2d:
        raise AppError("cutout.notFound", text=text)
    b = r.bbox_2d
    if max(b) <= 1000:     # Qwen3-VL: relative, 0..1000
        box = [b[0] / 1000 * W, b[1] / 1000 * H, b[2] / 1000 * W, b[3] / 1000 * H]
    else:                  # older models answer in pixels of the picture they were sent
        box = [v / k for v in b]
    box = [min(max(box[0], 0), W), min(max(box[1], 0), H), min(max(box[2], 0), W), min(max(box[3], 0), H)]
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        raise AppError("cutout.notFound", text=text)
    return {"box": [round(v, 1) for v in box], "usage": usage.as_dict(), "model": cfg["model"]}
