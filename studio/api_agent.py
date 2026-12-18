"""Bridge for AI agents (mcp_server.py): an agent's edit is carried out by the page that has the app open.

The page does it with the same functions as its buttons (web/agent.js), so the edit shows at once, is saved as usual
and is one step in the undo history. The cut logic (pauses, seams, the final cut ranges) lives in the page, so the
page is where edits have to happen; reading (projects, transcript, a frame) needs no page and goes to the other routes.

    mcp_server.py --POST /api/agent/call-->  here  <--GET /api/agent/next (long poll)--  page (web/agent.js)
                  <------- the result -----        ---POST /api/agent/done/{id}------>

One page at a time: whichever open page asks first takes the request.
"""
from __future__ import annotations

import asyncio
import itertools
import time

from fastapi import APIRouter, Request

from .i18n import AppError

router = APIRouter()

POLL_WAIT = 20      # seconds a page's /next waits for a request before answering "nothing"
CALL_WAIT = 90      # seconds /call waits for the page to finish (an edit takes well under a second)
_STATE: dict = {"queue": None, "polling": 0, "seen": 0.0}
_WAITING: dict[str, asyncio.Future] = {}
_IDS = itertools.count(1)


def _queue() -> asyncio.Queue:
    if _STATE["queue"] is None:   # made on first use, inside the server's event loop
        _STATE["queue"] = asyncio.Queue()
    return _STATE["queue"]


def page_connected() -> bool:
    """A page is waiting for requests now, or asked within the last few seconds (between two polls)."""
    return _STATE["polling"] > 0 or time.time() - _STATE["seen"] < 5


@router.get("/api/agent/next")
async def agent_next(request: Request):
    """The page asks for the next request; answers {"cmd": null} after POLL_WAIT seconds with none.
    Waits in short steps so a page that went away (reloaded, closed) stops taking requests: one it took anyway
    goes back in the queue for the next page."""
    _STATE["polling"] += 1
    end = time.time() + POLL_WAIT
    cmd = None
    try:
        while cmd is None and time.time() < end:
            if await request.is_disconnected():
                break
            try:
                cmd = await asyncio.wait_for(_queue().get(), timeout=1)
            except asyncio.TimeoutError:
                continue
            if cmd["id"] not in _WAITING:   # its caller gave up waiting: don't carry it out late
                cmd = None
            elif await request.is_disconnected():
                await _queue().put(cmd)
                cmd = None
                break
    finally:
        _STATE["polling"] -= 1
        _STATE["seen"] = time.time()
    return {"cmd": cmd}


@router.post("/api/agent/call")
async def agent_call(request: Request):
    """{tool, args} -> the page's answer: {ok: true, result} or {ok: false, error}."""
    body = await request.json()
    if not page_connected():
        raise AppError("agent.noPage", status=409)
    cid = str(next(_IDS))
    fut = asyncio.get_running_loop().create_future()
    _WAITING[cid] = fut
    await _queue().put({"id": cid, "tool": str(body.get("tool") or ""), "args": body.get("args") or {}})
    try:
        return await asyncio.wait_for(fut, timeout=CALL_WAIT)
    except asyncio.TimeoutError:
        raise AppError("agent.timeout", status=504) from None
    finally:
        _WAITING.pop(cid, None)


@router.post("/api/agent/done/{cid}")
async def agent_done(cid: str, request: Request):
    body = await request.json()
    fut = _WAITING.get(cid)
    if fut and not fut.done():
        fut.set_result({"ok": bool(body.get("ok")), "result": body.get("result"), "error": body.get("error")})
    return {"ok": True}


@router.get("/api/agent/status")
def agent_status():
    return {"page": page_connected()}
