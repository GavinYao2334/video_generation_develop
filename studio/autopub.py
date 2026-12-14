"""Publishing a finished video (the Publish tab).

Bilibili and Xiaohongshu: a browser window (the Edge or Chrome already on this computer, driven by Playwright) opens
the site's upload page and fills it in: the video, title, description, tags / topics, cover, schedule and the AI
declaration. It never clicks 发布 / 立即投稿 / 存草稿: the user checks the page and clicks it, and the window waits for
the "posted" page to record it. Each site has its own browser profile in workspace/publish/profiles/<site>, where its
sign-in lives (the user signs in there once, by scanning the QR code; cookies are credentials and stay on this
computer). Page steps that fail (the sites change their pages) are listed, and the user fills those by hand in the
same window. Selectors follow two MIT-licensed projects that fill these pages: social-auto-upload (dreammis) for
Xiaohongshu and bilibili-upload-skill (grapeot) for Bilibili.

YouTube: the official API (youtube.py); nothing is clicked, the upload runs in the background.

One job per site at a time (a profile can only be open once). Every attempt is kept in the project as
publish_records.json: when, which file, title, how it ended (posted / closed / uploaded / failed), the link, and the
steps that had to be done by hand.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import publish as PB
from . import youtube as YT
from .config import WORKSPACE
from .i18n import AppError, t
from .jobs import say
from .projects import load_project, pdir

DIR = WORKSPACE / "publish"
PROFILES = DIR / "profiles"
ACCOUNTS = DIR / "accounts.json"
PLATFORMS = ("bili", "xhs", "yt")
BROWSER = ("bili", "xhs")
CHANNELS = ("msedge", "chrome")       # browsers already installed; Playwright's own Chromium isn't downloaded
LOGIN_WAIT = 10 * 60                  # seconds the sign-in window waits
UPLOAD_WAIT = 90 * 60                 # seconds to wait for the site to take the video
POST_WAIT = 60 * 60                   # seconds the filled page waits for the user to click 发布
RECORDS_MAX = 100
BEIJING = timezone(timedelta(hours=8))

SITES = {
    "bili": {"login": "https://passport.bilibili.com/login",
             "upload": "https://member.bilibili.com/platform/upload/video/frame",
             "nav": "https://api.bilibili.com/x/web-interface/nav", "cookie": "https://www.bilibili.com"},
    "xhs": {"login": "https://creator.xiaohongshu.com/login",
            "home": "https://creator.xiaohongshu.com/new/home",
            "upload": "https://creator.xiaohongshu.com/publish/publish?from=homepage&target=video"},
}
LIMITS = {   # title / description characters, tags (count, characters each), schedule (days ahead)
    "bili": {"title": 80, "desc": 2000, "tags": 10, "tag": 20, "days": 15},
    "xhs": {"title": 20, "desc": 1000, "tags": 10, "tag": 20, "days": 14},
}
# Never clicked: the buttons that post or save (checked on the element's own text before every click)
FORBIDDEN = re.compile(r"^\s*(发布|立即投稿|投稿|存草稿|保存草稿|定时发布|发布笔记|暂存离开|上传并发布)\s*$")

_LOCK = threading.Lock()
_BUSY: dict[str, str] = {}            # site -> job id that has its browser profile (or the YouTube upload)


# ---------------------------------------------------------------------------
# Small files
# ---------------------------------------------------------------------------
def _read(f: Path, empty):
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, type(empty)) else empty
    except (OSError, ValueError):
        return empty


def _write(f: Path, d) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _platform(p: str, browser: bool = False) -> str:
    if p not in (BROWSER if browser else PLATFORMS):
        raise AppError("publish.badPlatform")
    return p


def claim(platform: str, jid: str) -> None:
    with _LOCK:
        if platform in _BUSY:
            raise AppError("autopub.busy", status=409)
        _BUSY[platform] = jid


def release(platform: str, jid: str) -> None:
    with _LOCK:
        if _BUSY.get(platform) == jid:
            del _BUSY[platform]


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
def accounts() -> dict:
    a = _read(ACCOUNTS, {})
    out = {}
    for p in BROWSER:
        x = a.get(p) or {}
        out[p] = {"ok": bool(x.get("ok")) and (PROFILES / p).is_dir(), "name": x.get("name", ""),
                  "checked": x.get("checked", 0)}
    out["yt"] = YT.status()
    with _LOCK:
        out["busy"] = dict(_BUSY)
    return out


def _set_account(p: str, ok: bool, name: str = "") -> None:
    with _LOCK:
        a = _read(ACCOUNTS, {})
        old = a.get(p) or {}
        a[p] = {"ok": ok, "name": (name or old.get("name", "")) if ok else "", "checked": time.time()}
        _write(ACCOUNTS, a)


def logout(platform: str) -> dict:
    """Forget a sign-in: the site's browser profile (its cookies) is deleted; YouTube revokes its token."""
    _platform(platform)
    if platform == "yt":
        YT.disconnect()
        return accounts()
    claim(platform, "logout")
    try:
        prof = PROFILES / platform
        if prof.is_dir() and not prof.is_symlink() and prof.parent == PROFILES:
            shutil.rmtree(prof)
        _set_account(platform, False)
    except OSError:
        raise AppError("autopub.profileInUse", status=409) from None
    finally:
        release(platform, "logout")
    return accounts()


# ---------------------------------------------------------------------------
# The browser
# ---------------------------------------------------------------------------
def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise AppError("autopub.noPlaywright", status=503) from None
    return sync_playwright()


def _launch(pw, platform: str, headless: bool = False):
    """The site's own profile in the installed Edge (or Chrome)."""
    PROFILES.mkdir(parents=True, exist_ok=True)
    err = ""
    for ch in CHANNELS:
        try:
            return pw.chromium.launch_persistent_context(
                str(PROFILES / platform), channel=ch, headless=headless, no_viewport=not headless, locale="zh-CN",
                args=[] if headless else ["--start-maximized"])
        except Exception as e:  # noqa: BLE001 - try the next browser
            err = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
            if "already in use" in str(e) or "ProcessSingleton" in str(e):
                raise AppError("autopub.profileInUse", status=409) from None
    raise AppError("autopub.noBrowser", msg=err)


def _close(ctx) -> None:
    try:
        ctx.close()
    except Exception:  # noqa: BLE001 - already closed by the user
        pass


def _page(ctx, page):
    """The tab to watch: this one, or another open tab if the user closed it; None when the window is gone."""
    try:
        if page is not None and not page.is_closed():
            return page
        pages = [p for p in ctx.pages if not p.is_closed()]
        return pages[-1] if pages else None
    except Exception:  # noqa: BLE001
        return None


def _sleep(page, ms: int) -> None:
    try:
        page.wait_for_timeout(ms)
    except Exception:  # noqa: BLE001 - the page went away; still wait so loops don't spin
        time.sleep(ms / 1000)


def _cancelled(job: dict) -> None:
    if job.get("cancel"):
        raise AppError("autopub.cancelled")


def _step(job: dict, step: str) -> None:
    job["step"] = step
    say(job, "autopub.filling", step=t("autopub.step." + step, job["lang"]))


def _bili_name(ctx) -> tuple[bool, str]:
    """Signed in, and the account name (Bilibili's own nav API, with the profile's cookies)."""
    r = ctx.request.get(SITES["bili"]["nav"], timeout=15000)
    d = (r.json() or {}).get("data") or {}
    return bool(d.get("isLogin")), str(d.get("uname") or "")


def _signed_in(platform: str, ctx, page) -> bool:
    if platform == "bili":
        return any(c["name"] == "SESSDATA" and c.get("value") for c in ctx.cookies(SITES["bili"]["cookie"]))
    url = page.url
    return "creator.xiaohongshu.com" in url and "/login" not in url


def task_login(job: dict, platform: str) -> None:
    """A window on the site's sign-in page; the user signs in (QR code); closes by itself once signed in."""
    try:
        with _playwright() as pw:
            ctx = _launch(pw, platform)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(SITES[platform]["login"], wait_until="domcontentloaded", timeout=60000)
                say(job, "autopub.loginWaiting")
                end = time.time() + LOGIN_WAIT
                while time.time() < end:
                    _cancelled(job)
                    page = _page(ctx, page)
                    if page is None:
                        raise AppError("autopub.loginClosed")
                    try:
                        ok = _signed_in(platform, ctx, page)
                    except Exception:  # noqa: BLE001 - mid-navigation
                        ok = False
                    if ok:
                        name = ""
                        if platform == "bili":
                            _sleep(page, 1500)
                            try:
                                name = _bili_name(ctx)[1]
                            except Exception:  # noqa: BLE001
                                pass
                        _set_account(platform, True, name)
                        job["result"] = {"name": name}
                        say(job, "autopub.loginDone")
                        _sleep(page, 2000)
                        return
                    _sleep(page, 1000)
                raise AppError("autopub.loginTimeout")
            finally:
                _close(ctx)
    finally:
        release(platform, job["id"])


def check(platform: str) -> dict:
    """Is the sign-in still good? Bilibili: its nav API; Xiaohongshu: does the creator page send us to /login
    (a hidden window); YouTube: channels.list."""
    _platform(platform)
    if platform == "yt":
        return {**accounts(), "yt": YT.check()}
    claim(platform, "check")
    try:
        if not (PROFILES / platform).is_dir():
            _set_account(platform, False)
            return accounts()
        with _playwright() as pw:
            ctx = _launch(pw, platform, headless=True)
            try:
                if platform == "bili":
                    ok, name = _bili_name(ctx)
                else:
                    page = ctx.new_page()
                    page.goto(SITES["xhs"]["home"], wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(4000)
                    ok, name = "/login" not in page.url, ""
            except AppError:
                raise
            except Exception as e:  # noqa: BLE001 - network
                raise AppError("autopub.checkFailed", msg=str(e).splitlines()[0][:200]) from None
            finally:
                _close(ctx)
        _set_account(platform, ok, name)
        return accounts()
    finally:
        release(platform, "check")


# ---------------------------------------------------------------------------
# What a project has to publish
# ---------------------------------------------------------------------------
def _cover_files(pid: str) -> dict:
    d = pdir(pid) / "cover"
    out = {}
    for r in ("16x9", "4x3"):
        f = next(iter(sorted(d.glob(f"export_{r}.*"))), None) if d.is_dir() else None
        out[r] = f
    return out


def records(pid: str) -> list:
    return _read(pdir(pid) / "publish_records.json", [])


def _add_record(pid: str, rec: dict) -> None:
    with _LOCK:
        lst = [r for r in records(pid) if r.get("id") != rec["id"]]
        _write(pdir(pid) / "publish_records.json", [rec, *lst][:RECORDS_MAX])


def assets(pid: str) -> dict:
    """Exported videos (newest first; the last export marked), the exported covers, the records, and whether the
    video is portrait (Xiaohongshu's cover then needs 3:4, which the cover maker doesn't make)."""
    p = load_project(pid)
    out = pdir(pid) / "output"
    vids = sorted((f for f in out.glob("*.mp4") if f.name != "export.tmp.mp4"), key=lambda f: f.stat().st_mtime,
                  reverse=True) if out.is_dir() else []
    last = (p.get("last_export") or {}).get("file")
    covers = {r: ({"name": f.name, "time": f.stat().st_mtime} if f else None) for r, f in _cover_files(pid).items()}
    meta = p.get("meta") or {}
    return {"videos": [{"name": f.name, "size": f.stat().st_size, "time": f.stat().st_mtime, "last": f.name == last}
                       for f in vids],
            "covers": covers, "records": records(pid), "portrait": (meta.get("h") or 0) > (meta.get("w") or 0)}


def _video(pid: str, name: str) -> Path:
    out = pdir(pid) / "output"
    f = out / str(name or "")
    if not name or "/" in name or "\\" in name or f.suffix.lower() != ".mp4" or not f.is_file():
        raise AppError("autopub.noVideo")
    return f


def _when(opts: dict, platform: str) -> datetime | None:
    when = YT.parse_time(opts.get("schedule"))
    if when is None:
        return None
    now = time.time()
    if when.timestamp() < now + 10 * 60:
        raise AppError("autopub.scheduleSoon", minutes=10)
    days = LIMITS.get(platform, {}).get("days")
    if days and when.timestamp() > now + days * 86400:
        raise AppError("autopub.scheduleFar", days=days)
    return when


def content(pid: str, platform: str, opts: dict) -> dict:
    """What gets filled in, from publish.json and the dialog; the limits are checked here so the user can fix
    them in the form above rather than in the site's page."""
    pub, lim = PB.load(pid)[platform], LIMITS[platform]
    title, desc = pub["title"].strip(), pub["description"].strip()
    if not title:
        raise AppError("autopub.noTitle")
    if len(title) > lim["title"]:
        raise AppError("autopub.titleLong", n=len(title), max=lim["title"])
    if len(desc) > lim["desc"]:
        raise AppError("autopub.descLong", n=len(desc), max=lim["desc"])
    tags = [t[:lim["tag"]] for t in pub.get("tags") or []][:lim["tags"]]
    covers = _cover_files(pid)
    pick = opts.get("cover")
    if platform == "bili":
        c43, c169 = covers["4x3"], covers["16x9"]
        cover = {"4x3": c43 or c169, "16x9": c169} if pick != "none" and (c43 or c169) else {}
    else:
        f = covers.get(pick) if pick in ("4x3", "16x9") else None
        cover = {"xhs": f} if f else {}
    return {"title": title, "desc": desc, "tags": tags, "video": _video(pid, opts.get("video")), "cover": cover,
            "when": _when(opts, platform), "ai": bool(opts.get("ai"))}


# ---------------------------------------------------------------------------
# Filling a page
# ---------------------------------------------------------------------------
def _short(e: Exception) -> str:
    s = str(e).splitlines()[0] if str(e) else type(e).__name__
    return s[:200]


def click(loc, timeout: float = 8000) -> None:
    """Click, unless the element is a button that posts or saves."""
    loc = loc.first
    loc.wait_for(state="visible", timeout=timeout)
    text, inside = loc.evaluate("e => [(e.innerText || e.value || '').trim(), !!e.closest('.submit-container')]")
    if FORBIDDEN.match(text or "") or inside:
        raise RuntimeError(f"refused to click {text!r}: it posts")
    loc.click(timeout=timeout)


def type_lines(page, text: str) -> None:
    """Into the focused editor: Enter between lines (a new paragraph), the text itself inserted as is."""
    for i, line in enumerate(text.split("\n")):
        if i:
            page.keyboard.press("Enter")
        if line:
            page.keyboard.insert_text(line)


def _settle(page, ms: int = 2000) -> None:
    """Let the upload widget load before choosing the file (choosing too early leaves Bilibili's stuck at 0 MB)."""
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001 - pages with long-lived connections never go idle
        pass
    page.wait_for_timeout(ms)


class Form:
    """One fill: runs the steps, keeps what was filled and what has to be done by hand (and why)."""

    def __init__(self, job: dict, ctx, page):
        self.job, self.ctx, self.page = job, ctx, page
        self.filled: list[str] = []
        self.skipped: list[dict] = []
        self.notes: list[dict] = []

    def alive(self):
        pg = _page(self.ctx, self.page)
        if pg is None:
            raise AppError("autopub.windowClosed")
        self.page = pg
        return pg

    def note(self, key: str, **kw) -> None:
        n = {"key": key, **kw}
        if n not in self.notes:
            self.notes.append(n)

    def run(self, step: str, fn, *args, progress: float | None = None) -> bool:
        _cancelled(self.job)
        self.alive()
        if progress is not None:
            self.job["progress"] = progress
        _step(self.job, step)
        try:
            fn(self, *args)
            self.filled.append(step)
            return True
        except AppError:
            raise
        except Exception as e:  # noqa: BLE001 - one step failing doesn't stop the others
            self.alive()            # a closed window ends the fill
            self.skipped.append({"step": step, "why": _short(e)})
            return False


# --- Bilibili --------------------------------------------------------------
BILI_TITLE = ".video-title input.input-val"
BILI_TAG_INPUT = ".tag-container .tag-input-wrp input.input-val"
BILI_TAG = ".tag-container .label-item-v2-container"
BILI_ITEM = ".file-list-v2-item, .file-item"


def _bili_dialogs(page) -> None:
    """Close the "notify me when the upload is done" pop-up (with its ×, not 知道了) that covers the form."""
    for h in page.locator(".bcc-dialog").element_handles():
        try:
            if h.is_visible() and "开启后视频上传完成第一时间通知" in h.inner_text():
                x = h.query_selector(".bcc-dialog__close")
                if x:
                    x.click()
                    page.wait_for_timeout(500)
        except Exception:  # noqa: BLE001
            pass


def _bili_video(f: Form, path: Path) -> None:
    page = f.page
    try:
        with page.expect_file_chooser(timeout=15000) as fc:
            click(page.locator(".upload-area"))
        fc.value.set_files(str(path))
    except Exception:  # noqa: BLE001 - no chooser: set the file on the input
        page.locator("input[type=file][accept*='.mp4'], input[type=file][accept*='video']").first.set_input_files(str(path))
    page.locator(BILI_TITLE).first.wait_for(state="visible", timeout=60000)
    page.wait_for_timeout(1500)          # the page puts the file name in the title first
    _bili_dialogs(page)


def _bili_title(f: Form, title: str) -> None:
    box = f.page.locator(BILI_TITLE).first
    box.fill(title)
    if box.input_value() != title:
        raise RuntimeError("the title reads back differently")


def _bili_tags(f: Form, tags: list[str]) -> None:
    page = f.page
    _bili_dialogs(page)
    inp = page.locator(BILI_TAG_INPUT).first
    inp.wait_for(state="visible", timeout=8000)
    for _ in range(25):                  # Bilibili adds suggested tags: remove the ones not ours
        have = [t.strip() for t in page.locator(BILI_TAG).all_inner_texts()]
        extra = [i for i, t in enumerate(have) if t not in tags]
        if not extra:
            break
        page.locator(BILI_TAG + " svg.close").nth(extra[0]).click()
        page.wait_for_timeout(300)
    for t in tags:
        if t in [x.strip() for x in page.locator(BILI_TAG).all_inner_texts()]:
            continue
        inp.fill(t)
        inp.press("Enter")
        page.wait_for_timeout(500)
    got = [x.strip() for x in page.locator(BILI_TAG).all_inner_texts()]
    lost = [t for t in tags if t not in got]
    if lost:                             # refused without a word (e.g. a tag Bilibili doesn't allow)
        f.note("tagsRefused", tags="、".join(lost))


def _bili_desc(f: Form, desc: str) -> None:
    page = f.page
    ed = page.locator(".desc-container .ql-editor").first
    ed.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    type_lines(page, desc)


def _bili_ai(f: Form) -> None:
    page = f.page
    click(page.locator(".creation-statement-container .bcc-select .bcc-select-input-wrap"))
    opts = page.locator(".creation-statement-container li.bcc-option")
    opts.first.wait_for(state="visible", timeout=5000)
    texts = opts.all_inner_texts()
    i = next((i for i, t in enumerate(texts) if re.search(r"AI|人工智能", t)), None)
    if i is None:
        page.keyboard.press("Escape")
        raise RuntimeError("no AI option in: " + " / ".join(t.strip() for t in texts)[:150])
    click(opts.nth(i))


def _exact(s: str) -> re.Pattern:
    return re.compile(rf"^\s*{re.escape(s)}\s*$")


def _bili_schedule(f: Form, when: datetime) -> None:
    """Turn on 定时发布 and pick the date and time in its pickers (Beijing time, which the picker shows)."""
    page = f.page
    bj = when.astimezone(BEIJING)
    date, hm = bj.strftime("%Y-%m-%d"), bj.strftime("%H:%M")
    box = page.locator(".time-container").filter(visible=True).first
    box.wait_for(state="visible", timeout=8000)
    sw = box.locator(".switch-container").first
    if "switch-container-active" not in (sw.get_attribute("class") or ""):
        click(sw)
    tz = box.locator(".time-picker .bcc-select-input-inner").first
    tz.wait_for(state="visible", timeout=5000)
    if not (tz.input_value() or "").startswith("(UTC+08:00)"):
        raise RuntimeError(f"the picker's time zone is {tz.input_value()!r}, not Beijing time")

    def shown():
        return [t.strip() for t in box.locator(".time-picker .date-show").all_inner_texts()]

    if shown()[:1] != [date]:
        click(box.locator(".time-picker .date-picker-date"))
        title = box.locator(".time-picker .date-picker-nav-title").first
        title.wait_for(state="visible", timeout=5000)
        want = (bj.year, bj.month)
        for _ in range(3):
            m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", title.inner_text() or "")
            cur = (int(m.group(1)), int(m.group(2))) if m else None
            if cur == want:
                break
            click(box.locator(".time-picker .next-btn-month" if cur is None or cur < want else ".time-picker .prev-btn-month"))
            page.wait_for_timeout(300)
        day = box.locator(".time-picker .date-wrp .date-item, .time-picker .date-wrp .date-item-selected").filter(
            has_text=_exact(str(bj.day)))
        if day.count() != 1:
            raise RuntimeError(f"{date} can't be chosen")
        click(day)
        page.wait_for_timeout(500)
        if box.locator(".time-picker .date-picker-container").filter(visible=True).count():
            click(box.locator(".time-picker .date-picker-date"))
    if shown()[1:2] != [hm]:
        click(box.locator(".time-picker .date-picker-timer"))
        cols = box.locator(".time-picker .time-picker-panel-select-wrp")
        cols.first.wait_for(state="visible", timeout=5000)
        for i, v in enumerate(hm.split(":")):      # hour first: which minutes can be chosen depends on it
            it = cols.nth(i).locator(".time-picker-panel-select-item").filter(has_text=_exact(v))
            if it.count() != 1 or "disabled" in (it.first.get_attribute("class") or ""):
                raise RuntimeError(f"{'hour' if i == 0 else 'minute'} {v} can't be chosen")
            click(it)
            page.wait_for_timeout(300)
        if box.locator(".time-picker .time-picker-container").filter(visible=True).count():
            click(box.locator(".time-picker .date-picker-timer"))
    if shown()[:2] != [date, hm]:
        raise RuntimeError(f"the picker shows {' '.join(shown())}")


_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def _bili_uploaded(f: Form) -> None:
    """Wait until the upload item says it's done (the cover can only be set after that)."""
    start = time.time()
    while time.time() - start < UPLOAD_WAIT:
        _cancelled(f.job)
        page = f.alive()
        text = re.sub(r"\s+", " ", " | ".join(page.locator(BILI_ITEM).all_inner_texts())).strip()
        if re.search(r"失败|错误", text):
            raise RuntimeError("upload failed: " + text[:120])
        if not text and time.time() - start > 60:
            raise RuntimeError("no upload item on the page")
        busy = re.search(r"上传中|处理中|转码中", text) or any(float(p) < 100 for p in _PCT.findall(text))
        if text and not busy and re.search(r"上传完成|已完成|处理完成|100(?:\.0+)?%", text):
            return
        pct = _PCT.findall(text)
        say(f.job, "autopub.uploading", pct=(pct[-1] + "%") if pct else "")
        if pct:
            f.job["progress"] = 0.5 + 0.35 * min(100.0, float(pct[-1])) / 100
        _sleep(page, 3000)
    raise RuntimeError("the upload didn't finish in time")


def _bili_cover(f: Form, c43: Path | None, c169: Path | None) -> None:
    page = f.page
    slot = page.locator(".cover-module-main .cover-slot .cover-img, .cover-module-main .cover-slot .cover-empty").first
    slot.wait_for(state="visible", timeout=10000)
    for _ in range(40):                  # greyed out while Bilibili is still processing the video
        if not page.locator(".cover-module-main .cover-slot-disabled, .cover-module-main .cover-empty-disabled").count():
            break
        _sleep(page, 3000)
    click(slot)
    dlg = page.locator(".bcc-dialog").filter(has_text="封面制作").filter(visible=True).first
    try:
        dlg.wait_for(state="visible", timeout=10000)
        for label, path in (("首页推荐封面（4:3）", c43), ("个人空间封面（16:9）", c169)):
            if not path:
                continue
            s = dlg.get_by_text(label, exact=True)
            if not s.count():
                raise RuntimeError(f"no {label} in the cover window")
            click(s)
            page.wait_for_timeout(500)
            dlg.locator("input[type=file][accept*=image]").first.set_input_files(str(path))
            page.wait_for_timeout(2500)
        click(dlg.locator(".cover-editor-content .cover-editor-button .button.submit").filter(has_text=_exact("完成")))
        page.wait_for_timeout(1500)
        if dlg.is_visible():
            raise RuntimeError("the cover window is still open after 完成")
    except Exception:
        try:                             # close it so it doesn't cover the rest of the page
            x = dlg.locator(".bcc-dialog__close").first
            if x.is_visible():
                x.click()
        except Exception:  # noqa: BLE001
            pass
        raise


def fill_bili(f: Form, d: dict) -> None:
    page = f.page
    page.goto(SITES["bili"]["upload"], wait_until="domcontentloaded", timeout=60000)
    _settle(page)
    if "passport" in page.url or "/login" in page.url:
        raise AppError("autopub.notSignedIn")
    _step(f.job, "video")
    try:
        _bili_video(f, d["video"])
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001 - without the video there is nothing to fill
        f.alive()
        raise AppError("autopub.videoFailed", msg=_short(e)) from None
    f.filled.append("video")
    f.run("title", _bili_title, d["title"], progress=0.15)
    if d["tags"]:
        f.run("tags", _bili_tags, d["tags"], progress=0.2)
    if d["desc"]:
        f.run("desc", _bili_desc, d["desc"], progress=0.25)
    if d["ai"]:
        f.run("ai", _bili_ai, progress=0.3)
    if d["when"]:
        f.run("schedule", _bili_schedule, d["when"], progress=0.35)
    uploaded = f.run("upload", _bili_uploaded, progress=0.5)
    if d["cover"]:
        if uploaded:
            f.run("cover", _bili_cover, d["cover"].get("4x3"), d["cover"].get("16x9"), progress=0.9)
            if d["cover"].get("4x3") == d["cover"].get("16x9"):
                f.note("cover43From169")
        else:
            f.skipped.append({"step": "cover", "why": "the upload isn't finished"})
    page = f.alive()                     # the page may rewrite the title or add tags after the upload: check again
    try:
        if page.locator(BILI_TITLE).first.input_value() != d["title"]:
            page.locator(BILI_TITLE).first.fill(d["title"])
        if d["tags"] and "tags" in f.filled:
            _bili_tags(f, d["tags"])
        page.locator(".submit-container").first.scroll_into_view_if_needed(timeout=3000)
    except Exception:  # noqa: BLE001
        pass


def _bili_posted(page) -> bool:
    return bool(re.search(r"稿件投递成功|投稿成功", page.evaluate("() => document.body ? document.body.innerText : ''")))


# --- Xiaohongshu -----------------------------------------------------------
XHS_TITLE = 'input[placeholder*="填写标题"]'
XHS_EDITOR = 'p[data-placeholder*="输入正文描述"], div.ql-editor, div.tiptap.ProseMirror, [contenteditable="true"]'


def _body(page) -> str:
    return page.evaluate("() => document.body ? document.body.innerText : ''") or ""


def _xhs_video(f: Form, path: Path) -> None:
    page = f.page
    page.locator("div[class^='upload-content'] input.upload-input, input.upload-input, "
                 "input[type=file][accept*='video'], input[type=file][accept*='.mp4']").first.set_input_files(str(path))
    page.locator(XHS_TITLE).first.wait_for(state="visible", timeout=120000)
    page.wait_for_timeout(1000)


def _xhs_title(f: Form, title: str) -> None:
    box = f.page.locator(XHS_TITLE).first
    box.fill(title)
    if box.input_value() != title:
        raise RuntimeError("the title reads back differently")


def _xhs_focus(page) -> None:
    """Put the caret in the post editor: click the first candidate that shows (an empty placeholder line has no
    height); if none shows, focus the editor directly."""
    vis = page.locator(XHS_EDITOR).filter(visible=True)
    try:
        vis.first.wait_for(state="visible", timeout=8000)
        vis.first.click()
        return
    except Exception:  # noqa: BLE001
        pass
    ed = page.locator('[contenteditable="true"]').first
    ed.wait_for(state="attached", timeout=5000)
    ed.evaluate("e => e.focus()")


def _xhs_desc(f: Form, desc: str) -> None:
    page = f.page
    _xhs_focus(page)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    type_lines(page, desc)


def _xhs_topics(f: Form, tags: list[str]) -> None:
    """Each topic: type #topic at the end of the post and pick the site's first suggestion, so it becomes a real
    topic; a topic with no suggestion is taken out again."""
    page = f.page
    _xhs_focus(page)
    page.keyboard.press("Control+End")
    page.keyboard.press("Enter")
    lost = []
    for t in tags:
        page.keyboard.type("#" + t, delay=30)
        item = page.locator("#creator-editor-topic-container .item").first
        try:
            item.wait_for(state="visible", timeout=5000)
            click(item)
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001 - no suggestion: remove what was typed
            for _ in range(len(t) + 1):
                page.keyboard.press("Backspace")
            lost.append(t)
    if lost:
        f.note("topicsLost", tags="、".join(lost))
    if len(lost) == len(tags):
        raise RuntimeError("no topic was taken")


def _xhs_ai(f: Form) -> None:
    page = f.page
    click(page.get_by_text("添加内容类型声明", exact=False))
    page.wait_for_timeout(1200)
    opt = page.get_by_text(re.compile(r"AI")).filter(visible=True)
    if not opt.count():
        page.keyboard.press("Escape")
        raise RuntimeError("no AI option in the declaration list")
    click(opt.last)
    page.wait_for_timeout(800)


def _xhs_schedule(f: Form, when: datetime) -> None:
    page = f.page
    value = when.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")
    card = page.locator(".custom-switch-card").filter(has_text="定时发布").first
    card.wait_for(state="visible", timeout=8000)
    inp = page.locator(".d-datepicker-input-filter input.d-text").first
    if not inp.is_visible():
        click(card.locator(".d-switch"))
        page.wait_for_timeout(1000)
    inp.wait_for(state="visible", timeout=5000)
    inp.fill(value)
    page.keyboard.press("Tab")
    page.wait_for_timeout(800)
    if inp.input_value().strip() != value:
        raise RuntimeError(f"the time box shows {inp.input_value()!r}")


def _xhs_uploaded(f: Form) -> None:
    start = time.time()
    while time.time() - start < UPLOAD_WAIT:
        _cancelled(f.job)
        page = f.alive()
        text = _body(page)
        if "上传失败" in text:
            raise RuntimeError("upload failed")
        if any(k in text for k in ("上传成功", "重新上传", "替换视频")):
            return
        m = re.search(r"上传中[^\d%]{0,12}(\d{1,3}(?:\.\d+)?)\s*%", text) or _PCT.search(text)
        say(f.job, "autopub.uploading", pct=(m.group(1) + "%") if m else "")
        if m:
            f.job["progress"] = 0.5 + 0.35 * min(100.0, float(m.group(1))) / 100
        _sleep(page, 3000)
    raise RuntimeError("the upload didn't finish in time")


def _xhs_cover(f: Form, path: Path) -> None:
    page = f.page
    up = page.locator("div.upload-cover").first
    if not up.count():
        up = page.locator("div.cover-plugin-preview div.default.pointer").first
    click(up)
    try:
        tab = page.get_by_text("上传封面", exact=True).first
        tab.wait_for(state="visible", timeout=10000)
        click(tab)
        page.wait_for_timeout(1500)
        inp = page.locator('div.upload-wrapper input[type="file"][accept*="image"]')
        (inp.first if inp.count() else page.locator('input[type="file"][accept*="image"]').last).set_input_files(str(path))
        page.wait_for_timeout(4000)
        ok = page.locator("div.d-modal-footer").get_by_text("确定", exact=True)
        click(ok if ok.count() else page.get_by_role("button", name="确定"))
        page.locator("div.d-modal").first.wait_for(state="hidden", timeout=15000)
    except Exception:
        page.keyboard.press("Escape")
        raise


def fill_xhs(f: Form, d: dict) -> None:
    page = f.page
    page.goto(SITES["xhs"]["upload"], wait_until="domcontentloaded", timeout=60000)
    _settle(page, 3000)
    if "/login" in page.url:
        raise AppError("autopub.notSignedIn")
    _step(f.job, "video")
    try:
        _xhs_video(f, d["video"])
    except AppError:
        raise
    except Exception as e:  # noqa: BLE001
        f.alive()
        raise AppError("autopub.videoFailed", msg=_short(e)) from None
    f.filled.append("video")
    f.run("title", _xhs_title, d["title"], progress=0.15)
    if d["desc"]:
        f.run("desc", _xhs_desc, d["desc"], progress=0.2)
    if d["tags"]:
        f.run("tags", _xhs_topics, d["tags"], progress=0.25)
    if d["ai"]:
        f.run("ai", _xhs_ai, progress=0.3)
    if d["when"]:
        f.run("schedule", _xhs_schedule, d["when"], progress=0.35)
    uploaded = f.run("upload", _xhs_uploaded, progress=0.5)
    if d["cover"].get("xhs"):
        if uploaded:
            f.run("cover", _xhs_cover, d["cover"]["xhs"], progress=0.9)
        else:
            f.skipped.append({"step": "cover", "why": "the upload isn't finished"})
    try:
        page = f.alive()
        if page.locator(XHS_TITLE).first.input_value() != d["title"]:
            page.locator(XHS_TITLE).first.fill(d["title"])
    except Exception:  # noqa: BLE001
        pass


def _xhs_posted(page) -> bool:
    return "/publish/success" in page.url or "发布成功" in _body(page)


# --- Fill, then wait for the user ------------------------------------------
FILL = {"bili": fill_bili, "xhs": fill_xhs}
POSTED = {"bili": _bili_posted, "xhs": _xhs_posted}


def _wait_posted(job: dict, ctx, page, platform: str) -> str:
    """posted | closed | cancelled | timeout. Looks at every open tab, once a second."""
    end = time.time() + POST_WAIT
    while time.time() < end:
        if job.get("cancel"):
            return "cancelled"
        page = _page(ctx, page)
        if page is None:
            return "closed"
        try:
            if any(POSTED[platform](p) for p in ctx.pages if not p.is_closed()):
                say(job, "autopub.posted")
                _sleep(page, 6000)
                return "posted"
        except Exception:  # noqa: BLE001 - navigating
            pass
        _sleep(page, 1000)
    return "timeout"


def _record(job: dict, pid: str, platform: str, opts: dict) -> dict:
    return {"id": job["id"], "platform": platform, "time": time.time(), "file": str(opts.get("video") or ""),
            "title": "", "status": "failed", "schedule": str(opts.get("schedule") or "")}


def _ended(job: dict, rec: dict, e: Exception) -> None:
    rec["status"] = "cancelled" if isinstance(e, AppError) and e.key == "autopub.cancelled" else "failed"
    rec["error"] = e.text(job["lang"]) if isinstance(e, AppError) else _short(e)


def task_fill(job: dict, pid: str, platform: str, opts: dict) -> None:
    rec = _record(job, pid, platform, opts)
    try:
        d = content(pid, platform, opts)
        rec["title"] = d["title"]
        with _playwright() as pw:
            ctx = _launch(pw, platform)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                f = Form(job, ctx, page)
                job["progress"] = 0.05
                try:
                    FILL[platform](f, d)
                finally:
                    rec.update(filled=f.filled, skipped=f.skipped, notes=f.notes)
                    job["result"] = {"filled": f.filled, "skipped": f.skipped, "notes": f.notes}
                job["progress"], job["result"]["ready"] = 0.95, True
                say(job, "autopub.ready")
                rec["status"] = "filled"
                _add_record(pid, rec)
                status = _wait_posted(job, ctx, f.page, platform)
                rec["status"] = status if status != "timeout" else "filled"
                job["result"]["status"] = rec["status"]
                say(job, {"posted": "autopub.posted", "closed": "autopub.closed", "cancelled": "autopub.cancelledMsg",
                          "timeout": "autopub.timeout"}[status])
            finally:
                _close(ctx)
    except Exception as e:
        _ended(job, rec, e)
        raise
    finally:
        rec["end"] = time.time()
        _add_record(pid, rec)
        release(platform, job["id"])


def task_youtube(job: dict, pid: str, opts: dict) -> None:
    rec = _record(job, pid, "yt", opts)
    try:
        body, notes = YT.build_body(PB.load(pid)["yt"], opts)
        video = _video(pid, opts.get("video"))
        rec.update(title=body["snippet"]["title"], privacy=body["status"]["privacyStatus"],
                   schedule=body["status"].get("publishAt", ""))
        size = video.stat().st_size
        say(job, "autopub.ytUploading", done="0", size=f"{size / 1e6:.0f}")

        def progress(done: int, total: int) -> None:
            job["progress"] = 0.95 * done / max(1, total)
            say(job, "autopub.ytUploading", done=f"{done / 1e6:.0f}", size=f"{total / 1e6:.0f}")

        v = YT.upload(job, body, video, progress)
        vid = str(v.get("id") or "")
        rec.update(status="uploaded", video_id=vid, url=f"https://youtu.be/{vid}" if vid else "")
        covers = _cover_files(pid)
        cover = covers["16x9"] or covers["4x3"] if opts.get("cover") != "none" else None
        thumb = None
        if cover and vid:
            say(job, "autopub.ytThumb")
            thumb = YT.set_thumbnail(vid, cover)
            if thumb:
                rec["thumb_error"] = thumb
        rec["notes"] = [{"key": n} for n in notes]
        job["result"] = {"status": "uploaded", "url": rec["url"], "notes": rec["notes"], "thumb_error": thumb,
                         "privacy": rec["privacy"], "schedule": rec["schedule"]}
        say(job, "autopub.ytDone")
    except Exception as e:
        _ended(job, rec, e)
        raise
    finally:
        rec["end"] = time.time()
        _add_record(pid, rec)
        release("yt", job["id"])
