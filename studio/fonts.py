"""Fonts for the cover maker: the fonts installed in Windows (for everyone and for this user) plus the app's own
fonts/ folder, where any .ttf / .otf / .ttc dropped in shows up after a refresh (the page loads those itself, so they
need no installing).

Family names come from each font's "name" table, read directly (no fontTools): the Chinese name for the Chinese UI,
the English name for CSS. "OS/2" says whether a font covers simplified Chinese (code page 936), or failing that the
character map, asked for a few simplified-only characters."""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path

from .config import ROOT

FONT_DIR = ROOT / "fonts"
FONT_DIR.mkdir(exist_ok=True)
FONT_EXT = (".ttf", ".otf", ".ttc")
# Symbol / icon fonts and the CJK extension-plane fonts are no use for writing a title
SKIP = re.compile(r"Symbol|MDL2|Wingdings|Webdings|Marlett|Emoji|Icons|Holo|-Ext[A-Z]$|^SimSun-Ext|^@", re.I)

_cache: dict[str, tuple[float, list[dict]]] = {}


def _read(f, off: int, n: int) -> bytes:
    f.seek(off)
    b = f.read(n)
    if len(b) < n:
        raise ValueError("short read")
    return b


# 这 们 说 学: simplified forms that Japanese and Korean fonts don't have
SIMPLIFIED = (0x8FD9, 0x4EEC, 0x8BF4, 0x5B66)


def _cmap_has(cm: bytes, cps) -> bool:
    """Whether the font's Unicode character map (format 12 or 4) covers every code point in cps."""
    subs = {}
    for i in range(struct.unpack(">H", cm[2:4])[0]):
        pid, eid, off = struct.unpack(">HHI", cm[4 + 8 * i: 12 + 8 * i])
        subs[(pid, eid)] = off
    off = subs.get((3, 10)) or subs.get((0, 4)) or subs.get((3, 1)) or subs.get((0, 3))
    if not off:
        return False
    fmt = struct.unpack(">H", cm[off:off + 2])[0]
    if fmt == 12:
        n = struct.unpack(">I", cm[off + 12:off + 16])[0]
        spans = [struct.unpack(">II", cm[off + 16 + 12 * i: off + 24 + 12 * i]) for i in range(n)]
    elif fmt == 4:
        n = struct.unpack(">H", cm[off + 6:off + 8])[0] // 2
        ends = struct.unpack(f">{n}H", cm[off + 14: off + 14 + 2 * n])
        spans = list(zip(struct.unpack(f">{n}H", cm[off + 16 + 2 * n: off + 16 + 4 * n]), ends))
    else:
        return False
    return all(any(a <= c <= b for a, b in spans) for c in cps)


def _faces(path: Path) -> list[dict]:
    """Each face in a font file: English and Chinese family names, whether it covers simplified Chinese."""
    out = []
    with open(path, "rb") as f:
        head = _read(f, 0, 12)
        offs = [0]
        if head[:4] == b"ttcf":
            n = struct.unpack(">I", head[8:12])[0]
            offs = list(struct.unpack(f">{n}I", _read(f, 12, 4 * n)))
        for off in offs:
            n = struct.unpack(">H", _read(f, off + 4, 2))[0]
            tables = {}
            for i in range(n):
                tag, _, o, ln = struct.unpack(">4sIII", _read(f, off + 12 + 16 * i, 16))
                tables[tag] = (o, ln)
            if b"name" not in tables:
                continue
            cjk = han = False
            if b"OS/2" in tables and tables[b"OS/2"][1] >= 82:
                o2 = _read(f, tables[b"OS/2"][0], 82)
                cjk = bool(struct.unpack(">I", o2[78:82])[0] & (1 << 18))   # ulCodePageRange1 bit 18: GB 936
                han = bool(struct.unpack(">I", o2[46:50])[0] & (1 << 27))   # ulUnicodeRange2 bit 59: CJK ideographs
            o, ln = tables[b"name"]
            nb = _read(f, o, ln)
            _, count, so = struct.unpack(">HHH", nb[:6])
            names = {}
            for i in range(count):
                pid, _, lid, nid, sl, sf = struct.unpack(">HHHHHH", nb[6 + 12 * i: 18 + 12 * i])
                if pid == 3 and nid in (1, 16):   # Windows names: family, typographic family
                    names.setdefault((nid, lid), nb[so + sf: so + sf + sl].decode("utf-16-be", "replace"))
            en = names.get((16, 0x409)) or names.get((1, 0x409))
            zh = names.get((16, 0x804)) or names.get((1, 0x804))
            # Some fonts (Ma Shan Zheng, say) set neither the code page nor a Chinese name: ask the character map
            if en and not cjk and not zh and han and b"cmap" in tables:
                cjk = _cmap_has(_read(f, *tables[b"cmap"]), SIMPLIFIED)
            if en:
                out.append({"name": en.strip(), "label": (zh or en).strip(), "cjk": cjk or bool(zh)})
    return out


def _dirs() -> list[tuple[Path, bool]]:
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    user = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"
    return [(FONT_DIR, True), (win, False), (user, False)]


def list_fonts(rescan: bool = False) -> list[dict]:
    """[{name, label, cjk, file?}], Chinese fonts first. file is set for fonts in the app's fonts/ folder (the page
    loads them from /api/fonts/file/...); the first file found for a family wins, the app folder first."""
    stamp = sum(d.stat().st_mtime for d, _ in _dirs() if d.exists())
    if not rescan and "all" in _cache and _cache["all"][0] == stamp:
        return _cache["all"][1]
    fams: dict[str, dict] = {}
    for d, own in _dirs():
        if not d.exists():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix.lower() not in FONT_EXT:
                continue
            try:
                faces = _faces(p)
            except (OSError, ValueError, struct.error):
                continue
            for fc in faces:
                if SKIP.search(fc["name"]) or fc["name"] in fams:
                    continue
                if own:
                    fc["file"] = p.name
                fams[fc["name"]] = fc
    # "Microsoft YaHei UI" and the like: the same letters as the family without " UI"
    out = [f for n, f in fams.items() if not (n.endswith(" UI") and n[:-3] in fams)]
    out.sort(key=lambda f: (not f["cjk"], "file" not in f, f["label"].lower()))
    _cache["all"] = (stamp, out)
    return out


def font_file(name: str) -> Path | None:
    """A font file in the app's fonts/ folder, by file name (nothing outside it)."""
    p = FONT_DIR / name
    return p if p.parent == FONT_DIR and p.suffix.lower() in FONT_EXT and p.is_file() else None
