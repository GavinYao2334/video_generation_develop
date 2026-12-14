/* Seek bar zoom and frame-accurate editing.
   The seek bar, the cut strip under it, the clip seam ticks and the selected range all show one window of the video,
   tl.a..tl.b (source seconds), with a time ruler above it. The wheel over the bar zooms around the mouse; Shift+wheel, a sideways swipe or the
   overview line above the bar pans; while the video plays the window pages along with the playhead.
   Fine edits land on whole frames, rounded the same way as the export (cutting.keep_segments), so the frame you
   pick is the frame that gets cut.
   Final-cut view (the 原片 / 成片 switch on the timeline tool bar, P): the bar, ruler and clock show the exported video's own
   time, with every cut left out and the pieces joined, and playback skips the cuts. Cutting still works there; cut
   parts are restored on the source view (原片). The window tl.a..tl.b is then in output seconds; tlX / tlT convert. */
const tl = { a: 0, b: 0, lastT: -1, busy: false };
/** keep: [[a, b, o]] = source a..b is kept and starts at output time o; pieces like the export's, on whole frames */
const finalCut = { on: false, keep: [], out: 0 };
const TL_MIN = 1;         // narrowest window, seconds (about 30 frames across the bar)
const TL_STEP = 2;        // zoom factor of the buttons and the + / - keys
const TL_EDGE_PX = 5;     // how close to the end of a red mark the mouse must be to drag it

function srcDur() { return (state.project && state.project.meta.duration) || 0; }
/** Length the bar shows: the source video, or the final cut in preview */
function tlDur() { return finalCut.on ? finalCut.out : srcDur(); }
/** Show the whole video (a project was opened) */
function tlReset() {
  finalCut.on = false;
  finalCut.keep = [];
  finalCut.out = 0;
  finalCutUi();
  tl.a = 0; tl.b = tlDur(); tl.lastT = -1;
}
function tlZoomed() { return tl.b - tl.a < tlDur() - 1e-6; }
/** Source seconds -> the bar's time axis (in preview: time in the final cut; a cut part sits where it was cut out) */
function tlX(t) { return finalCut.on ? outX(t) : t; }
/** The bar's time axis -> source seconds (in preview never inside a cut) */
function tlT(x) { return finalCut.on ? outT(x) : x; }
/** Source seconds -> seconds in the cut video, whatever the view (voice-overs lie on this timeline, audio.js) */
function outX(t) {
  const K = finalCut.keep;
  let lo = 0, hi = K.length - 1, k = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (K[m][0] <= t) { k = m; lo = m + 1; } else hi = m - 1; }
  return k < 0 ? 0 : K[k][2] + Math.min(t, K[k][1]) - K[k][0];
}
/** Seconds in the cut video -> source seconds (never inside a cut) */
function outT(x) {
  const K = finalCut.keep;
  if (!K.length) return 0;
  let lo = 0, hi = K.length - 1, k = 0;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (K[m][2] <= x) { k = m; lo = m + 1; } else hi = m - 1; }
  return Math.min(K[k][1], K[k][0] + Math.max(0, x - K[k][2]));
}
/** Place of a source time in the window: 0..1 inside it, below 0 / above 1 outside */
function tlPos(t) { return tlPosX(tlX(t)); }
/** The same for a point on the bar's axis */
function tlPosX(x) { return (x - tl.a) / ((tl.b - tl.a) || 1); }
/** left / width style of a span (source seconds) drawn on the bar, clipped to the window; "" when none of it is
 *  visible (in preview a cut part has no width, so the red marks go away) */
function tlSpan(a, b) {
  const xa = tlX(a), xb = tlX(b), x = Math.max(xa, tl.a), y = Math.min(xb, tl.b);
  if (y < x || (y === x && a !== b)) return "";
  return `left:${(tlPosX(x) * 100).toFixed(3)}%;width:${((y - x) / (tl.b - tl.a) * 100).toFixed(3)}%`;
}
/** Point on the bar's axis under the mouse, kept inside the window */
function tlAxisAt(clientX) {
  const r = $("#cutStrip").getBoundingClientRect();
  return tl.a + Math.min(1, Math.max(0, (clientX - r.left) / r.width)) * (tl.b - tl.a);
}
/** Source time under the mouse */
function tlTimeAt(clientX) { return tlT(tlAxisAt(clientX)); }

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
  const f = projFps(), end = video.duration || srcDur();
  if (!f) { video.currentTime = Math.min(end, tlT(Math.max(0, tlX(video.currentTime) + n * 0.04))); return; }
  if (finalCut.on) {
    // Count frames of the final cut: after the last frame before a cut comes the first frame after it
    const t = tlT(Math.max(0, tlX((frameAt(video.currentTime) + 0.5) / f) + n / f));
    video.currentTime = Math.min(end, (frameAt(t) + 0.5) / f);
    return;
  }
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
/** Zoom by f (below 1 = in), keeping the point `at` (on the bar's axis) at the same place on screen */
function tlZoom(f, at) {
  const w = tl.b - tl.a, k = Math.min(1, Math.max(0, tlPosX(at))), nw = w * f;
  tlSetView(at - k * nw, nw);
}
/** Buttons and keys zoom around the playhead; when it is outside the window, around the middle */
function tlZoomKey(f) {
  const x = tlX(video.currentTime);
  tlZoom(f, x >= tl.a && x <= tl.b ? x : (tl.a + tl.b) / 2);
}
function tlFit() { tlSetView(0, tlDur()); }

/** Keep the playhead in the window when it moves (playback, clicking a line); panning alone never snaps back */
function tlFollow() {
  const t = video.currentTime, first = tl.lastT < 0;   // first look after opening: only note where the playhead is
  if (t === tl.lastT) return;
  tl.lastT = t;
  if (first || !tlZoomed() || tl.busy || seeking) return;
  const x = tlX(t), w = tl.b - tl.a;
  if (x >= tl.a && x <= tl.b) return;
  // Played on past the right edge: turn the page, keeping a sliver of the old window; any other jump: centre on it
  tlSetView(!video.paused && x > tl.b && x - tl.b < w / 2 ? x - w * 0.05 : x - w / 2, w);
}

// ---------------------------------------------------------------------------
// Final-cut view
// ---------------------------------------------------------------------------
/** After every change to the cuts (app.js recomputeEdit): the pieces the export keeps, as cutting.keep_segments
 *  makes them (gaps up to 0.05 s dropped, ends on whole frames), so the length shown is the exported length */
function finalCutBuild() {
  const D = srcDur(), f = projFps(), keep = [];
  let o = 0, t = 0;
  const add = (a, b) => {
    if (b - a <= 0.05) return;
    if (f) { a = Math.round(a * f) / f; b = Math.round(b * f) / f; if (b - a < 1 / f - 1e-9) return; }
    keep.push([a, b, o]);
    o += b - a;
  };
  for (const [a, b] of state.removed) { add(t, a); t = Math.max(t, b); }
  add(t, D);
  const was = finalCut.out, w = tl.b - tl.a;
  finalCut.keep = keep;
  finalCut.out = o;
  if (!finalCut.on) return;
  if (!o) {   // everything is cut now: back to the source
    finalCut.on = false;
    finalCutUi();
    tl.a = 0; tl.b = srcDur();
    toast(tr("final.empty"), true);
    return;
  }
  // The length changed: a whole view stays whole, a zoomed one stays inside
  if (w >= was - 1e-6 || w >= o) { tl.a = 0; tl.b = o; }
  else { tl.a = Math.min(tl.a, o - w); tl.b = tl.a + w; }
}
/** Switch between the source view and the final-cut view, keeping the same part of the video in view */
function finalCutSet(on) {
  if (!state.project || on === finalCut.on) return;
  if (on && !finalCut.out) return toast(tr("final.empty"), true);
  const full = !tlZoomed(), a = tlT(tl.a), b = tlT(tl.b);   // the window in source seconds
  finalCut.on = on;
  finalCutUi();
  if (on) {   // paused on a cut part: show the first frame after it instead, as the final cut would
    const t = video.currentTime, s = tlT(tlX(t));
    if (Math.abs(s - t) > 1e-3) video.currentTime = s;
  }
  if (full) tlSetView(0, tlDur());
  else tlSetView(tlX(a), tlX(b) - tlX(a));
  renderEditViews();   // app.js: the cut tab hides or shows the cut lines
}
/** The 原片 / 成片 switch on the timeline tool bar, and the duration in blue for the final cut */
function finalCutUi() {
  const on = finalCut.on;
  $("#timeDur").classList.toggle("final", on);
  $$("#viewSwitch button").forEach((b) => b.classList.toggle("on", (b.dataset.view === "final") === on));
  $("#skipCutsRow").classList.toggle("hidden", on);   // the final-cut view always skips them
  $("#cues").classList.toggle("final", on);   // the subtitle tab: cut lines only on the source view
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
/** Red cut marks (in preview: a thin line where two kept pieces meet), clip seam ticks, the time ruler, frame ticks,
 *  the overview line and the zoom buttons */
function renderBarMarks() {
  $("#cutMarks").innerHTML = finalCut.on
    ? finalCut.keep.slice(1).map(([, , o]) => {
      const x = tlPosX(o);
      return x < 0 || x > 1 ? "" : `<div class="join" style="left:${(x * 100).toFixed(3)}%"></div>`;
    }).join("")
    : state.removed.map(([a, b]) => {
      const s = tlSpan(a, b);
      return s && `<div style="${s}"></div>`;
    }).join("");
  renderSeams();   // app.js
  renderSplitMarks();
  renderRuler();
  renderZoomUi();
  renderLanes();   // audio.js: the sound lanes under the bar
}
/** The selected range (blue); a side cut off by the window edge is drawn open */
function placeRangeMark() {
  const { a, b } = state.range, mark = $("#rangeMark");
  const x = a ?? b, y = b ?? a, s = x === null ? "" : tlSpan(x, y);
  mark.classList.toggle("hidden", !s);
  if (!s) return;
  mark.style.cssText = s;
  mark.classList.toggle("open-start", a === null || tlX(x) < tl.a);
  mark.classList.toggle("open-end", b === null || tlX(y) > tl.b);
}
function renderZoomUi() {
  const dur = tlDur(), w = tl.b - tl.a, f = projFps(), zoomed = tlZoomed();
  const fit = $("#btnZoomFit");
  fit.disabled = !zoomed;
  // Fixed-width label (a changing width would resize the bar under the mouse); the frame count goes in the tooltip
  fit.textContent = zoomed ? tr("zoom.span", { s: w < 10 ? w.toFixed(1) : String(Math.round(w)) }) : tr("zoom.all");
  setTitle(fit, tr("zoom.fit") + (zoomed && f ? tr("zoom.frames", { n: Math.round(w * f) }) : ""));   // app.js
  $("#btnZoomIn").disabled = !dur || w <= Math.min(TL_MIN, dur) + 1e-6;
  $("#btnZoomOut").disabled = !zoomed;
  $("#tlMap").classList.toggle("hidden", !zoomed);
  if (zoomed) $("#tlWin").style.cssText = `left:${(tl.a / dur * 100).toFixed(3)}%;width:${(w / dur * 100).toFixed(3)}%`;
  setTitle($("#timeDur"), finalCut.on ? tr("final.dur", { orig: fmtTime(srcDur()) }) : "");
  setTitle($("#cutStrip"), tr(finalCut.on ? "final.strip" : "player.strip"));
  // Frame ticks on the strip once frames are far enough apart to tell apart
  const strip = $("#cutStrip"), px = f && w ? strip.clientWidth / (w * f) : 0;
  if (px >= 6) {
    strip.style.backgroundImage = "linear-gradient(to right, rgba(255,255,255,.22) 0 1px, transparent 1px)";
    strip.style.backgroundSize = `${px}px 100%`;
    strip.style.backgroundPosition = `${(Math.ceil(tl.a * f - 1e-6) / f - tl.a) / w * strip.clientWidth}px 0`;
  } else strip.style.backgroundImage = "";
}

// ---------------------------------------------------------------------------
// Time ruler above the bar
// ---------------------------------------------------------------------------
const RULER_LABEL_PX = 80;   // labelled ticks at least this far apart
const RULER_TICK_PX = 8;     // small ticks at least this far apart

/** Tick spacings to choose from, seconds: whole-frame steps that divide a second, then round seconds and minutes */
function rulerSteps() {
  const f = projFps(), F = f && Math.abs(f - Math.round(f)) < 0.01 ? Math.round(f) : 0, out = [];
  if (F) { for (const n of [1, 2, 3, 5, 6, 10, 12, 15]) if (n < F && F % n === 0) out.push(n / F); }
  else out.push(0.1, 0.2, 0.5);
  return out.concat([1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]);
}
/** "00:03" on whole seconds ("1:02:03" past an hour); between them the frame within the second ("15f") */
function rulerLabel(t) {
  const s = Math.round(t * 1000) / 1000, n = Math.round(s), pad = (x) => String(x).padStart(2, "0");
  if (Math.abs(s - n) > 1e-6) {
    const f = projFps();
    return f && Math.abs(f - Math.round(f)) < 0.01 ? Math.round((s - Math.floor(s)) * f) + "f"
      : `${pad(Math.floor(s / 60) % 60)}:${(s % 60).toFixed(1).padStart(4, "0")}`;
  }
  const h = Math.floor(n / 3600);
  return (h || tlDur() >= 3600 ? h + ":" : "") + pad(Math.floor(n / 60) % 60) + ":" + pad(n % 60);
}
function renderRuler() {
  const box = $("#tlRuler"), px = box.clientWidth / ((tl.b - tl.a) || 1);
  if (!box.clientWidth || !(tl.b > tl.a)) { box.innerHTML = ""; return; }
  const steps = rulerSteps();
  const major = steps.find((s) => s * px >= RULER_LABEL_PX) || steps[steps.length - 1];
  // Small ticks: the finest step that divides the labelled one and still leaves room between ticks
  const minor = steps.find((s) => s < major - 1e-9 && s * px >= RULER_TICK_PX && Math.abs(major / s - Math.round(major / s)) < 1e-6);
  const left = (x) => `left:${(tlPosX(x) * 100).toFixed(3)}%`, html = [];
  if (minor) {
    for (let k = Math.ceil(tl.a / minor - 1e-6); k * minor <= tl.b + 1e-9; k++) {
      const r = k * minor / major;
      if (Math.abs(r - Math.round(r)) > 1e-6) html.push(`<i style="${left(k * minor)}"></i>`);
    }
  }
  for (let k = Math.ceil(tl.a / major - 1e-6); k * major <= tl.b + 1e-9; k++) {
    html.push(`<i class="mj" style="${left(k * major)}"></i><span style="${left(k * major)}">${rulerLabel(k * major)}</span>`);
  }
  box.innerHTML = html.join("");
}

/** Press and drag on the ruler: the playhead follows the mouse */
function tlScrub(e) {
  if (!state.project || e.button !== 0) return;
  e.preventDefault();
  tl.busy = true;
  const go = (ev) => { video.currentTime = Math.min(video.duration || srcDur(), tlTimeAt(ev.clientX)); };
  const up = () => {
    tl.busy = false;
    document.removeEventListener("mousemove", go);
    document.removeEventListener("mouseup", up);
  };
  go(e);
  document.addEventListener("mousemove", go);
  document.addEventListener("mouseup", up);
}
$("#tlRuler").addEventListener("mousedown", tlScrub);

// ---------------------------------------------------------------------------
// Dragging the end of a red mark
// ---------------------------------------------------------------------------
/** End of a red mark within a few pixels of the mouse: {t, side: "a" (start) / "b" (end), seg} */
function cutEdgeAt(clientX) {
  if (finalCut.on) return null;   // the preview is for watching; cut points are moved on the source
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
    video.currentTime = Math.min(video.duration || srcDur(), t + (f ? 0.5 / f : 0.01));  // first frame kept after it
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
// Split points, as in CapCut: marks that divide the video into pieces. B / Ctrl+B splits at the frame on screen (on a
// split point it removes it); a click on the strip selects the piece around it (Delete cuts it); Q / W cut from the
// frame on screen back to the previous split point / on to the next one. The start of each joined clip of a Vlog
// project is a piece edge too. Split points only mark places: what is cut is still edit.cuts, and undo covers both.
// ---------------------------------------------------------------------------
function splitPoints() { return state.edit.splits || (state.edit.splits = []); }
/** Piece edges in source seconds: the start and the end, split points, where joined clips start (app.js vlogClips) */
function pieceEdges() {
  const e = [0, srcDur(), ...splitPoints(), ...vlogClips().slice(1).map((c) => c.start)];
  return [...new Set(e.map((x) => Math.round(x * 1e4) / 1e4))].sort((a, b) => a - b);
}
function hasPieces() { return pieceEdges().length > 2; }
/** The piece that holds source time t: [a, b] */
function pieceAt(t) {
  const E = pieceEdges();
  let k = 0;
  while (k + 2 < E.length && E[k + 1] <= t) k++;
  return [E[k], E[k + 1]];
}
/** Start of the frame on screen: a split there puts that frame in the piece after it, as CapCut does */
function playheadEdge() { const f = projFps(); return f ? frameAt(video.currentTime) / f : video.currentTime; }
/** Split at t, or take away the split point within half a frame of it */
function toggleSplitAt(t) {
  if (!state.project) return;
  const f = projFps(), near = f ? 0.5 / f : 0.02, L = splitPoints();
  const i = L.findIndex((x) => Math.abs(x - t) < near);
  if (i < 0 && (t < near || t > srcDur() - near)) return toast(tr("split.edge"), true);
  snapshot(i < 0 ? "hist.splitAdd" : "hist.splitDel", { t: fmtTime(t) });
  if (i >= 0) L.splice(i, 1);
  else { L.push(t); L.sort((a, b) => a - b); }
  afterEdit();
  toast(tr(i >= 0 ? "split.removed" : "split.added", { t: fmtTime(tlX(t)) }));
}
function clearSplits() {
  if (!splitPoints().length) return;
  snapshot("hist.splitClear");
  state.edit.splits = [];
  afterEdit();
  toast(tr("split.cleared"));
}
/** Q / W: cut from t back to the previous piece edge ("left") or on to the next one ("right"); all: to the very
 *  start / end, whatever is between */
function trimSide(side, t = playheadEdge(), all = false) {
  if (!state.project) return;
  const E = pieceEdges(), eps = 1e-4;
  if (side === "left") {
    const before = E.filter((x) => x < t - eps);
    if (!before.length) return toast(tr("split.nothing"), true);
    cutPiece(all ? 0 : before[before.length - 1], t, "after");
  } else {
    const after = E.filter((x) => x > t + eps);
    if (!after.length) return toast(tr("split.nothing"), true);
    cutPiece(t, all ? srcDur() : after[0], "before");
  }
}
/** Cut [a, b]; the playhead goes to the first frame kept after it, or the last one kept before it */
function cutPiece(a, b, land) {
  const f = projFps();
  if (b - a < (f ? 0.5 / f : 0.02) || overlapLen(state.removed, a, b) >= b - a - 0.01) return toast(tr("split.nothing"), true);
  snapshot("hist.cutPiece", { a: fmtTime(a), b: fmtTime(b) });
  const len = tlX(b) - tlX(a);   // what leaves the final cut
  state.edit.cuts = mergeRanges([...state.edit.cuts, [a, b]]);
  clearRange();
  afterEdit();
  $("#skipCuts").checked = true;
  // past every cut joined to this one (state.removed is merged), on the first / last kept frame
  const r = state.removed.find(([x, y]) => x <= a + 1e-3 && b <= y + 1e-3) || [a, b];
  video.currentTime = land === "after" && r[1] < srcDur() - 0.01 ? r[1] : Math.max(0, r[0] - (f ? 0.5 / f : 0.02));
  toast(tr("toast.cutSec", { s: len.toFixed(1) }));
}
/** Split marks on the bar (white), in the time of the view */
function renderSplitMarks() {
  $("#splitMarks").innerHTML = (state.edit ? splitPoints() : []).map((t) => {
    const x = tlPos(t);
    return x < 0 || x > 1 ? "" : `<div style="left:${(x * 100).toFixed(3)}%"></div>`;
  }).join("");
}
/** Right-click on the bar (audio.js laneMenu): split here or take the split point away, cut left / right of here, the
 *  piece, everything left / right */
function splitMenu(t, clientX) {
  const r = $("#cutStrip").getBoundingClientRect(), px = r.width / ((tl.b - tl.a) || 1);
  const sp = splitPoints().find((x) => Math.abs(r.left + (tlX(x) - tl.a) * px - clientX) <= TL_EDGE_PX);
  const items = [
    { label: tr(sp !== undefined ? "menu.unsplit" : "menu.split", { t: fmtTime(tlX(sp ?? t)) }), key: "B", run: () => toggleSplitAt(sp ?? t) },
    { label: tr("menu.cutLeft"), key: "Q", run: () => trimSide("left", t) },
    { label: tr("menu.cutRight"), key: "W", run: () => trimSide("right", t) },
  ];
  if (hasPieces()) {
    const [a, b] = pieceAt(t);
    items.push({ label: tr("menu.cutPiece"), key: "Delete", run: () => cutPiece(a, b, "after") },
               { label: tr("menu.cutAllLeft"), run: () => trimSide("left", t, true) },
               { label: tr("menu.cutAllRight"), run: () => trimSide("right", t, true) });
  }
  if (splitPoints().length) items.push({ label: tr("menu.clearSplits"), run: clearSplits });
  return items;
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
  else tlZoom(Math.exp(dy * 0.003), tlAxisAt(e.clientX));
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
$("#btnPrevFrame").onclick = () => stepFrame(-1);
$("#btnSplit").onclick = () => toggleSplitAt(playheadEdge());
$("#btnTrimL").onclick = () => trimSide("left");
$("#btnTrimR").onclick = () => trimSide("right");
$("#btnNextFrame").onclick = () => stepFrame(1);
$$("#viewSwitch button").forEach((b) => { b.onclick = () => finalCutSet(b.dataset.view === "final"); });
window.addEventListener("resize", () => renderTimeline());
