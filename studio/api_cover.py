"""Cover maker (web/cover.js): a cover made from a video frame, with text and pictures on it, in 16:9 and 4:3.

The page draws the cover itself (a canvas), so what you see is exactly the file you get. The server only keeps things:
- cover.json in the project folder: the design: for each ratio its own layout (background frame, text and picture
  layers); the shown ratio's at the top level, the other's under "layouts";
- cover/ in the project folder: the frames used (f_*.png, from the original video at full size), the pictures
  dropped in (i_*.*), the cutouts (c_*.png, api_cutout.py), and the last export of each ratio (export_16x9.jpg /
  export_4x3.png ...), ready for publishing.
Also the font list for the cover maker (studio/fonts.py), the files of the app's own fonts, and the text templates
(cover_styles.json in the app folder, shared by all projects)."""
from __future__ import annotations

import io
import json
import re
import threading
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from .api_subtitle import render_still
from .config import ROOT
from .fonts import FONT_DIR, font_file, list_fonts
from .i18n import AppError
from .projects import load_project, pdir

router = APIRouter()
threading.Thread(target=list_fonts, daemon=True).start()   # read the font names once, before the tab first opens

MAX_IMAGE = 40 * 1024 * 1024       # a picture dropped onto the cover
MAX_DOC = 2 * 1024 * 1024          # cover.json
FILE_RE = re.compile(r"(f_\d{6}|[ic]_[0-9a-f]{12}|export_(16x9|4x3))\.(png|jpg|webp|gif)")
RATIOS = {"16x9", "4x3"}


def cover_dir(pid: str):
    d = pdir(pid) / "cover"
    d.mkdir(exist_ok=True)
    return d


def _used(doc: dict) -> set[str]:
    """Files any ratio's layout uses."""
    others = doc.get("layouts")
    names = set()
    for lay in [doc, *(others.values() if isinstance(others, dict) else [])]:
        if isinstance(lay, dict):
            names.add((lay.get("bg") or {}).get("src"))
            names |= {ly.get("src") for ly in lay.get("layers", []) if isinstance(ly, dict)}
    return {n for n in names if isinstance(n, str) and n}


@router.get("/api/fonts")
def api_fonts(rescan: int = 0):
    return {"fonts": list_fonts(bool(rescan)), "dir": str(FONT_DIR)}


@router.get("/api/fonts/file/{name}")
def api_font_file(name: str):
    f = font_file(name)
    if not f:
        raise AppError("cover.noFile", status=404)
    return FileResponse(f, headers={"Cache-Control": "max-age=86400"})


@router.get("/api/projects/{pid}/cover")
def api_cover_get(pid: str):
    """The saved design (None before the first one). Frames and pictures no layer uses any more are tidied away here
    (not on save, so undo in an open page can still bring them back), unless they are only minutes old."""
    f = pdir(pid) / "cover.json"
    doc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    d = pdir(pid) / "cover"
    if d.exists():
        used = _used(doc or {})
        for x in d.iterdir():
            if x.name not in used and not x.name.startswith("export_") and time.time() - x.stat().st_mtime > 600:
                x.unlink(missing_ok=True)
    return {"cover": doc}


@router.put("/api/projects/{pid}/cover")
async def api_cover_put(pid: str, request: Request):
    raw = await request.body()
    if len(raw) > MAX_DOC:
        raise AppError("cover.tooBig")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("layers", []), list) or len(doc.get("layers", [])) > 300:
        raise AppError("cover.bad")
    f = pdir(pid) / "cover.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)
    return {"ok": True}


@router.post("/api/projects/{pid}/cover/frame")
def api_cover_frame(pid: str, t: float):
    """Keep the frame at t (full size, no subtitles) for the cover; the same frame is kept once."""
    p = load_project(pid)
    png, at = render_still(pid, p, t)
    from PIL import Image
    w, h = Image.open(io.BytesIO(png)).size
    fps = p["meta"].get("fps") or 0
    name = f"f_{round(at * fps) if fps else round(at * 1000):06d}.png"
    (cover_dir(pid) / name).write_bytes(png)
    return {"name": name, "w": w, "h": h, "t": round(at, 4)}


@router.post("/api/projects/{pid}/cover/image")
async def api_cover_image(pid: str, request: Request):
    """A picture dropped onto the cover (PNG keeps its transparency). Checked with Pillow; stored as sent."""
    raw = await request.body()
    if len(raw) > MAX_IMAGE:
        raise AppError("cover.tooBig")
    from PIL import Image, UnidentifiedImageError
    try:
        im = Image.open(io.BytesIO(raw))
        fmt, (w, h) = im.format, im.size
        im.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise AppError("cover.badImage") from None
    ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}.get(fmt)
    if not ext:
        raise AppError("cover.badImage")
    name = f"i_{uuid.uuid4().hex[:12]}.{ext}"
    (cover_dir(pid) / name).write_bytes(raw)
    return {"name": name, "w": w, "h": h}


@router.get("/api/projects/{pid}/cover/file/{name}")
def api_cover_file(pid: str, name: str):
    f = pdir(pid) / "cover" / name
    if not FILE_RE.fullmatch(name) or not f.is_file():
        raise AppError("cover.noFile", status=404)
    return FileResponse(f)


@router.post("/api/projects/{pid}/cover/export")
async def api_cover_export(pid: str, request: Request, ratio: str, fmt: str = "jpg"):
    """Keep the exported cover of one ratio (the page downloads the same file), e.g. for publishing later."""
    if ratio not in RATIOS or fmt not in ("jpg", "png"):
        raise AppError("cover.bad")
    raw = await request.body()
    if len(raw) > MAX_IMAGE:
        raise AppError("cover.tooBig")
    d = cover_dir(pid)
    for old in d.glob(f"export_{ratio}.*"):
        old.unlink(missing_ok=True)
    (d / f"export_{ratio}.{fmt}").write_bytes(raw)
    return {"name": f"export_{ratio}.{fmt}"}


# ---------------------------------------------------------------------------
# Text templates: a text's look saved under a name (font, size, colours, outline / box, shadow, spacing, alignment,
# and where it sits in each ratio), for every project. cover_styles.json in the app folder, like styles.json for
# subtitles: the user's own, not in git.
# ---------------------------------------------------------------------------
STYLE_FILE = ROOT / "cover_styles.json"
STYLE_MAX = 200
NUM = (int, float)
STYLE_KEYS = {"font": str, "size": NUM, "bold": bool, "color": str, "outline": NUM, "outline_color": str,
              "shadow": NUM, "shadow_color": str, "box": bool, "box_color": str, "box_alpha": NUM, "spacing": NUM,
              "line": NUM, "align": str}
_STYLE_LOCK = threading.Lock()


def load_cover_styles() -> dict:
    try:
        d = json.loads(STYLE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _style_name(name: str) -> str:
    name = " ".join(name.split())
    if not 1 <= len(name) <= 40 or "/" in name or "\\" in name:
        raise AppError("coverStyle.badName")
    return name


def _clean_style(body) -> dict:
    """Only the look (no text, no id), each value of the right type; positions as {ratio: {x, y}}."""
    if not isinstance(body, dict):
        raise AppError("cover.bad")
    st = {}
    for k, typ in STYLE_KEYS.items():
        v = body.get(k)
        if isinstance(v, typ) and not (typ is NUM and isinstance(v, bool)):
            st[k] = v[:80] if isinstance(v, str) else v
    if "font" not in st or "size" not in st:
        raise AppError("cover.bad")
    at = body.get("at")
    if isinstance(at, dict):
        st["at"] = {r: {"x": float(p["x"]), "y": float(p["y"])} for r, p in at.items()
                    if r in ("16:9", "4:3") and isinstance(p, dict) and all(isinstance(p.get(c), NUM) for c in "xy")}
    return st


def _write_styles(d: dict) -> None:
    tmp = STYLE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STYLE_FILE)


@router.get("/api/cover-styles")
def api_cover_styles():
    return {"styles": load_cover_styles()}


@router.put("/api/cover-styles/{name}")
async def api_cover_style_save(name: str, request: Request):
    """Save (or overwrite) a template under a name."""
    name = _style_name(name)
    st = _clean_style(await request.json())
    with _STYLE_LOCK:
        d = load_cover_styles()
        if name not in d and len(d) >= STYLE_MAX:
            raise AppError("coverStyle.tooMany", n=STYLE_MAX)
        d[name] = st
        _write_styles(d)
    return {"styles": d}


@router.delete("/api/cover-styles/{name}")
def api_cover_style_delete(name: str):
    with _STYLE_LOCK:
        d = load_cover_styles()
        d.pop(" ".join(name.split()), None)
        _write_styles(d)
    return {"styles": d}
