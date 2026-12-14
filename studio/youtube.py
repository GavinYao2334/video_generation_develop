"""YouTube upload through the official YouTube Data API v3 (videos.insert, thumbnails.set), with the user's own OAuth
client. Plain HTTP with requests (it picks up the system proxy, which Google needs from mainland China).

Setup, once, by the user (see the README): a Google Cloud project with "YouTube Data API v3" enabled, an OAuth consent
screen (External, publishing status "In production": in "Testing" Google stops refresh tokens after 7 days), and an
OAuth client of type "Desktop app". Its JSON file is chosen in the app and kept as workspace/publish/yt_client.json.

Sign-in: the user's browser opens Google's consent page; Google sends the code back to
http://127.0.0.1:<port>/api/autopub/yt/callback (desktop clients accept any loopback port), checked with a state value
and PKCE; the refresh token is kept as workspace/publish/yt_token.json. Both files are credentials: they stay on this
computer (workspace/ is not committed), are never printed, and are only sent to Google.

Upload: resumable, in 8 MiB pieces (progress, can be cancelled, retries after network errors), then the custom
thumbnail (needs a phone-verified channel; a failure there is reported, not fatal). Metadata: the title ("English |
中文", or one language), the description (English first, then Chinese), the other language's title and description as
a version of their own, tags (500 characters as YouTube counts them), category, privacy or a scheduled time (private
until then), not made for kids, and the "altered or synthetic content" flag. Uploads count against the project's
daily API quota.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import requests

from .config import WORKSPACE
from .i18n import AppError
from .publish import joined_title

HTTP = requests                       # replaced in tests
DIR = WORKSPACE / "publish"
CLIENT_FILE = DIR / "yt_client.json"
TOKEN_FILE = DIR / "yt_token.json"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
CALLBACK = "/api/autopub/yt/callback"

CHUNK = 8 * 1024 * 1024               # a multiple of 256 KiB, as resumable uploads require
TITLE_MAX = 100                       # characters
DESC_MAX = 5000                       # bytes (UTF-8)
TAGS_MAX = 500                        # characters, as YouTube counts them
THUMB_MAX = 2 * 1024 * 1024           # bytes
TIMEOUT = (15, 120)                   # connect, read
CATEGORIES = ("22", "19", "24", "27", "26", "10", "15", "17", "20", "28", "1", "2", "23", "25")
PRIVACY = ("public", "unlisted", "private")

_LOCK = threading.Lock()
_PENDING: dict[str, dict] = {}        # state -> {verifier, redirect, time}


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def _read(f: Path) -> dict:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(f: Path, d: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _client() -> dict:
    c = _read(CLIENT_FILE).get("installed") or {}
    if not c.get("client_id") or not c.get("client_secret"):
        raise AppError("yt.noClient")
    return c


def save_client(raw: bytes) -> dict:
    """The OAuth client JSON downloaded from Google Cloud (type "Desktop app"). Only what sign-in needs is kept."""
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise AppError("yt.badClient") from None
    if not isinstance(d, dict):
        raise AppError("yt.badClient")
    if "web" in d and "installed" not in d:
        raise AppError("yt.webClient")
    c = d.get("installed")
    if not isinstance(c, dict) or not str(c.get("client_id", "")).endswith(".apps.googleusercontent.com") \
            or not c.get("client_secret"):
        raise AppError("yt.badClient")
    keep = {k: str(c[k]) for k in ("client_id", "client_secret", "project_id") if c.get(k)}
    _write(CLIENT_FILE, {"installed": keep})
    if TOKEN_FILE.exists() and _read(TOKEN_FILE).get("client_id") != keep["client_id"]:
        TOKEN_FILE.unlink()              # a token belongs to the client that made it
    return status()


def status() -> dict:
    """What the page shows: is there a client file, a sign-in, and which channel (no secrets)."""
    c = _read(CLIENT_FILE).get("installed") or {}
    tok = _read(TOKEN_FILE)
    return {"client": bool(c.get("client_id")), "project": c.get("project_id") or "",
            "ok": bool(tok.get("refresh_token")), "name": (tok.get("channel") or {}).get("title") or "",
            "checked": tok.get("checked") or 0, "expired": bool(tok.get("expired"))}


# ---------------------------------------------------------------------------
# Sign-in (OAuth 2.0 for desktop apps: loopback redirect, state, PKCE)
# ---------------------------------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def auth_url(base: str) -> str:
    """Google's consent page for this client. base: how the browser reaches this app (http://127.0.0.1:8765)."""
    c = _client()
    redirect = base.rstrip("/") + CALLBACK
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
    with _LOCK:
        now = time.time()
        for k in [k for k, v in _PENDING.items() if now - v["time"] > 900]:
            del _PENDING[k]
        _PENDING[state] = {"verifier": verifier, "redirect": redirect, "time": now}
    q = {"client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
         "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state,
         "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def finish_auth(state: str, code: str) -> dict:
    """Google sent the user back with a code: swap it for tokens, keep the refresh token, look up the channel."""
    with _LOCK:
        p = _PENDING.pop(state, None)
    if not p or time.time() - p["time"] > 900 or not code:
        raise AppError("yt.badState")
    c = _client()
    r = HTTP.post(TOKEN_URL, data={"code": code, "client_id": c["client_id"], "client_secret": c["client_secret"],
                                   "redirect_uri": p["redirect"], "grant_type": "authorization_code",
                                   "code_verifier": p["verifier"]}, timeout=TIMEOUT)
    d = _json(r)
    if r.status_code != 200 or not d.get("refresh_token"):
        raise AppError("yt.authFailed", msg=_reason(d) or str(r.status_code))
    tok = {"client_id": c["client_id"], "refresh_token": d["refresh_token"], "access_token": d.get("access_token", ""),
           "expires_at": time.time() + int(d.get("expires_in") or 0), "scope": d.get("scope", "")}
    _write(TOKEN_FILE, tok)
    try:
        check()
    except AppError:
        pass                              # signed in; the channel name can be looked up later
    return status()


def _token() -> str:
    """A valid access token, refreshed when it is about to run out."""
    tok = _read(TOKEN_FILE)
    if not tok.get("refresh_token"):
        raise AppError("yt.notConnected")
    if tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 120:
        return tok["access_token"]
    c = _client()
    r = HTTP.post(TOKEN_URL, data={"client_id": c["client_id"], "client_secret": c["client_secret"],
                                   "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=TIMEOUT)
    d = _json(r)
    if r.status_code != 200 or not d.get("access_token"):
        if d.get("error") in ("invalid_grant", "unauthorized_client"):
            tok["expired"] = True
            _write(TOKEN_FILE, tok)
            raise AppError("yt.expired")
        raise AppError("yt.apiError", msg=_reason(d) or str(r.status_code))
    tok.update(access_token=d["access_token"], expires_at=time.time() + int(d.get("expires_in") or 3600), expired=False)
    _write(TOKEN_FILE, tok)
    return tok["access_token"]


def check() -> dict:
    """Is the sign-in still good, and which channel: channels.list(mine=true)."""
    r = HTTP.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                 headers={"Authorization": f"Bearer {_token()}"}, timeout=TIMEOUT)
    d = _json(r)
    if r.status_code != 200:
        raise _api_error(r, d)
    items = d.get("items") or []
    tok = _read(TOKEN_FILE)
    tok["channel"] = {"id": items[0]["id"], "title": items[0]["snippet"].get("title", "")} if items else {}
    tok["checked"] = time.time()
    _write(TOKEN_FILE, tok)
    if not items:
        raise AppError("yt.noChannel")
    return status()


def disconnect() -> dict:
    """Sign out: ask Google to revoke the token (best effort), then forget it here."""
    tok = _read(TOKEN_FILE)
    if tok.get("refresh_token"):
        try:
            HTTP.post(REVOKE_URL, data={"token": tok["refresh_token"]}, timeout=TIMEOUT)
        except requests.RequestException:
            pass
    TOKEN_FILE.unlink(missing_ok=True)
    return status()


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
def _json(r) -> dict:
    try:
        d = r.json()
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _reason(d: dict) -> str:
    e = d.get("error")
    if isinstance(e, dict):
        errs = e.get("errors") or [{}]
        return str(errs[0].get("reason") or "") + (": " if errs[0].get("reason") else "") + str(e.get("message") or "")[:300]
    return str(d.get("error_description") or e or "")[:300]


def _api_error(r, d: dict | None = None) -> AppError:
    d = _json(r) if d is None else d
    reason = _reason(d)
    if r.status_code == 401:
        return AppError("yt.expired")
    if any(k in reason for k in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded")):
        return AppError("yt.quota", msg=reason)
    if "youtubeSignupRequired" in reason:
        return AppError("yt.noChannel")
    return AppError("yt.apiError", msg=reason or str(r.status_code))


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------
def _clean(s: str) -> str:
    return str(s or "").replace("<", "‹").replace(">", "›").strip()   # YouTube refuses < and >


def _cut_bytes(s: str, n: int) -> str:
    b = s.encode("utf-8")
    return s if len(b) <= n else b[:n].decode("utf-8", "ignore").rstrip()


def tag_chars(tags: list[str]) -> int:
    """YouTube's count for the 500-character limit: commas between tags, quotes around tags with spaces."""
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1)


def fit_tags(tags: list[str]) -> list[str]:
    out = []
    for t in tags:
        t = _clean(t).replace(",", " ")
        if t and tag_chars(out + [t]) <= TAGS_MAX:
            out.append(t)
    return out


def build_body(yt: dict, opts: dict) -> tuple[dict, list[str]]:
    """videos.insert body from the YouTube version in publish.json and the dialog's choices.
    opts: title_mode (both: "English | 中文" and the description English first, then Chinese | en | zh: one language),
    privacy, category, schedule (ISO time or ""), synthetic. Returns (body, notes).
    The language shown first is the video's default language; the other one goes in as a translation of its own
    (YouTube shows it alone to viewers whose YouTube is in that language)."""
    notes = []
    zh, en = _clean(yt.get("title_zh")), _clean(yt.get("title_en"))
    dzh, den = _clean(yt.get("desc_zh")), _clean(yt.get("desc_en"))
    mode = opts.get("title_mode") if opts.get("title_mode") in ("both", "en", "zh") else "both"
    first_en = bool(en) if mode != "zh" else not zh
    if mode == "both":
        title, desc = joined_title(zh, en), "\n\n".join(x for x in (den, dzh) if x)
    else:
        title, desc = (en or zh, den or dzh) if first_en else (zh or en, dzh or den)
    if len(title) > TITLE_MAX:
        title = (en if first_en else zh)[:TITLE_MAX]
        notes.append("titleShort")
    if not title:
        raise AppError("yt.noTitle")
    if len(desc.encode("utf-8")) > DESC_MAX:
        desc = _cut_bytes(desc, DESC_MAX)
        notes.append("descCut")
    tags = fit_tags(yt.get("tags") or [])
    if len(tags) < len(yt.get("tags") or []):
        notes.append("tagsCut")
    snippet = {"title": title, "description": desc, "tags": tags,
               "categoryId": opts.get("category") if opts.get("category") in CATEGORIES else "22"}
    body = {"snippet": snippet}
    snippet["defaultLanguage"] = "en" if first_en else "zh-CN"
    if first_en and zh:
        body["localizations"] = {"zh-CN": {"title": zh[:TITLE_MAX], "description": _cut_bytes(dzh, DESC_MAX)}}
    elif not first_en and en:
        body["localizations"] = {"en": {"title": en[:TITLE_MAX], "description": _cut_bytes(den, DESC_MAX)}}
    privacy = opts.get("privacy") if opts.get("privacy") in PRIVACY else "private"
    st = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "containsSyntheticMedia": bool(opts.get("synthetic"))}
    when = parse_time(opts.get("schedule"))
    if when:
        if when.timestamp() < time.time() + 15 * 60:
            raise AppError("autopub.scheduleSoon", minutes=15)
        st["privacyStatus"] = "private"            # YouTube makes it public at publishAt
        st["publishAt"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body["status"] = st
    return body, notes


def parse_time(s) -> datetime | None:
    """An ISO time from the page ("2026-12-12T20:00:00+08:00"); None when empty."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        raise AppError("autopub.badTime") from None
    return dt if dt.tzinfo else dt.astimezone()


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------
def _cancelled(job: dict) -> None:
    if job.get("cancel"):
        raise AppError("autopub.cancelled")


def _offset(url: str, size: int) -> tuple[int, dict | None]:
    """Where an interrupted upload got to: (next byte, None), or (size, video) when it had in fact finished."""
    r = HTTP.put(url, data=b"", headers={"Authorization": f"Bearer {_token()}", "Content-Range": f"bytes */{size}"},
                 timeout=TIMEOUT)
    if r.status_code in (200, 201):
        return size, _json(r)
    if r.status_code == 308:
        rng = r.headers.get("Range", "")
        return (int(rng.rsplit("-", 1)[1]) + 1 if rng else 0), None
    raise _api_error(r)


def upload(job: dict, body: dict, video: Path, progress) -> dict:
    """Send the video; returns the video resource. progress(done_bytes, size) is called after each piece."""
    size = video.stat().st_size
    parts = ",".join(k for k in ("snippet", "status", "localizations") if k in body)
    r = HTTP.post(f"{UPLOAD}/videos", params={"uploadType": "resumable", "part": parts},
                  headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json; charset=UTF-8",
                           "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/*"},
                  data=json.dumps(body, ensure_ascii=False).encode("utf-8"), timeout=TIMEOUT)
    if r.status_code != 200 or not r.headers.get("Location"):
        raise _api_error(r)
    url = r.headers["Location"]
    pos, fails = 0, 0
    with open(video, "rb") as f:
        while True:
            _cancelled(job)
            f.seek(pos)
            chunk = f.read(CHUNK)
            res = None
            try:
                res = HTTP.put(url, data=chunk, headers={"Authorization": f"Bearer {_token()}",
                                                         "Content-Range": f"bytes {pos}-{pos + len(chunk) - 1}/{size}"},
                               timeout=(15, 600))
            except requests.RequestException:
                pass
            if res is not None and res.status_code in (200, 201):
                progress(size, size)
                return _json(res)
            if res is not None and res.status_code == 308:
                rng = res.headers.get("Range", "")
                pos, fails = (int(rng.rsplit("-", 1)[1]) + 1 if rng else 0), 0
                progress(pos, size)
                continue
            if res is not None and res.status_code not in (408, 429, 500, 502, 503, 504):
                raise _api_error(res)
            fails += 1
            if fails > 8:
                raise AppError("yt.network")
            for _ in range(min(64, 2 ** fails)):
                _cancelled(job)
                time.sleep(1)
            try:
                pos, done = _offset(url, size)
            except requests.RequestException:
                continue
            if done is not None:
                progress(size, size)
                return done


def thumb_bytes(path: Path) -> tuple[bytes, str]:
    """The cover as YouTube takes it: JPEG or PNG under 2 MB (re-encoded as a 1280x720 JPEG when larger)."""
    raw = path.read_bytes()
    kind = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    if len(raw) <= THUMB_MAX and path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return raw, kind
    from PIL import Image
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    im.thumbnail((1280, 720))
    for q in (92, 85, 75, 65):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=q)
        if b.tell() <= THUMB_MAX:
            return b.getvalue(), "image/jpeg"
    return b.getvalue(), "image/jpeg"


def set_thumbnail(video_id: str, path: Path) -> str | None:
    """None when set; otherwise why not (e.g. the channel isn't verified for custom thumbnails)."""
    data, kind = thumb_bytes(path)
    try:
        r = HTTP.post(f"{UPLOAD}/thumbnails/set", params={"videoId": video_id, "uploadType": "media"},
                      headers={"Authorization": f"Bearer {_token()}", "Content-Type": kind}, data=data, timeout=TIMEOUT)
    except requests.RequestException as e:
        return type(e).__name__
    if r.status_code == 200:
        return None
    return _reason(_json(r)) or str(r.status_code)
