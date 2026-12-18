"""Subtitle Studio as an MCP server: lets an AI agent (Claude Code, Claude Desktop, Cursor...) read and edit projects.

MCP (Model Context Protocol) is a standard way for an AI app to use tools. The AI app starts this file as a child
process and talks to it in JSON-RPC 2.0, one JSON message per line on stdin / stdout:

    initialize   -> which protocol version, what this server offers (tools), its name and a short guide
    tools/list   -> every tool: name, what it does (read by the model), the JSON Schema of its arguments
    tools/call   -> run one tool with arguments, return text (or an image) for the model to read

The AI app shows the tool list to the model. When the model decides to use a tool, the app sends tools/call here,
and the result goes back to the model, which decides what to do next. The model never sees this code, only the
names, descriptions and results.

This server is a thin layer over the app's own web API (it needs the app running, 启动字幕工作台.bat):
  * reading (projects, transcript, a frame, a job) goes straight to the backend;
  * editing goes through the open page (studio/api_agent.py -> web/agent.js), which does it with the same functions
    as its buttons, so the edit shows at once and Ctrl+Z takes it back.

Standard library only, so any Python 3.10+ can run it. stdout carries protocol messages only; logs go to stderr.
Set SUBTITLE_STUDIO_URL to reach the app somewhere other than http://127.0.0.1:8765.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.parse
import urllib.error
import urllib.request

BASE = os.environ.get("SUBTITLE_STUDIO_URL", "http://127.0.0.1:8765").rstrip("/")
SERVER = {"name": "subtitle-studio", "title": "Subtitle Studio", "version": "1.0.0"}
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
FALLBACK = "2025-06-18"   # offered to a client that asks for a version not listed here
MAX_LINES = 300   # transcript lines per call
# Files import_video accepts: videos only, so a model can't be talked into sending other files to the app
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".m4v", ".avi", ".mts", ".m2ts", ".webm", ".wmv", ".flv", ".3gp", ".mpg", ".mpeg", ".ts"}

GUIDE = """Subtitle Studio edits talking-head videos by their transcript. Nothing is ever deleted: cuts are \
ranges skipped on export, and every edit can be restored or undone.
Typical flow: import_video -> transcribe -> get_job until done (or list_projects for an existing project) -> get_transcript (numbered lines with times and a [cut] mark) -> decide what to \
cut -> cut_lines / cut_time_range -> get_editor_state to check the new length -> export_video -> get_job.
Times are seconds in the original video. Line numbers come from get_transcript. Editing tools need the app's \
page open in a browser; they act there, so the person sees each edit and can press Ctrl+Z. Ask before exporting."""


# ----------------------------------------------------------------------------------------------------------------
# Calling the app
# ----------------------------------------------------------------------------------------------------------------
class ToolError(Exception):
    """A problem the model should read (and maybe fix), returned as a tool result with isError."""


def http(method: str, path: str, body: dict | None = None, timeout: float = 120, raw=None, size: int = 0) -> bytes:
    """Call the app. body: sent as JSON; raw: an open file sent as it is (size bytes), for uploads."""
    headers = {"X-Lang": "en"}
    if raw is not None:
        data, headers["Content-Type"], headers["Content-Length"] = raw, "application/octet-stream", str(size)
    else:
        data = json.dumps(body).encode() if body is not None else None
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or e.reason
        except Exception:  # noqa: BLE001
            msg = e.reason
        raise ToolError(f"{msg} (HTTP {e.code})") from None
    except (urllib.error.URLError, OSError):
        raise ToolError(f"Subtitle Studio isn't running at {BASE}. Start it with 启动字幕工作台.bat "
                        "(or `python app.py`), then try again.") from None


def get_json(path: str):
    return json.loads(http("GET", path))


def page(tool: str, args: dict):
    """Have the open page carry out an edit (studio/api_agent.py)."""
    r = json.loads(http("POST", "/api/agent/call", {"tool": tool, "args": args}))
    if not r.get("ok"):
        raise ToolError(r.get("error") or "the page couldn't do this")
    return r.get("result")


def merged(ranges) -> list[list[float]]:
    out: list[list[float]] = []
    for a, b in sorted([float(a), float(b)] for a, b in ranges or [] if float(b) > float(a)):
        if out and a <= out[-1][1] + 1e-3:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def overlap(ranges, a: float, b: float) -> float:
    return sum(max(0.0, min(e, b) - max(s, a)) for s, e in ranges)


# ----------------------------------------------------------------------------------------------------------------
# Tools. Each: what the model reads (description, input schema) and the function that runs it.
# ----------------------------------------------------------------------------------------------------------------
def t_list_projects(_args):
    rows = get_json("/api/projects")
    if not rows:
        return "No projects yet."
    return "\n".join(f"{p['id']}  {p['duration']:.1f}s  {p['cues']} lines  {p['name']}" for p in rows)


def t_get_transcript(args):
    pid = args["project_id"]
    p = get_json(f"/api/projects/{pid}")
    cues = sorted(p.get("cues") or [], key=lambda c: c["start"])
    edit = p.get("edit") or {}
    cuts = merged(edit.get("cuts"))
    dur = float(p["meta"]["duration"])
    removed = sum(b - a for a, b in edit.get("removed") or [])
    first = max(0, int(args.get("start_line", 0)))
    last = min(len(cues), first + MAX_LINES)
    head = [f"{p['name']}: {dur:.1f}s, {len(cues)} lines; after cuts {dur - removed:.1f}s; "
            f"pause removal {'on' if (edit.get('pause') or {}).get('on') else 'off'}.",
            "line  start-end (s)  text   ([cut] = already cut; | English)"]
    rows = []
    for i in range(first, last):
        c = cues[i]
        a, b = float(c["start"]), float(c["end"])
        mark = " [cut]" if b > a and overlap(cuts, a, b) >= (b - a) * 0.5 else ""
        en = f" | {c['en']}" if c.get("en") else ""
        rows.append(f"{i:>4}  {a:.2f}-{b:.2f}{mark}  {c['text']}{en}")
    tail = [f"... {len(cues) - last} more lines: call again with start_line={last}"] if last < len(cues) else []
    return "\n".join(head + rows + tail)


def t_get_frame(args):
    pid, t = args["project_id"], float(args["time"])
    jpg = http("POST", f"/api/projects/{pid}/frame", {"t": t, "small": True,
                                                       **({} if args.get("subtitles", True) else {"cues": []})})
    return [{"type": "image", "data": base64.b64encode(jpg).decode(), "mimeType": "image/jpeg"},
            {"type": "text", "text": f"Frame at {t:.2f}s of the original video."}]


def t_import_video(args):
    path = os.path.abspath(os.path.expanduser(str(args["path"]).strip().strip('"')))
    ext = os.path.splitext(path)[1].lower()
    if ext not in VIDEO_EXT:
        raise ToolError(f"Not a video file ({ext or 'no extension'}). Accepted: {', '.join(sorted(VIDEO_EXT))}")
    if not os.path.isfile(path):
        raise ToolError(f"File not found: {path}")
    size = os.path.getsize(path)
    name = os.path.basename(path)
    with open(path, "rb") as f:   # the app keeps its own copy; the original file is never changed
        r = json.loads(http("POST", f"/api/upload?name={urllib.parse.quote(name)}", raw=f, size=size, timeout=1800))
    p = r["project"]
    out = {"project_id": p["id"], "name": p["name"], "duration": round(float(p["meta"]["duration"]), 2),
           "size": f"{p['meta'].get('w')}x{p['meta'].get('h')}",
           "next": "call transcribe with this project_id to generate the subtitles"}
    if r.get("job"):
        out["preview_job_id"] = r["job"]["id"]   # a browser-playable copy is being made in the background
    return json.dumps(out, ensure_ascii=False)


def t_transcribe(args):
    pid = args["project_id"]
    body = {"max_chars": float(args["max_chars"])} if args.get("max_chars") else {}
    job = json.loads(http("POST", f"/api/projects/{pid}/transcribe", body))
    return json.dumps({"job_id": job["id"], "next": "follow it with get_job until status is done, "
                       "then read the subtitles with get_transcript"}, ensure_ascii=False)


def t_get_job(args):
    j = get_json(f"/api/jobs/{args['job_id']}")
    keep = {k: j.get(k) for k in ("kind", "status", "progress", "message", "error") if j.get(k) is not None}
    return json.dumps(keep, ensure_ascii=False)


def via_page(tool):
    return lambda args: json.dumps(page(tool, args), ensure_ascii=False)


PID = {"type": "string", "description": "Project id from list_projects (10 hex characters)."}
LINES = {"type": "array", "items": {"type": "integer", "minimum": 0},
         "description": "Line numbers from get_transcript. Consecutive lines are cut as one block, gaps included."}
READ = {"readOnlyHint": True, "openWorldHint": False}
EDIT = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = [
    ("list_projects", "List the projects (id, length, number of subtitle lines, name), newest first.",
     {}, [], READ, t_list_projects),
    ("import_video", "Import a video file from this computer as a new project (the app keeps its own copy; the "
     "file itself is never changed). Videos only. Then call transcribe.",
     {"path": {"type": "string", "description": "Full path of the video file, e.g. D:\\videos\\today.mp4."}},
     ["path"], {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
     t_import_video),
    ("transcribe", "Generate the subtitles of a project by speech recognition, on this computer (free; about a "
     "tenth of the video's length, plus ~20 s the first time to load the model). Replaces the project's current "
     "subtitles. Returns a job id: follow it with get_job.",
     {"project_id": PID, "max_chars": {"type": "number", "minimum": 4, "maximum": 40,
                                       "description": "Characters per subtitle line (default 14)."}},
     ["project_id"], {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
     t_transcribe),
    ("get_transcript", "The subtitles of a project as numbered lines with start and end times (seconds in the "
     "original video), marking lines already cut. Also gives the length before and after cuts. Long projects come "
     f"in pages of {MAX_LINES} lines.",
     {"project_id": PID, "start_line": {"type": "integer", "minimum": 0, "description": "First line to list."}},
     ["project_id"], READ, t_get_transcript),
    ("get_frame", "Look at one frame of the video (a JPEG, at most 768 px), with the subtitle on screen drawn in "
     "unless subtitles is false. Use it to check what is on screen at a moment.",
     {"project_id": PID, "time": {"type": "number", "minimum": 0, "description": "Seconds in the original video."},
      "subtitles": {"type": "boolean", "description": "Draw the subtitle in (default true)."}},
     ["project_id", "time"], READ, t_get_frame),
    ("get_editor_state", "What the open page shows: the project, number of lines and cut lines, length before and "
     "after cuts, whether pause removal is on, and how many undo steps there are.",
     {}, [], READ, via_page("get_editor_state")),
    ("open_project", "Open a project in the page (and show its Cut tab), so the person can watch the edits.",
     {"project_id": PID}, ["project_id"], EDIT, via_page("open_project")),
    ("cut_lines", "Cut subtitle lines out of the video (flubs, repeats, retakes, filler, off-topic parts). "
     "Nothing is deleted: the lines are skipped on export and can be restored or undone. Returns the new length "
     "and the text of each line changed, to check the right lines were hit.",
     {"project_id": PID, "lines": LINES}, ["project_id", "lines"], EDIT, via_page("cut_lines")),
    ("restore_lines", "Put cut lines back.",
     {"project_id": PID, "lines": LINES}, ["project_id", "lines"], EDIT, via_page("restore_lines")),
    ("cut_time_range", "Cut (or with restore=true, put back) any time range, e.g. silence or footage with no "
     "speech, or part of a line.",
     {"project_id": PID, "start": {"type": "number", "minimum": 0, "description": "Seconds, original video."},
      "end": {"type": "number", "minimum": 0, "description": "Seconds, original video."},
      "restore": {"type": "boolean", "description": "Put the range back instead of cutting it."}},
     ["project_id", "start", "end"], EDIT, via_page("cut_time_range")),
    ("set_pause_removal", "Turn automatic pause removal on or off: silences longer than the threshold set in the "
     "app are cut, keeping a little breathing room; very long gaps (probably footage) are kept.",
     {"project_id": PID, "on": {"type": "boolean"}}, ["project_id", "on"], EDIT, via_page("set_pause_removal")),
    ("undo", "Undo the last steps in the page's history (the person's or the agent's), like pressing Ctrl+Z.",
     {"steps": {"type": "integer", "minimum": 1, "maximum": 50, "description": "How many steps (default 1)."}},
     [], {**EDIT, "idempotentHint": False}, via_page("undo")),
    ("seek", "Move the page's player to a moment, to show the person a spot.",
     {"project_id": PID, "time": {"type": "number", "minimum": 0, "description": "Seconds, original video."}},
     ["project_id", "time"], EDIT, via_page("seek")),
    ("export_video", "Export the cut video as an MP4 on this computer (it overwrites the project's previous "
     "export). Ask the person first. Returns a job id: follow it with get_job.",
     {"project_id": PID, "burn_subtitles": {"type": "boolean", "description": "Burn the subtitles into the picture "
                                                                              "(default true)."},
      "quality": {"type": "string", "enum": ["fast", "quality"], "description": "fast: hardware encoding when "
                                                                                  "available; quality: slower CPU encoding."}},
     ["project_id"], {**EDIT, "idempotentHint": False}, via_page("export_video")),
    ("get_job", "Progress of a background job (recognition, an export): status running / done / error, "
     "progress 0-1, message.",
     {"job_id": {"type": "string"}}, ["job_id"], READ, t_get_job),
]
BY_NAME = {t[0]: t for t in TOOLS}


def tool_list() -> list[dict]:
    return [{"name": name, "description": desc,
             "inputSchema": {"type": "object", "properties": props, "required": req, "additionalProperties": False},
             "annotations": ann}
            for name, desc, props, req, ann, _fn in TOOLS]


def call_tool(name: str, args: dict) -> dict:
    if name not in BY_NAME:
        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}
    try:
        out = BY_NAME[name][5](args or {})
    except ToolError as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except (KeyError, TypeError, ValueError) as e:
        return {"content": [{"type": "text", "text": f"Bad arguments: {e!r}"}], "isError": True}
    return {"content": out if isinstance(out, list) else [{"type": "text", "text": out}], "isError": False}


# ----------------------------------------------------------------------------------------------------------------
# JSON-RPC over stdio
# ----------------------------------------------------------------------------------------------------------------
def handle(msg: dict) -> dict | None:
    """One incoming message -> the response (None for notifications, which get no answer)."""
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:   # a notification, e.g. notifications/initialized
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOLS else FALLBACK,
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": SERVER, "instructions": GUIDE}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        result = call_tool(params.get("name", ""), params.get("arguments") or {})
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    print(f"subtitle-studio MCP server, app at {BASE}", file=sys.stderr)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                reply = handle(msg)
            except Exception as e:  # noqa: BLE001  keep serving after a bug in one request
                reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": repr(e)}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
