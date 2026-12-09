/* Seek bar zoom and frame-accurate editing.
   The seek bar, the cut strip under it, the clip seam ticks and the selected range all show one window of the video,
   tl.a..tl.b (source seconds). The wheel over the bar zooms around the mouse; Shift+wheel, a sideways swipe or the
   overview line above the bar pans; while the video plays the window pages along with the playhead.
   Fine edits land on whole frames, rounded the same way as the export (cutting.keep_segments), so the frame you
   pick is the frame that gets cut. */
const tl = { a: 0, b: 0, lastT: -1, busy: false };
const TL_MIN = 1;         // narrowest window, seconds (about 30 frames across the bar)
const TL_STEP = 2;        // zoom factor of the buttons and the + / - keys
const TL_EDGE_PX = 5;     // how close to the end of a red mark the mouse must be to drag it

function tlDur() { return (state.project && state.project.meta.duration) || 0; }
/** Show the whole video (a project was opened) */
function tlReset() { tl.a = 0; tl.b = tlDur(); tl.lastT = -1; }
function tlZoomed() { return tl.b - tl.a < tlDur() - 1e-6; }
/** Place of a time in the window: 0..1 inside it, below 0 / above 1 outside */
function tlPos(t) { return (t - tl.a) / ((tl.b - tl.a) || 1); }
/** left / width style of a span drawn on the bar, clipped to the window; "" when none of it is visible */
function tlSpan(a, b) {
  const x = Math.max(a, tl.a), y = Math.min(b, tl.b);
  if (y < x || (y === x && a !== b)) return "";
  return `left:${(tlPos(x) * 100).toFixed(3)}%;width:${((y - x) / (tl.b - tl.a) * 100).toFixed(3)}%`;
}
/** Time under the mouse, kept inside the window */
function tlTimeAt(clientX) {
  const r = $("#cutStrip").getBoundingClientRect();
  return tl.a + Math.min(1, Math.max(0, (clientX - r.left) / r.width)) * (tl.b - tl.a);
}

// ---------------------------------------------------------------------------
// Frames
// ---------------------------------------------------------------------------
/** Frame rate of the project, or null when unknown (then nothing snaps) */
function projFps() { const f = state.project && state.project.meta.fps; return f > 0 ? f : null; }
/** Number of the frame on screen at time t (only when the frame rate is known) */
function frameAt(t) { return Math.floor(t * projFps() + 1e-4); }
/** Nearest frame boundary */
function frameEdge(t) { const f = projFps(); return f ? Math.round(t * f) / f : t; }
/** One frame back / forward. The time goes to the middle of the frame, so the browser shows exactly that frame. */
function stepFrame(n) {
  video.pause();
  const f = projFps(), end = video.duration || tlDur();
  if (!f) { video.currentTime = Math.min(end, Math.max(0, video.currentTime + n * 0.04)); return; }
  video.currentTime = Math.min(end, (Math.max(0, frameAt(video.currentTime) + n) + 0.5) / f);
}

// ---------------------------------------------------------------------------
// Zoom and pan
// ---------------------------------------------------------------------------
function tlSetView(a, w) {
  const dur = tlDur();
  if (!dur) return;
  w = Math.min(dur, Math.max(Math.min(TL_MIN, dur), w));
  tl.a = Math.min(Math.max(0, a), dur - w);
  tl.b = tl.a + w;
  renderTimeline();
}
/** Zoom by f (below 1 = in), keeping time `at` at the same place on screen */
function tlZoom(f, at) {
  const w = tl.b - tl.a, k = Math.min(1, Math.max(0, tlPos(at))), nw = w * f;
  tlSetView(at - k * nw, nw);
}
/** Buttons and keys zoom around the playhead; when it is outside the window, around the middle */
function tlZoomKey(f) {
  const t = video.currentTime;
  tlZoom(f, t >= tl.a && t <= tl.b ? t : (tl.a + tl.b) / 2);
}
function tlFit() { tlSetView(0, tlDur()); }

/** Keep the playhead in the window when it moves (playback, clicking a line); panning alone never snaps back */
function tlFollow() {
  const t = video.currentTime, first = tl.lastT < 0;   // first look after opening: only note where the playhead is
  if (t === tl.lastT) return;
  tl.lastT = t;
  if (first || !tlZoomed() || tl.busy || seeking || (t >= tl.a && t <= tl.b)) return;
  const w = tl.b - tl.a;
  // Played on past the right edge: turn the page, keeping a sliver of the old window; any other jump: centre on it
  tlSetView(!video.paused && t > tl.b && t - tl.b < w / 2 ? t - w * 0.05 : t - w / 2, w);
}

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------
/** After zooming or panning: everything placed on the bar, and the seek thumb */
function renderTimeline() {
  if (!state.project) return;
  renderBarMarks();
  placeRangeMark();
  updateTransport();   // app.js
}
/** Red cut marks, clip seam ticks, frame ticks, the overview line and the zoom buttons */
function renderBarMarks() {
  $("#cutMarks").innerHTML = state.removed.map(([a, b]) => {
    const s = tlSpan(a, b);
    return s && `<div style="${s}"></div>`;
  }).join("");
  renderSeams();   // app.js
  renderZoomUi();
}
/** The selected range (blue); a side cut off by the window edge is drawn open */
function placeRangeMark() {
  const { a, b } = state.range, mark = $("#rangeMark");
  const x = a ?? b, y = b ?? a, s = x === null ? "" : tlSpan(x, y);
  mark.classList.toggle("hidden", !s);
  if (!s) return;
  mark.style.cssText = s;
  mark.classList.toggle("open-start", a === null || x < tl.a);
  mark.classList.toggle("open-end", b === null || y > tl.b);
}
function renderZoomUi() {
  const dur = tlDur(), w = tl.b - tl.a, f = projFps(), zoomed = tlZoomed();
  const fit = $("#btnZoomFit");
  fit.disabled = !zoomed;
  // Fixed-width label (a changing width would resize the bar under the mouse); the frame count goes in the tooltip
  fit.textContent = zoomed ? tr("zoom.span", { s: w < 10 ? w.toFixed(1) : String(Math.round(w)) }) : tr("zoom.all");
  fit.title = tr("zoom.fit") + (zoomed && f ? tr("zoom.frames", { n: Math.round(w * f) }) : "");
  $("#btnZoomIn").disabled = !dur || w <= Math.min(TL_MIN, dur) + 1e-6;
  $("#btnZoomOut").disabled = !zoomed;
  $("#tlMap").classList.toggle("hidden", !zoomed);
  if (zoomed) $("#tlWin").style.cssText = `left:${(tl.a / dur * 100).toFixed(3)}%;width:${(w / dur * 100).toFixed(3)}%`;
  // Frame ticks on the strip once frames are far enough apart to tell apart
  const strip = $("#cutStrip"), px = f && w ? strip.clientWidth / (w * f) : 0;
  if (px >= 6) {
    strip.style.backgroundImage = "linear-gradient(to right, rgba(255,255,255,.22) 0 1px, transparent 1px)";
    strip.style.backgroundSize = `${px}px 100%`;
    strip.style.backgroundPosition = `${(Math.ceil(tl.a * f - 1e-6) / f - tl.a) / w * strip.clientWidth}px 0`;
  } else strip.style.backgroundImage = "";
}

// ---------------------------------------------------------------------------
// Dragging the end of a red mark
// ---------------------------------------------------------------------------
/** End of a red mark within a few pixels of the mouse: {t, side: "a" (start) / "b" (end), seg} */
function cutEdgeAt(clientX) {
  const r = $("#cutStrip").getBoundingClientRect(), px = r.width / ((tl.b - tl.a) || 1);
  let best = null;
  for (const seg of state.removed) {
    for (const [t, side] of [[seg[0], "a"], [seg[1], "b"]]) {
      if (t < tl.a || t > tl.b) continue;
      const d = Math.abs(r.left + (t - tl.a) * px - clientX);
      if (d <= TL_EDGE_PX && (!best || d < best.d)) best = { d, t, side, seg: [...seg] };
    }
  }
  return best;
}
/** Before the first move: make the grabbed mark an ordinary cut of exactly what is shown, and switch off the pause
 *  removal inside it (pause cuts and the tightened seams after deleted lines), so its ends follow the mouse.
 *  Returns the cuts to start each move from. */
function bakeCutPiece(seg) {
  const P = state.edit.pause;
  for (const p of state.pauses) if (p.on && p.range[1] > seg[0] - 1e-3 && p.range[0] < seg[1] + 1e-3) P.override[p.key] = false;
  return mergeRanges([...state.edit.cuts, seg]);
}
/** Move one end of the grabbed mark to t, starting from the baked cuts; shows the frame next to the cut */
function dragCutEdge(edge, t, base) {
  const f = projFps(), min = f ? 1 / f : 0.04, [a, b] = edge.seg;
  let lo = a, hi = b;
  if (edge.side === "a") {
    lo = t = Math.min(t, b - min);
    state.edit.cuts = mergeRanges(t < a ? [...base, [t, a]] : subtractRange(base, a, t));
    video.currentTime = Math.max(0, t - (f ? 0.5 / f : 0.02));                 // last frame kept before the cut
  } else {
    hi = t = Math.max(t, a + min);
    state.edit.cuts = mergeRanges(t > b ? [...base, [b, t]] : subtractRange(base, t, b));
    video.currentTime = Math.min(video.duration || tlDur(), t + (f ? 0.5 / f : 0.01));  // first frame kept after it
  }
  recomputeEdit();
  // Words kept or dropped by the move can open a new seam over the mark; switch that off too
  const P = state.edit.pause;
  let again = false;
  for (const p of state.pauses) {
    if (p.on && p.range[1] > lo - 1e-3 && p.range[0] < hi + 1e-3) { P.override[p.key] = false; again = true; }
  }
  if (again) recomputeEdit();
  renderBarMarks();
}

// ---------------------------------------------------------------------------
// Mouse, buttons
// ---------------------------------------------------------------------------
$(".seek-wrap").addEventListener("wheel", (e) => {
  if (!state.project || !tlDur()) return;
  e.preventDefault();
  const unit = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
  const dx = (e.shiftKey ? e.deltaX || e.deltaY : e.deltaX) * unit, dy = e.shiftKey ? 0 : e.deltaY * unit;
  const w = tl.b - tl.a;
  if (Math.abs(dx) > Math.abs(dy)) tlSetView(tl.a + dx / ($("#cutStrip").clientWidth || 1) * w, w);
  else tlZoom(Math.exp(dy * 0.003), tlTimeAt(e.clientX));
}, { passive: false });

// Overview line above the bar: drag the window, or click elsewhere to centre it there
$("#tlMap").addEventListener("mousedown", (e) => {
  if (!state.project || e.button !== 0) return;
  e.preventDefault();
  const r = $("#tlMap").getBoundingClientRect(), dur = tlDur(), w = tl.b - tl.a;
  const at = (x) => (x - r.left) / r.width * dur;
  let grab = at(e.clientX) - tl.a;
  if (grab < 0 || grab > w) grab = w / 2;
  tl.busy = true;
  const move = (ev) => tlSetView(at(ev.clientX) - grab, w);
  const up = () => {
    tl.busy = false;
    document.removeEventListener("mousemove", move);
    document.removeEventListener("mouseup", up);
  };
  move(e);
  document.addEventListener("mousemove", move);
  document.addEventListener("mouseup", up);
});

$("#btnZoomIn").onclick = () => tlZoomKey(1 / TL_STEP);
$("#btnZoomOut").onclick = () => tlZoomKey(TL_STEP);
$("#btnZoomFit").onclick = tlFit;
window.addEventListener("resize", () => renderTimeline());
