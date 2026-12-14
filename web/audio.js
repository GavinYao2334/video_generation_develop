/* Re-recorded lines and voice-over (the sound work is in studio/audio.py).
   state.audio = {takes, mutes} is saved with the project, so Ctrl+Z covers it like the cuts.
   - A re-recorded line ("fix") replaces the original over at..at+dur (source time) and is cut with the video.
   - A voice-over ("voice") is anchored at a source time `at` but lies on the output timeline: it plays on from where
     `at` lands in the cut video. The original under it is kept, lowered ("duck") or muted.
   - mutes: [a, b, "mute" | "duck"] lower the original over a source range by hand.
   Timeline: under the seek bar the original sound gets a lane with its waveform (re-recorded lines drawn in green
   over it); the voice-over lane shows once there is one. Right-click either for the actions.
   Preview: the video's own sound goes through a Web Audio gain (lowered where the export lowers it), and each take
   plays as a buffer kept in step with the video. Export mixes the same way (audio.export_plan). */

const AUD = {
  peaks: null,        // waveform of the original: Uint8Array, one value per 10 ms
  ctx: null, gain: null, lastG: 1,
  bufs: new Map(), loading: new Set(), nodes: new Map(),
  takePeaks: new Map(),
  sel: null,          // id of the selected take
};
const PEAK_RATE = 100;
// Same levels and ramps as studio/audio.py
const DUCK = 0.25, MUTE_DUCK = 0.2, FIX_FADE = 0.03, VOICE_FADE = 0.2, MUTE_FADE = 0.05;
const PRE_ROLL = 2;   // seconds of the original played before a re-recorded line

// ---------------------------------------------------------------------------
// Time on the output timeline (whatever the view): the cut video's own seconds
// ---------------------------------------------------------------------------
/** Is source time t inside a cut part? */
function inRemoved(t) {
  const R = state.removed;
  let lo = 0, hi = R.length - 1;
  while (lo <= hi) {
    const m = (lo + hi) >> 1;
    if (R[m][1] <= t) lo = m + 1; else if (R[m][0] > t) hi = m - 1; else return true;
  }
  return false;
}
function takeById(id) { return state.audio.takes.find((k) => k.id === id); }
function fixes() { return state.audio.takes.filter((k) => k.kind === "fix"); }
function voices() { return state.audio.takes.filter((k) => k.kind === "voice"); }
/** The re-recorded line playing at source time t */
function fixAt(t) { return fixes().find((k) => t >= k.at && t < k.at + k.dur); }
/** The voice-over playing at source time t (none inside a cut part) */
function voiceAt(t) {
  if (inRemoved(t)) return null;
  const x = outX(t);
  return voices().find((k) => { const x0 = outX(k.at); return x >= x0 && x < x0 + k.dur; }) || null;
}
/** Seconds into take k at source time t, or null when it is not playing there */
function takeOffset(k, t) {
  if (k.kind === "fix") return t >= k.at && t < k.at + k.dur ? t - k.at : null;
  if (inRemoved(t)) return null;
  const off = outX(t) - outX(k.at);
  return off >= 0 && off < k.dur ? off : null;
}
const ramp = (t, s, e, d) => {
  d = Math.max(1e-3, Math.min(d, (e - s) / 2));
  return Math.min(1, Math.max(0, (t - s) / d)) * Math.min(1, Math.max(0, (e - t) / d));
};
/** Level of the original at source time t: down under re-recorded lines, muted ranges and ducking voice-overs */
function origGainAt(t) {
  let g = 1;
  for (const k of fixes()) if (t > k.at - 0.01 && t < k.at + k.dur + 0.01) g *= 1 - ramp(t, k.at, k.at + k.dur, FIX_FADE);
  for (const [a, b, kind] of state.audio.mutes) {
    if (t > a - 0.01 && t < b + 0.01) g *= 1 - (kind === "mute" ? 1 : 1 - MUTE_DUCK) * ramp(t, a, b, MUTE_FADE);
  }
  if (!inRemoved(t)) {
    const x = outX(t);
    for (const k of voices()) {
      if (k.under === "keep") continue;
      const x0 = outX(k.at);
      if (x > x0 && x < x0 + k.dur) g *= 1 - (k.under === "mute" ? 1 : 1 - DUCK) * ramp(x, x0, x0 + k.dur, VOICE_FADE);
    }
  }
  return g;
}

// ---------------------------------------------------------------------------
// Hooks for app.js: opening a project, pauses, undo
// ---------------------------------------------------------------------------
/** A project was opened (app.js set state.audio already: pauses depend on it) */
function audioOpened(p) {
  stopAllTakes();
  AUD.sel = null;
  AUD.peaks = null;
  AUD.takePeaks.clear();
  renderLanes();
  renderTakeList();
  const pid = p.id;
  api(`/api/projects/${pid}/peaks`).then((r) => {
    if (!state.project || state.project.id !== pid) return;
    AUD.peaks = r.data ? Uint8Array.from(atob(r.data), (c) => c.charCodeAt(0)) : new Uint8Array(0);
    renderLanes();
  }).catch(() => {});
  if (AUD.ctx) state.audio.takes.forEach(loadBuf);
}
/** After undo: the takes and mutes came back from the snapshot */
function audioChanged() {
  renderLanes();
  renderTakeList();
}
/** Words for finding pauses: inside a re-recorded line, where the new speech is instead of the old words */
function speechWords() {
  const fx = state.audio ? fixes() : [];
  if (!fx.length) return state.words;
  const out = state.words.filter(([s, e]) => !fx.some((k) => (s + e) / 2 >= k.at && (s + e) / 2 < k.at + k.dur));
  for (const k of fx) for (const [s, e] of k.segs || []) out.push([k.at + s, k.at + e]);
  return out.sort((x, y) => x[0] - y[0]);
}
/** Pauses under a voice-over are not removed by default: the picture there goes with what is said */
function underVoice([a, b]) {
  return !!state.audio && voices().some((k) => b > k.at && a < k.at + k.dur);
}

// ---------------------------------------------------------------------------
// Preview: the original through a gain, takes as buffers following the video
// ---------------------------------------------------------------------------
function audioNeeded() { return state.audio && (state.audio.takes.length || state.audio.mutes.length || REC.on); }
/** The video's sound goes through Web Audio from now on (once routed it stays). Called from a click or key, so the
 *  browser lets it start. */
function audioEnsure() {
  if (!AUD.ctx) {
    AUD.ctx = new AudioContext({ latencyHint: "interactive" });
    const src = AUD.ctx.createMediaElementSource(video);
    AUD.gain = AUD.ctx.createGain();
    src.connect(AUD.gain).connect(AUD.ctx.destination);
    state.audio.takes.forEach(loadBuf);
  }
  if (AUD.ctx.state !== "running") AUD.ctx.resume();
}
video.addEventListener("play", () => { if (audioNeeded() || AUD.ctx) audioEnsure(); });
video.addEventListener("pause", stopAllTakes);
video.addEventListener("seeking", stopAllTakes);
// Also on a timer while playing: a page in the background gets few animation frames (app.js loop), and the
// original must still go quiet under a re-recorded line on time
setInterval(() => { if (!video.paused && AUD.ctx) audioTick(); }, 40);

function loadBuf(k) {
  if (!AUD.ctx || AUD.bufs.has(k.file) || AUD.loading.has(k.file) || !state.project) return;
  AUD.loading.add(k.file);
  fetch(`/api/projects/${state.project.id}/audio/${k.file}`).then((r) => r.arrayBuffer())
    .then((b) => AUD.ctx.decodeAudioData(b)).then((buf) => AUD.bufs.set(k.file, buf))
    .catch(() => {}).finally(() => AUD.loading.delete(k.file));
}
function stopAllTakes() {
  for (const n of AUD.nodes.values()) { try { n.src.stop(); } catch { /* already stopped */ } }
  AUD.nodes.clear();
}
const dbGain = (db) => Math.pow(10, (db || 0) / 20);

/** Every frame (app.js loop): the original's level, and which takes play from where */
function audioTick() {
  recTick();
  if (!AUD.ctx || !state.project) return;
  const ctx = AUD.ctx, t = video.currentTime;
  const g = REC.forceGain ?? origGainAt(t);
  if (Math.abs(g - AUD.lastG) > 0.002) { AUD.gain.gain.setTargetAtTime(g, ctx.currentTime, 0.012); AUD.lastG = g; }
  const playing = !video.paused && !video.seeking && ctx.state === "running" && !REC.on;
  const want = new Map();
  if (playing) for (const k of state.audio.takes) { const off = takeOffset(k, t); if (off !== null) want.set(k.id, off); }
  for (const [id, n] of AUD.nodes) {
    const k = takeById(id), off = want.get(id), pos = n.off + (ctx.currentTime - n.t0);
    if (off === undefined || !k || k.file !== n.file || Math.abs(pos - off) > 0.1) {
      try { n.src.stop(); } catch { /* done */ }
      AUD.nodes.delete(id);
    } else n.gn.gain.value = dbGain(k.gain);
  }
  for (const [id, off] of want) {
    if (AUD.nodes.has(id)) continue;
    const k = takeById(id), buf = AUD.bufs.get(k.file);
    if (!buf) { loadBuf(k); continue; }
    if (off >= buf.duration - 0.02) continue;
    const src = ctx.createBufferSource(), gn = ctx.createGain();
    src.buffer = buf;
    gn.gain.value = dbGain(k.gain);
    src.connect(gn).connect(ctx.destination);
    src.start(0, off);
    AUD.nodes.set(id, { src, gn, off, t0: ctx.currentTime, file: k.file });
  }
}

// ---------------------------------------------------------------------------
// Lanes under the seek bar
// ---------------------------------------------------------------------------
function takePeaks(k) {
  let p = AUD.takePeaks.get(k.file);
  if (!p) {
    p = k.peaks ? Uint8Array.from(atob(k.peaks), (c) => c.charCodeAt(0)) : new Uint8Array(0);
    AUD.takePeaks.set(k.file, p);
  }
  return p;
}
function peakIn(arr, a, b) {
  if (!arr || !arr.length) return 0;
  let i = Math.max(0, Math.floor(a * PEAK_RATE)), j = Math.min(arr.length, Math.ceil(b * PEAK_RATE));
  if (j <= i) j = Math.min(arr.length, i + 1);
  let m = 0;
  for (; i < j; i++) if (arr[i] > m) m = arr[i];
  return m;
}
function laneCanvas(box) {
  const cv = $("canvas", box), dpr = window.devicePixelRatio || 1, w = box.clientWidth, h = box.clientHeight;
  if (!w || !h) return null;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  return { g, w, h };
}
const LANE_COL = {
  wave: "#6f7c8e", cut: "rgba(255,107,107,.45)", fix: "#3ecf8e", fixBg: "rgba(62,207,142,.13)",
  voice: "#b28dff", voiceBg: "rgba(178,141,255,.14)", sel: "rgba(255,255,255,.16)", mute: "rgba(255,255,255,.05)",
};
/** Draw both lanes for the shown window (timeline.js calls this whenever the bar is redrawn) */
function renderLanes() {
  if (!state.project || !state.audio) return;
  const hasVoice = voices().length > 0 || (REC.on && REC.mode === "voice");
  $("#laneVoice").classList.toggle("hidden", !hasVoice);
  drawLane($("#laneOrig"), "orig");
  if (hasVoice) drawLane($("#laneVoice"), "voice");
  placeLaneHead();
}
function drawLane(box, which) {
  const c = laneCanvas(box);
  if (!c) return;
  const { g, w, h } = c, mid = h / 2, span = tl.b - tl.a, step = span / w;
  const paths = {}, path = (key) => paths[key] || (paths[key] = new Path2D());
  const labels = [];
  let prev = null;
  for (let px = 0; px < w; px++) {
    const xa = tl.a + px * step, ta = tlT(xa), tb = Math.min(tlT(xa + step), ta + step);
    let k = null, v = 0, col = "wave";
    if (which === "orig") {
      k = fixAt(ta);
      if (k) { v = peakIn(takePeaks(k), ta - k.at, tb - k.at) * dbGain(k.gain); col = "fix"; }
      else {
        v = peakIn(AUD.peaks, ta, tb) * Math.sqrt(origGainAt(ta));
        if (!finalCut.on && inRemoved(ta)) col = "cut";
        else if (state.audio.mutes.some(([a, b]) => ta >= a && ta < b)) path("mute").rect(px, 0, 1, h);
      }
    } else {
      k = voiceAt(ta);
      if (k) { const off = outX(ta) - outX(k.at); v = peakIn(takePeaks(k), off, off + step) * dbGain(k.gain); col = "voice"; }
    }
    if (k) {
      path(k.id === AUD.sel ? "sel" : k.kind === "fix" ? "fixBg" : "voiceBg").rect(px, 0, 1, h);
      if (!prev || prev.id !== k.id) labels.push([px, k]);
    }
    prev = k;
    const hh = Math.max(0.5, Math.min(255, v) / 255 * (mid - 2));
    if (v > 0) path(col).rect(px, mid - hh, 1, hh * 2);
  }
  for (const key of ["mute", "fixBg", "voiceBg", "sel", "wave", "cut", "fix", "voice"]) {
    if (!paths[key]) continue;
    g.fillStyle = LANE_COL[key];
    g.fill(paths[key]);
  }
  // Muted ranges: a dashed line through the middle; take names at their starts
  g.font = "10px system-ui, sans-serif";
  g.textBaseline = "top";
  for (const [px, k] of labels) {
    g.fillStyle = k.kind === "fix" ? LANE_COL.fix : LANE_COL.voice;
    g.fillRect(px, 0, 1.5, h);
    g.fillText(tr(k.kind === "fix" ? "lane.fixTag" : "lane.voiceTag"), px + 4, 2);
  }
}
/** The playhead line over the lanes (moves every frame, so it is a div, not drawn) */
function placeLaneHead() {
  const head = $("#laneHead");
  if (!state.project) return;
  const x = tlPos(video.currentTime);
  head.classList.toggle("hidden", x < 0 || x > 1);
  head.style.left = `calc(8px + ${(x * 100).toFixed(3)}% - ${(x * 16).toFixed(2)}px)`;
}

/** Which take is under the mouse on a lane */
function laneTakeAt(lane, t) {
  if (lane === "orig") return fixAt(t) || null;
  if (lane === "voice") return voiceAt(t);
  return null;
}
for (const id of ["#laneOrig", "#laneVoice"]) {
  $(id).addEventListener("mousedown", (e) => {
    if (!state.project || e.button !== 0) return;
    const k = laneTakeAt(e.currentTarget.dataset.lane, tlTimeAt(e.clientX));
    selectTake(k ? k.id : null);
    tlScrub(e);   // timeline.js: the playhead follows the mouse while it is down
  });
  $(id).addEventListener("dblclick", (e) => {
    const k = laneTakeAt(e.currentTarget.dataset.lane, tlTimeAt(e.clientX));
    if (k) playTake(k);
  });
}
// Clicking anywhere else drops the selection (so Delete goes back to cutting)
document.addEventListener("mousedown", (e) => {
  if (AUD.sel && !e.target.closest("#tlLanes, #takeList, #ctxMenu")) selectTake(null);
}, true);

function selectTake(id) {
  if (AUD.sel === id) return;
  AUD.sel = id;
  renderLanes();
  $$("#takeList .take").forEach((el) => el.classList.toggle("sel", el.dataset.id === id));
}
/** Play a take from just before it, to hear it in place */
function playTake(k) {
  video.currentTime = k.kind === "fix" ? Math.max(0, k.at - 1) : k.at;
  audioEnsure();
  video.play();
}

// ---------------------------------------------------------------------------
// Changing takes and mutes (each change can be undone)
// ---------------------------------------------------------------------------
function audioEdit(fn, label = "hist.audio") {
  snapshot(label, null, "audio");   // app.js: cues, cuts and audio together
  fn();
  afterAudioEdit();
}
function afterAudioEdit() {
  afterEdit();   // app.js: pauses depend on re-recorded speech; saves
  renderLanes();
  renderTakeList();
}
function deleteTake(id) {
  audioEdit(() => { state.audio.takes = state.audio.takes.filter((k) => k.id !== id); }, "hist.takeDel");
  if (AUD.sel === id) AUD.sel = null;
  toast(tr("take.deleted"));
}
function setTake(id, patch) {
  audioEdit(() => { Object.assign(takeById(id), patch); });
}
/** Lower or silence the original over a..b; "keep" gives the original back there */
function setMute(a, b, kind) {
  audioEdit(() => {
    let m = [];
    for (const [s, e, k] of state.audio.mutes) {
      if (e <= a || s >= b) m.push([s, e, k]);
      else { if (s < a) m.push([s, a, k]); if (e > b) m.push([b, e, k]); }
    }
    if (kind !== "keep") m.push([a, b, kind]);
    state.audio.mutes = m.filter(([s, e]) => e - s > 0.01).sort((x, y) => x[0] - y[0]);
  }, "hist.mute");
}
/** Room for a re-recording of a..b: it must not run into the re-recorded lines around it (lo..hi); `drop` are the
 *  takes it replaces (of the same line, or the one being recorded again) */
function fixRoom(a, b, replace) {
  let lo = 0, hi = state.project.meta.duration;
  const drop = [];
  for (const o of fixes()) {
    if (o.id === replace || Math.min(o.b, b) - Math.max(o.a, a) > 0.05) drop.push(o.id);
    else if (o.a + o.b < a + b) lo = Math.max(lo, o.at + o.dur);
    else hi = Math.min(hi, o.at);
  }
  return { lo, hi, drop };
}
/** Process a take again with other settings (noise reduction, matching) */
async function reprocessTake(id, opts) {
  const k = takeById(id);
  if (!k) return;
  $("#recInfo").textContent = tr("rec.processing");
  const room = k.kind === "fix" ? fixRoom(k.a, k.b, k.id) : {};
  try {
    const nk = await api(`/api/projects/${state.project.id}/takes/process`, { json: { take: { ...k, lo: room.lo, hi: room.hi }, opts } });
    audioEdit(() => { Object.assign(takeById(id), nk); });
    $("#recInfo").textContent = "";
    if (AUD.ctx) loadBuf(nk);
    toast(tr("take.reprocessed"));
  } catch (err) {
    $("#recInfo").textContent = "";
    toast(err.message, true);
  }
}

// ---------------------------------------------------------------------------
// Right-click menu on the seek bar and the lanes
// ---------------------------------------------------------------------------
const ctxMenu = Object.assign(document.createElement("div"), { className: "ctx-menu hidden", id: "ctxMenu" });
document.body.appendChild(ctxMenu);
function closeMenu() { ctxMenu.classList.add("hidden"); }
function openMenu(x, y, items) {
  ctxMenu.innerHTML = "";
  for (const it of items) {
    if (it === "-") { ctxMenu.appendChild(Object.assign(document.createElement("div"), { className: "sep" })); continue; }
    const b = document.createElement("button");
    b.className = (it.danger ? "danger" : "") + (it.on ? " on" : "");
    b.innerHTML = `<span class="mk">${it.on ? "✓" : ""}</span><span>${it.label}</span>` + (it.key ? `<kbd>${it.key}</kbd>` : "");
    b.disabled = !!it.disabled;
    b.onclick = () => { closeMenu(); it.run(); };
    ctxMenu.appendChild(b);
  }
  ctxMenu.classList.remove("hidden");
  const w = ctxMenu.offsetWidth, h = ctxMenu.offsetHeight;
  ctxMenu.style.left = Math.min(x, innerWidth - w - 6) + "px";
  ctxMenu.style.top = (y + h > innerHeight - 6 ? Math.max(6, y - h) : y) + "px";
}
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#ctxMenu")) closeMenu(); }, true);
window.addEventListener("blur", closeMenu);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); }, true);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const short = (s, n = 12) => (s.length > n ? s.slice(0, n) + "…" : s);

/** Line under source time t (not cut) */
function cueAt(t) {
  return state.cues.findIndex((c) => t >= c.start - 0.05 && t < c.end + 0.05 && !isCueCut(c));
}
function laneMenu(e, lane) {
  if (!state.project) return;
  e.preventDefault();
  hideTip();
  const t = tlTimeAt(e.clientX), k = laneTakeAt(lane, t), items = [];
  if (k) {
    selectTake(k.id);
    items.push({ label: tr("menu.playTake"), run: () => playTake(k) });
    if (k.kind === "voice") {
      items.push("-");
      for (const u of ["keep", "duck", "mute"]) {
        items.push({ label: tr("rec.under." + u + "Long"), on: k.under === u, run: () => setTake(k.id, { under: u }) });
      }
    }
    items.push("-");
    items.push({ label: tr("menu.denoise"), on: k.opts.denoise, run: () => reprocessTake(k.id, { denoise: !k.opts.denoise }) });
    if (k.kind === "fix") items.push({ label: tr("menu.match"), on: k.opts.match, run: () => reprocessTake(k.id, { match: !k.opts.match }) });
    items.push({ label: tr("menu.again"), key: "R", run: () => recordAgain(k) });
    items.push("-");
    items.push({ label: tr("menu.deleteTake"), key: "Delete", danger: true, run: () => deleteTake(k.id) });
  } else {
    if (lane === "bar") items.push(...splitMenu(frameEdge(t), e.clientX), "-");   // timeline.js: split, cut left / right
    const i = cueAt(t);
    if (i >= 0) items.push({ label: tr("menu.fixLine", { text: esc(short(state.cues[i].text)) }), run: () => startRec("fix", { a: state.cues[i].start, b: state.cues[i].end, cue: i }) });
    items.push({ label: tr("menu.voiceHere", { t: fmtTime(tlX(t)) }), run: () => startRec("voice", { at: t }) });
    if (rangeReady()) {
      const { a, b } = state.range;
      items.push("-");
      items.push({ label: tr("menu.fixRange"), run: () => startRec("fix", { a, b, cue: null }) });
      items.push({ label: tr("menu.voiceRange"), run: () => startRec("voice", { at: a }) });
      items.push({ label: tr("menu.muteRange"), run: () => setMute(a, b, "mute") });
      items.push({ label: tr("menu.duckRange"), run: () => setMute(a, b, "duck") });
      if (state.audio.mutes.some(([s, x]) => x > a && s < b)) items.push({ label: tr("menu.unmuteRange"), run: () => setMute(a, b, "keep") });
    } else {
      const m = state.audio.mutes.find(([s, x]) => t >= s && t < x);
      if (m) items.push("-", { label: tr("menu.unmute"), run: () => setMute(m[0], m[1], "keep") });
      else items.push("-", { label: tr("menu.needRange"), disabled: true, run: () => {} });
    }
  }
  openMenu(e.clientX, e.clientY, items);
}
$("#laneOrig").addEventListener("contextmenu", (e) => laneMenu(e, "orig"));
$("#laneVoice").addEventListener("contextmenu", (e) => laneMenu(e, "voice"));
$(".seek-wrap").addEventListener("contextmenu", (e) => laneMenu(e, "bar"));

// ---------------------------------------------------------------------------
// Recording
// ---------------------------------------------------------------------------
const REC = {
  on: false, mode: "fix", phase: "", stream: null, rec: null, chunks: [], mime: "", t0: 0, punch: 0,
  target: null, stopAt: 0, forceGain: null, meter: null, cancel: false, replace: null, countdown: 0,
};
function recSettings() {
  return {
    mode: localStorage.getItem("recMode") || "fix",
    under: localStorage.getItem("recUnder") || "duck",
    denoise: localStorage.getItem("recDenoise") !== "0",
    match: localStorage.getItem("recMatch") !== "0",
    asr: localStorage.getItem("recAsr") !== "0",
    mic: localStorage.getItem("recMic") || "",
  };
}
/** What a recording would replace or start from: the range, the selected lines, or the line at the playhead */
function recTarget(mode) {
  if (mode === "voice") return { at: rangeReady() ? state.range.a : video.currentTime };
  if (rangeReady()) return { a: state.range.a, b: state.range.b, cue: null };
  const sel = [...state.sel].sort((x, y) => x - y);
  if (sel.length) return { a: state.cues[sel[0]].start, b: state.cues[sel[sel.length - 1]].end, cue: sel.length === 1 ? sel[0] : null };
  const t = video.currentTime;
  let i = cueAt(t);
  if (i < 0) i = state.cues.findIndex((c) => c.start >= t && !isCueCut(c));
  return i < 0 ? null : { a: state.cues[i].start, b: state.cues[i].end, cue: i };
}
function targetText(mode, tg) {
  if (!tg) return tr("rec.noLine");
  if (mode === "voice") return tr("rec.voiceFrom", { t: fmtTime(tlX(tg.at)) });
  if (tg.cue !== null && tg.cue !== undefined) return tr("rec.fixLine", { n: tg.cue + 1, text: esc(short(state.cues[tg.cue].text, 18)) });
  return tr("rec.fixRange", { a: fmtTime(tlX(tg.a)), b: fmtTime(tlX(tg.b)) });
}
/** First word inside a..b (where the line's speech starts) */
function speechStart(a, b) {
  const w = state.words.find(([s, e]) => (s + e) / 2 >= a - 0.02 && (s + e) / 2 <= b + 0.02);
  return w ? w[0] : a;
}
function recordAgain(k) {
  if (k.kind === "fix") startRec("fix", { a: k.a, b: k.b, cue: cueAt((k.a + k.b) / 2) >= 0 ? cueAt((k.a + k.b) / 2) : null }, k.id);
  else startRec("voice", { at: k.at }, k.id);
}

async function startRec(mode, target, replace = null) {
  if (REC.on) return stopRec();
  if (!state.project) return;
  // R with a recording selected on a lane: record that one again
  if (!target && AUD.sel && takeById(AUD.sel)) return recordAgain(takeById(AUD.sel));
  const S = recSettings();
  mode = mode || S.mode;
  const tg = target || recTarget(mode);
  if (!tg) return toast(tr("rec.noLine"), true);
  if (!navigator.mediaDevices || !window.MediaRecorder) return toast(tr("rec.noSupport"), true);
  openRecPanel(mode);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      deviceId: S.mic ? { exact: S.mic } : undefined, channelCount: 1,
      // A re-recording wants the raw voice (the original is silent while you speak); a voice-over may run over
      // the original from the speakers, so the browser takes that echo out
      echoCancellation: mode === "voice", noiseSuppression: false, autoGainControl: false } });
  } catch (err) {
    return toast(tr(err && err.name === "NotAllowedError" ? "rec.denied" : "rec.noMic"), true);
  }
  fillMics();
  audioEnsure();
  stopAllTakes();
  video.pause();
  const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) || "";
  const rec = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 160000 } : {});
  Object.assign(REC, { on: true, mode, stream, rec, chunks: [], mime: rec.mimeType || mime, target: tg, punch: 0,
                       forceGain: null, cancel: false, replace, under: S.under, phase: "wait" });
  const an = AUD.ctx.createAnalyser();
  an.fftSize = 1024;
  AUD.ctx.createMediaStreamSource(stream).connect(an);
  REC.meter = an;
  rec.ondataavailable = (e) => { if (e.data.size) REC.chunks.push(e.data); };
  rec.onstop = finishRec;
  recUi();
  renderLanes();
  if (mode === "fix") {
    tg.s0 = speechStart(tg.a, tg.b);
    REC.preStart = Math.max(0, tg.s0 - PRE_ROLL);
    REC.stopAt = tg.b + 2.5;
    video.currentTime = REC.preStart;
    rec.onstart = () => {
      REC.t0 = performance.now();
      REC.phase = tg.s0 - REC.preStart > 0.05 ? "pre" : "rec";
      if (REC.phase === "rec") REC.forceGain = 0;
      recUi();
      video.play();
    };
    rec.start(250);
  } else {
    video.currentTime = tg.at;
    REC.phase = "count";
    REC.countdown = 3;
    recUi();
    const tick = () => {
      if (!REC.on || REC.phase !== "count") return;
      if (--REC.countdown > 0) { recUi(); setTimeout(tick, 800); return; }
      rec.onstart = () => {
        REC.t0 = performance.now();
        REC.phase = "rec";
        REC.forceGain = { keep: 1, duck: DUCK, mute: 0 }[REC.under];
        recUi();
        video.play();
      };
      rec.start(250);
    };
    setTimeout(tick, 800);
  }
}
/** Every frame while recording: the punch-in, the automatic stop, the level meter */
function recTick() {
  if (!REC.on) return;
  const t = video.currentTime;
  if (REC.phase === "pre" && t >= REC.target.s0 - 0.01) {
    // How far into the recording the line begins: what came before was the original playing (cut off later)
    REC.punch = Math.max(0, (performance.now() - REC.t0) / 1000 - (t - REC.target.s0));
    REC.phase = "rec";
    REC.forceGain = 0;
    recUi();
  }
  if (REC.phase === "rec" && REC.mode === "fix" && t >= REC.stopAt) stopRec();
  if ((REC.phase === "rec" || REC.phase === "pre") && video.ended) stopRec();
  if (REC.meter) {
    const buf = new Float32Array(REC.meter.fftSize);
    REC.meter.getFloatTimeDomainData(buf);
    let pk = 0;
    for (const v of buf) pk = Math.max(pk, Math.abs(v));
    $("#recMeter i").style.width = Math.min(100, Math.sqrt(pk) * 100).toFixed(1) + "%";
    $("#recMeter").classList.toggle("hot", pk > 0.95);
  }
  if (REC.phase === "rec" || REC.phase === "pre") {
    const s = REC.phase === "rec" ? (performance.now() - REC.t0) / 1000 - REC.punch : 0;
    $("#recClock").textContent = fmtTime(Math.max(0, s));
  }
}
function stopRec(cancel = false) {
  if (!REC.on) return;
  // Stopped before the line came (or before the countdown ended): nothing worth keeping
  REC.cancel = cancel || ["count", "wait", "pre"].includes(REC.phase);
  const started = REC.rec.state !== "inactive";
  REC.phase = "busy";
  video.pause();
  REC.forceGain = null;
  if (started) REC.rec.stop(); else finishRec();
  REC.stream.getTracks().forEach((tr_) => tr_.stop());
  REC.meter = null;
  recUi();
}
async function finishRec() {
  const { mode, target: tg, cancel, chunks, mime, punch, under, replace } = REC;
  const reset = () => { Object.assign(REC, { on: false, phase: "", rec: null, stream: null, chunks: [] }); recUi(); renderLanes(); };
  if (cancel || !chunks.length) { reset(); if (!cancel) toast(tr("rec.empty"), true); return; }
  const S = recSettings();
  const blob = new Blob(chunks, { type: mime || "audio/webm" });
  const ext = /ogg/.test(mime) ? "ogg" : /mp4/.test(mime) ? "m4a" : "webm";
  const q = new URLSearchParams({ kind: mode, ext, denoise: S.denoise ? 1 : 0, match: S.match ? 1 : 0, asr: S.asr && mode === "fix" ? 1 : 0 });
  const room = mode === "fix" ? fixRoom(tg.a, tg.b, replace) : null;
  if (mode === "fix") {
    q.set("a", tg.a); q.set("b", tg.b); q.set("punch", Math.max(0, punch - 0.2).toFixed(3));
    q.set("lo", room.lo); q.set("hi", room.hi);
  } else { q.set("at", tg.at); q.set("under", under); }
  // The first subtitle update after starting the app loads the speech model, which takes a while
  const loadModel = mode === "fix" && S.asr && state.meta && state.meta.model !== "ready";
  $("#recInfo").textContent = tr(loadModel ? "rec.processingModel" : "rec.processing");
  REC.phase = "busy";
  recUi();
  let k;
  try {
    k = await api(`/api/projects/${state.project.id}/takes?${q}`, { method: "POST", body: blob });
  } catch (err) {
    $("#recInfo").textContent = "";
    reset();
    return toast(err.message, true);
  }
  $("#recInfo").textContent = "";
  reset();
  if (loadModel) refreshModel();   // app.js: the model pill
  audioEdit(() => {
    if (mode === "fix") {
      // A new recording of the same line replaces the old one; the lines around keep theirs
      state.audio.takes = state.audio.takes.filter((o) => !room.drop.includes(o.id));
      if (S.asr && k.text && tg.cue !== null && tg.cue !== undefined && state.cues[tg.cue]) state.cues[tg.cue].text = k.text;
    } else {
      state.audio.takes = state.audio.takes.filter((o) => o.id !== replace);
      // The silence cut from the start moves the anchor on along the cut timeline
      k.at = outT(outX(tg.at) + (k.lead || 0));
      k.under = under;
    }
    delete k.lead;
    state.audio.takes.push(k);
  }, mode === "fix" ? "hist.recFix" : "hist.recVoice");
  if (mode === "fix") renderCues();   // app.js: the line's text may have changed
  AUD.sel = k.id;
  loadBuf(k);
  renderLanes();
  renderTakeList();
  video.currentTime = mode === "fix" ? Math.max(0, k.at - 1) : k.at;
  const w = (k.warn || []).map(([key, p]) => tr("take.w." + key, p)).join(" ");
  toast(tr(mode === "fix" ? "rec.doneFix" : "rec.doneVoice") + (w ? " " + w : ""), !!w);
}

// ---------------------------------------------------------------------------
// The record tool on the cut tab
// ---------------------------------------------------------------------------
function openRecPanel(mode) {
  if (!clipVisible()) $('.tab[data-tab="clip"]').click();
  setClipTool("rec");   // app.js
  if (mode) setRecMode(mode);
}
function setRecMode(mode) {
  localStorage.setItem("recMode", mode);
  $$("#recMode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  $("#recFixOpts").classList.toggle("hidden", mode !== "fix");
  $("#recVoiceOpts").classList.toggle("hidden", mode !== "voice");
  recUi();
}
/** Button, target line and stage overlay for the current recording state */
function recUi() {
  if (!state.project) return;
  const S = recSettings(), mode = REC.on ? REC.mode : S.mode;
  const busy = REC.on && REC.phase === "busy";
  $("#btnRec").classList.toggle("recording", REC.on && !busy);
  $("#btnRec").disabled = busy;
  $("#recBtnLabel").textContent = tr(REC.on ? (busy ? "rec.processing" : "rec.stop") : "rec.start");
  $("#btnRecTl").classList.toggle("recording", REC.on);
  $("#recMeter").classList.toggle("hidden", !REC.on || busy);
  $("#recTarget").innerHTML = targetText(mode, REC.on ? REC.target : recTarget(mode));
  const ov = $("#recOverlay");
  ov.classList.toggle("hidden", !REC.on || busy);
  if (REC.on && !busy) {
    const line = REC.mode === "fix" && REC.target.cue !== null && REC.target.cue !== undefined ? state.cues[REC.target.cue].text : "";
    $("#recPhase").textContent = REC.phase === "count" ? String(REC.countdown)
      : REC.phase === "pre" || REC.phase === "wait" ? tr("rec.pre") : tr("rec.now");
    $("#recOverlay").classList.toggle("count", REC.phase === "count");
    $("#recLine").textContent = line;
    $("#recClock").textContent = "00:00.00";
  }
}
/** Refresh the "what will be recorded" line now and then (the playhead and selection move) */
setInterval(() => { if (state.project && !REC.on && $('#toolBody .tool[data-tool="rec"]:not(.hidden)')) recUi(); }, 400);

async function fillMics() {
  const sel = $("#recMic"), cur = recSettings().mic;
  let devs = [];
  try { devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput"); } catch { /* none */ }
  sel.innerHTML = `<option value="">${esc(tr("rec.micDefault"))}</option>` +
    devs.filter((d) => d.deviceId && d.deviceId !== "default").map((d, i) =>
      `<option value="${esc(d.deviceId)}">${esc(d.label || tr("rec.micN", { n: i + 1 }))}</option>`).join("");
  sel.value = devs.some((d) => d.deviceId === cur) ? cur : "";
}

function renderTakeList() {
  const box = $("#takeList");
  if (!state.audio) return;
  const list = [...state.audio.takes].sort((x, y) => outX(x.at) - outX(y.at));
  $("#takeEmpty").classList.toggle("hidden", list.length > 0);
  $("#recCount").textContent = list.length;
  $("#recCount").classList.toggle("hidden", !list.length);
  box.innerHTML = "";
  for (const k of list) {
    const el = document.createElement("div");
    el.className = "take" + (k.id === AUD.sel ? " sel" : "");
    el.dataset.id = k.id;
    const i = k.kind === "fix" ? cueAt(k.at + (k.segs && k.segs[0] ? k.segs[0][0] : 0)) : -1;
    const text = k.kind === "fix" ? (k.text || (i >= 0 ? state.cues[i].text : "")) : "";
    const warn = (k.warn || []).map(([key, p]) => tr("take.w." + key, p)).join(" ");
    el.innerHTML =
      `<span class="tag ${k.kind}">${tr(k.kind === "fix" ? "lane.fixTag" : "lane.voiceTag")}</span>` +
      `<span class="tk-time">${fmtTime(tlX(k.at))}</span><span class="tk-len">${tr("seg.len", { s: k.dur.toFixed(1) })}</span>` +
      `<span class="tk-text" title="${esc(text)}">${esc(text)}</span>` +
      (k.kind === "voice" ? `<select class="tk-under" title="${esc(tr("rec.underTitle"))}">` +
        ["keep", "duck", "mute"].map((u) => `<option value="${u}"${k.under === u ? " selected" : ""}>${esc(tr("rec.under." + u))}</option>`).join("") +
        "</select>" : "") +
      `<label class="tk-gain" title="${esc(tr("rec.gainTitle"))}"><input type="number" min="-20" max="20" step="1" value="${Math.round(k.gain || 0)}"><em>dB</em></label>` +
      `<button class="btn ghost small icon tk-play" title="${esc(tr("menu.playTake"))}"><svg class="ic"><use href="#i-play"/></svg></button>` +
      `<button class="btn ghost small icon tk-del" title="${esc(tr("menu.deleteTake"))}"><svg class="ic"><use href="#i-trash"/></svg></button>` +
      (warn ? `<div class="tk-warn">${esc(warn)}</div>` : "");
    el.onclick = (e) => {
      if (e.target.closest("button, input, select")) return;
      selectTake(k.id);
      video.currentTime = k.at;
    };
    $(".tk-play", el).onclick = () => playTake(k);
    $(".tk-del", el).onclick = () => deleteTake(k.id);
    $(".tk-gain input", el).onchange = (e) => setTake(k.id, { gain: Math.max(-20, Math.min(20, Math.round(+e.target.value || 0))) });
    if (k.kind === "voice") $(".tk-under", el).onchange = (e) => setTake(k.id, { under: e.target.value });
    box.appendChild(el);
  }
}

// Panel controls
$$("#recMode button").forEach((b) => { b.onclick = () => setRecMode(b.dataset.mode); });
$$("#recUnder button").forEach((b) => {
  b.onclick = () => {
    localStorage.setItem("recUnder", b.dataset.under);
    $$("#recUnder button").forEach((x) => x.classList.toggle("on", x === b));
  };
});
for (const [id, key] of [["#recDenoise", "recDenoise"], ["#recMatch", "recMatch"], ["#recAsr", "recAsr"]]) {
  $(id).checked = localStorage.getItem(key) !== "0";
  $(id).onchange = (e) => localStorage.setItem(key, e.target.checked ? "1" : "0");
}
$("#recMic").onchange = (e) => localStorage.setItem("recMic", e.target.value);
$("#recMic").addEventListener("focus", fillMics);
$("#btnRec").onclick = () => (REC.on ? stopRec() : startRec());
$("#btnRecTl").onclick = () => (REC.on ? stopRec() : startRec());
$("#recStop").onclick = () => stopRec();
(() => {
  const S = recSettings();
  setRecMode(S.mode);
  $$("#recUnder button").forEach((x) => x.classList.toggle("on", x.dataset.under === S.under));
  fillMics();
})();

/** Keys while recording (app.js asks first): Space / R stop, Esc throws the recording away */
function recKey(e) {
  if (!REC.on) return false;
  if (e.code === "Space" || e.code === "KeyR") { e.preventDefault(); stopRec(); return true; }
  if (e.key === "Escape") { e.preventDefault(); stopRec(true); toast(tr("rec.cancelled")); return true; }
  e.preventDefault();
  return true;   // nothing else while recording
}
/** Export tab: say that the recordings go into the video */
function audioExportNote() {
  const n = state.audio ? state.audio.takes.length : 0, m = state.audio ? state.audio.mutes.length : 0;
  return n || m ? tr("export.audioNote", { n, m }) : "";
}
