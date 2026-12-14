/* Subtitle Studio front end: plain JS, no build step */
"use strict";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

// Put the static page into the chosen language before anything reads its text (tr / applyI18n live in i18n.js)
applyI18n();

async function api(path, opts = {}) {
  // X-Lang tells the backend which language to use for its messages (errors, job progress, file names)
  const init = { ...opts, headers: { "X-Lang": LANG } };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
    init.method = opts.method || "POST";
  }
  const r = await fetch(path, init);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.blob();
  if (!r.ok) throw new Error((data && data.error) || tr("err.request", { status: r.status }));
  return data;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", isErr);
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), isErr ? 5000 : 2500);
}

function fmtTime(t) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${String(m).padStart(2, "0")}:${s.toFixed(2).padStart(5, "0")}`;
}
function parseTime(str) {
  const m = String(str).trim().match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  return (m[1] ? +m[1] * 60 : 0) + +m[2];
}
function displayLen(s) {
  let n = 0;
  for (const ch of s) n += ch.codePointAt(0) > 0x2e80 ? 1 : 0.5;
  return n;
}
function hexToRgba(hex, alpha255 = 0) {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${((255 - alpha255) / 255).toFixed(3)})`;
}

// ---------------------------------------------------------------------------
// Global state
// ---------------------------------------------------------------------------
const state = {
  meta: null,        // /api/meta: fonts, presets, model status
  project: null,     // current project
  cues: [],          // [{start,end,text}]
  style: null,
  activeIdx: -1,
  saveTimer: null,
  // Cutting (only the cut time ranges are recorded; the original video and subtitles stay untouched)
  words: [],         // per-character timestamps [[start,end],...], used to find pauses
  edit: null,        // {cuts:[[a,b]], pause:{on,min,keep,max,override}}, saved in project.json
  cutsMerged: [],    // ranges removed by text cuts (merged)
  pauses: [],        // detected pauses [{key,a,b,len,range,broll,on}]
  removed: [],       // final cut ranges = text cuts ∪ pause removal; used by playback and export
  sel: new Set(),    // indices of cues selected on the cut tab
  selAnchor: -1,
  range: { a: null, b: null },   // manually chosen time range (start/end) for cutting by time
  preview: null,     // range skipped temporarily while previewing (not actually cut yet)
  review: null,      // edit suggestions saved in the project (review.js); edit.ignored lists the ignored ones
  fixes: null,       // proofreading suggestions saved in the project (proofread.js)
  audio: null,       // {takes, mutes}: re-recorded lines, voice-over, muted ranges (audio.js), saved in project.json
};
const PAUSE_DEFAULT = { on: false, min: 0.6, keep: 0.3, max: 3, override: {} };
const video = $("#video");

// ---------------------------------------------------------------------------
// Page switching
// ---------------------------------------------------------------------------
function showHome() {
  state.project = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
  $("#editor").classList.add("hidden");
  $("#histBox").classList.add("hidden");
  $("#histPop").classList.add("hidden");
  closeLibrary();
  closeReference();
  closePlan();
  closeVlog();
  $("#home").classList.remove("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", "#");
  showEntry(localStorage.getItem("homeEntry") || "subtitle");
}

// The three home-page entries: subtitle editing / vlog / footage to video (remembers the last choice).
// Vlog drafts live in vlog.js; the footage-to-video side in library.js (batches) and templates.js (reference
// videos, style templates).
function showEntry(name) {
  if (name !== "studio" && name !== "vlog") name = "subtitle";
  localStorage.setItem("homeEntry", name);
  document.querySelectorAll(".entry").forEach((b) => b.classList.toggle("on", b.dataset.entry === name));
  $("#entrySubtitle").classList.toggle("hidden", name !== "subtitle");
  $("#entryVlog").classList.toggle("hidden", name !== "vlog");
  $("#entryStudio").classList.toggle("hidden", name !== "studio");
  if (name === "subtitle") loadProjects();
  else if (name === "vlog") loadVlogs();
  else { loadLibraries(); loadTemplates(); loadReferences(); loadLlm(); }
}
document.querySelectorAll(".entry").forEach((b) => { b.onclick = () => showEntry(b.dataset.entry); });

async function loadLlm() {
  const box = $("#llmList");
  const s = await api("/api/llm");
  box.innerHTML = "";
  if (s.error) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = s.error;
    return;
  }
  for (const [role, m] of Object.entries(s.models)) {
    const el = document.createElement("div");
    el.className = "llm-row";
    el.innerHTML = '<span class="role"></span><span class="model"></span><span class="key"></span>';
    const roleKey = `llm.role.${role}`;
    $(".role", el).textContent = tr(roleKey) === roleKey ? role : tr(roleKey);
    $(".model", el).textContent = `${m.provider} · ${m.model}`;
    $(".key", el).textContent = !m.key_set ? tr("llm.keyUnset")
      : m.key_tail ? tr("llm.keySetTail", { tail: m.key_tail }) : tr("llm.keySet");
    $(".key", el).classList.add(m.key_set ? "ok" : "no");
    box.appendChild(el);
  }
  if (!box.children.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("llm.none");
  }
}

async function loadProjects() {
  const list = await api("/api/projects");
  const box = $("#projects");
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("home.empty");
    return;
  }
  for (const p of list) {
    const el = document.createElement("div");
    el.className = "proj";
    el.innerHTML = `<div class="proj-title"></div>
      <div class="proj-meta">${fmtTime(p.duration)} · ${p.cues ? tr("home.cues", { n: p.cues }) : tr("home.noCues")} · ${new Date(p.created * 1000).toLocaleString()}</div>
      <button class="proj-del">✕</button>`;
    $(".proj-title", el).textContent = p.name;
    $(".proj-del", el).title = tr("home.delete");
    el.onclick = () => openProject(p.id);
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("home.deleteConfirm", { name: p.name }))) return;
      await api(`/api/projects/${p.id}`, { method: "DELETE" });
      loadProjects();
    };
    box.appendChild(el);
  }
}

async function openProject(pid, pendingJob = null) {
  const p = await api(`/api/projects/${pid}`);
  state.project = p;
  tlReset();   // timeline.js: show the whole video
  state.cues = p.cues || [];
  state.style = { ...p.style };
  histClear();   // history.js
  state.activeIdx = -1;
  state.words = p.words || [];
  const e = p.edit || {};
  state.edit = { cuts: e.cuts || [], pause: { ...PAUSE_DEFAULT, ...(e.pause || {}) }, ignored: e.ignored || [], splits: e.splits || [] };
  state.review = p.review || null;
  state.fixes = p.fixes || null;
  state.edit.pause.override = { ...(state.edit.pause.override || {}) };
  state.audio = { takes: (p.audio && p.audio.takes) || [], mutes: (p.audio && p.audio.mutes) || [] };
  coverReset();   // cover.js: this project's cover loads when its tab opens
  pubReset();     // publish.js: likewise its title and description
  state.sel = new Set();
  state.range = { a: null, b: null };
  state.preview = null;
  fillPauseForm();
  $("#home").classList.add("hidden");
  $("#editor").classList.remove("hidden");
  $("#projName").textContent = p.name;
  $("#histBox").classList.remove("hidden");
  $("#maxChars").value = p.max_chars || 14;
  history.replaceState(null, "", "#" + pid);
  fillStyleForm();
  renderCues();
  reviewOpened(p);   // review.js
  proofreadOpened(p);   // proofread.js
  audioOpened(p);   // audio.js: waveform, recordings
  $("#expDone").classList.toggle("hidden", !p.last_export);
  $("#expJob").classList.add("hidden");
  // Links can't send headers, so the language goes in the query string (it picks the file name suffix)
  $("#btnSrt").href = `/api/projects/${pid}/srt?lang=${LANG}`;
  $("#srtFinal").href = $("#btnSrt").href;
  $("#srtSource").href = `/api/projects/${pid}/srt?timeline=source&lang=${LANG}`;
  $("#btnDownload").href = `/api/projects/${pid}/output`;

  if (pendingJob && pendingJob.kind === "proxy") {
    stageMsg(tr("stage.proxy"));
    await watchJob(pendingJob.id, null);
    stageMsg(null);
  }
  video.src = `/api/projects/${pid}/media?v=${Date.now()}`;
}

function stageMsg(html) {
  const m = $("#stageMsg");
  m.classList.toggle("hidden", !html);
  if (html) m.innerHTML = html;
}

// ---------------------------------------------------------------------------
// Upload
// ---------------------------------------------------------------------------
function uploadFile(file) {
  const bar = $("#uploadBar");
  bar.classList.remove("hidden");
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/upload?name=${encodeURIComponent(file.name)}`);
  xhr.setRequestHeader("X-Lang", LANG);
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("div", bar).style.width = (e.loaded / e.total * 100) + "%"; };
  xhr.onload = () => {
    bar.classList.add("hidden");
    $("div", bar).style.width = "0";
    const res = JSON.parse(xhr.responseText || "{}");
    if (xhr.status !== 200) return toast(res.error || tr("upload.failed"), true);
    openProject(res.project.id, res.job);
  };
  xhr.onerror = () => { bar.classList.add("hidden"); toast(tr("upload.failed"), true); };
  xhr.send(file);
}

const drop = $("#drop");
// Dropped videos are uploaded only while the home page's "subtitle editing" entry is visible
const dropActive = () => !$("#home").classList.contains("hidden") && !$("#entrySubtitle").classList.contains("hidden");
$("#fileInput").onchange = (e) => e.target.files[0] && uploadFile(e.target.files[0]);
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, (e) => {
  e.preventDefault();
  if (dropActive()) drop.classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, (e) => {
  e.preventDefault();
  drop.classList.remove("over");
}));
document.addEventListener("drop", (e) => {
  const f = e.dataTransfer.files[0];
  if (f && dropActive()) uploadFile(f);
});

// ---------------------------------------------------------------------------
// Background job polling
// ---------------------------------------------------------------------------
async function watchJob(jid, box) {
  if (box) {
    box.classList.remove("hidden", "error");
  }
  while (true) {
    const j = await api(`/api/jobs/${jid}`);
    if (box) {
      $(".job-bar div", box).style.width = (j.progress * 100).toFixed(1) + "%";
      $("span", box).textContent = j.status === "error" ? j.error : j.message;
    }
    if (j.status === "done") return j;
    if (j.status === "error") {
      if (box) box.classList.add("error");
      throw new Error(j.error);
    }
    await new Promise((r) => setTimeout(r, 500));
  }
}

// ---------------------------------------------------------------------------
// Subtitle overlay preview: uses exactly the same formulas as write_ass in subtitle.py
// ---------------------------------------------------------------------------
const fontScaleCache = {};
/** libass defines "font size" as the font's total (ascent + descent) height, while CSS font-size is in em.
 *  Measure ascent/descent with a canvas to get the conversion factor, so preview and export match in size. */
function fontScale(font, bold) {
  const key = font + bold;
  if (fontScaleCache[key]) return fontScaleCache[key];
  const ctx = document.createElement("canvas").getContext("2d");
  ctx.font = `${bold ? "700 " : ""}100px "${font}"`;
  const m = ctx.measureText("测试");
  const h = (m.fontBoundingBoxAscent || 0) + (m.fontBoundingBoxDescent || 0);
  return (fontScaleCache[key] = h > 0 ? 100 / h : 1);
}

function videoRect() {
  // The video uses object-fit: contain; work out the area the picture actually occupies
  const W = video.clientWidth, H = video.clientHeight;
  const { w, h } = state.project.meta;
  const ar = w / h;
  let dw = W, dh = W / ar;
  if (dh > H) { dh = H; dw = H * ar; }
  return { x: (W - dw) / 2, y: (H - dh) / 2, w: dw, h: dh, s: dh / h };
}

function outlineShadows(r, color) {
  // Simulate ASS's round outline with a ring of text-shadows
  if (r <= 0) return [];
  const out = [];
  const steps = Math.max(16, Math.ceil(r * 3));
  for (const rr of r > 2 ? [r, r * 0.66, r * 0.33] : [r]) {
    for (let i = 0; i < steps; i++) {
      const a = (i / steps) * Math.PI * 2;
      out.push(`${(Math.cos(a) * rr).toFixed(2)}px ${(Math.sin(a) * rr).toFixed(2)}px 0 ${color}`);
    }
  }
  return out;
}

function renderOverlay() {
  const ov = $("#overlay");
  if (!state.project) return;
  const R = videoRect();
  Object.assign(ov.style, { left: R.x + "px", top: R.y + "px", width: R.w + "px", height: R.h + "px" });

  const t = video.currentTime;
  const idx = state.cues.findIndex((c) => t >= c.start && t < c.end);
  if (idx !== state.activeIdx) setActive(idx);
  const cue = state.cues[idx];
  // Skip redrawing when text, style and size are unchanged (this runs every frame during playback)
  const key = cue ? JSON.stringify([cue.text, cue.en, state.style, R.w, R.h]) : "";
  if (key === renderOverlay.lastKey) return;
  renderOverlay.lastKey = key;
  // Rows to show, as write_ass does: Chinese lines, then the English line (own size, may wrap)
  const lang = state.style.lang || "zh", rows = [];
  if (cue && lang !== "en" && cue.text.trim()) cue.text.trim().split("\n").forEach((t) => rows.push({ t, en: false }));
  if (cue && lang !== "zh" && (cue.en || "").trim()) rows[lang === "both" && state.style.en_first ? "unshift" : "push"]({ t: cue.en.trim(), en: true });
  if (!rows.length) { ov.innerHTML = ""; return; }

  const st = state.style, { w, h } = state.project.meta;
  const short = Math.min(w, h);
  const fs = Math.round(short * st.font_size);
  const outline = Math.round(fs * st.outline);
  const shadow = Math.round(fs * (st.shadow || 0));
  const marginV = Math.round(h * st.margin_bottom);
  const marginLR = Math.round(w * 0.06);
  const s = R.s;

  const wrap = document.createElement("div");
  wrap.className = "sub-wrap";
  Object.assign(wrap.style, { left: marginLR * s + "px", right: marginLR * s + "px", bottom: marginV * s + "px" });
  const fsEn = Math.round(fs * (st.en_scale ?? 0.7));
  rows.forEach(({ t: ln, en }) => {
    const row = document.createElement("div");
    row.className = "sub-row" + (en ? " en" : "");
    const span = document.createElement("span");
    span.className = "sub-line";
    span.textContent = ln;
    const size = en ? fsEn : fs;
    row.style.lineHeight = size * s + "px";
    Object.assign(span.style, {
      fontFamily: `"${st.font}"`,
      fontWeight: st.bold ? 700 : 400,
      fontSize: size * fontScale(st.font, st.bold) * s + "px",
      lineHeight: size * s + "px",
      color: st.color,
      letterSpacing: (st.spacing || 0) * s + "px",
    });
    if (st.box) {
      Object.assign(span.style, {
        background: hexToRgba(st.box_color || "#000000", st.box_alpha ?? 128),
        padding: `${outline * s}px ${outline * s}px`,
        textShadow: "none",
      });
    } else {
      const sh = outlineShadows(outline * s, st.outline_color);
      if (shadow > 0) {
        const d = shadow * s, c = "rgba(0,0,0,0.61)";
        sh.push(...outlineShadows(outline * s, c).map((x) => {
          const [a, b, ...rest] = x.split(" ");
          return `${(parseFloat(a) + d).toFixed(2)}px ${(parseFloat(b) + d).toFixed(2)}px ${rest.join(" ")}`;
        }));
        sh.push(`${d}px ${d}px 0 ${c}`);
      }
      span.style.textShadow = sh.join(",");
    }
    row.appendChild(span);
    wrap.appendChild(row);
  });
  ov.replaceChildren(wrap);
}

// Refresh the overlay on every frame during playback
function loop() {
  skipRemoved();
  audioTick();   // audio.js: the original's level, the recordings in step with the video
  renderOverlay();
  updateTransport();
  requestAnimationFrame(loop);
}

// ---------------------------------------------------------------------------
// Playback controls
// ---------------------------------------------------------------------------
const seek = $("#seek");
let seeking = false;
function updateTransport() {
  if (!state.project) return;
  tlFollow();   // timeline.js: keep the playhead inside the zoomed window
  $("#timeNow").textContent = fmtTime(tlX(video.currentTime));   // in preview: time in the final cut
  $("#timeDur").textContent = fmtTime(finalCut.on ? finalCut.out : video.duration || state.project.meta.duration);
  if (!seeking) seek.value = tlPos(video.currentTime) * 1000;
  $("#btnPlay").classList.toggle("playing", !video.paused);
  placeLaneHead();   // audio.js
}
seek.oninput = () => {
  seeking = true;
  video.currentTime = Math.min(video.duration || Infinity, tlT(tl.a + seek.value / 1000 * (tl.b - tl.a)));
};
seek.onchange = () => { seeking = false; seek.blur(); };
$("#btnPlay").onclick = togglePlay;
video.onclick = togglePlay;
function togglePlay() { video.paused ? video.play() : video.pause(); }
video.onerror = () => {
  if (state.project && video.getAttribute("src")) stageMsg(tr("stage.unplayable"));
};

document.addEventListener("keydown", (e) => {
  if ($("#editor").classList.contains("hidden")) return;
  // Only give up shortcuts when focus is somewhere you can type. The seek bar (range), checkboxes and buttons keep focus after a click;
  // treating every INPUT as typing used to kill Space and I/O after dragging the seek bar.
  const ae = document.activeElement;
  const typing = ae.tagName === "TEXTAREA" || ae.tagName === "SELECT" || ae.isContentEditable ||
    (ae.tagName === "INPUT" && !["range", "checkbox", "radio", "button"].includes(ae.type));
  if (recKey(e)) return;   // audio.js: while recording, Space / R stop and Esc throws it away
  if (cutKey(e, typing)) return;   // cover.js: the Cut out window
  // Undo / redo the last step, whatever tab it was on (history.js); in a text box they are the box's own
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !typing && (e.code === "KeyZ" || e.code === "KeyY")) {
    e.preventDefault();
    histStep(e.code === "KeyZ" && !e.shiftKey);
    return;
  }
  if (coverKey(e, typing)) return;   // cover.js: the Cover tab's own keys
  if (typing) return;
  // Split at the frame on screen: Ctrl+B as in CapCut, or B alone (timeline.js)
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.code === "KeyB") { e.preventDefault(); toggleSplitAt(playheadEdge()); return; }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  // We handle the keys below and block the browser default: otherwise Space re-clicks a focused button,
  // and arrow keys also move a focused seek bar
  if (e.code === "KeyI") { e.preventDefault(); setRangeEnd("a"); return; }
  if (e.code === "KeyO") { e.preventDefault(); setRangeEnd("b"); return; }
  if (e.code === "KeyR") { e.preventDefault(); startRec(); return; }   // audio.js: record (re-record a line / voice-over)
  if (e.code === "KeyB") { e.preventDefault(); toggleSplitAt(playheadEdge()); return; }
  // Q / W: cut left / right of the frame on screen, to the previous / next split point (timeline.js), as in CapCut
  if (e.code === "KeyQ" || e.code === "KeyW") { e.preventDefault(); trimSide(e.code === "KeyQ" ? "left" : "right"); return; }
  // Delete: a recording selected on a sound lane; a range on the bar is cut / restored from any tab (its tools are on
  // the timeline); selected lines on the cut tab
  if ((e.key === "Delete" || e.key === "Backspace") && AUD.sel) { e.preventDefault(); deleteTake(AUD.sel); return; }
  if ((e.key === "Delete" || e.key === "Backspace") && (rangeReady() || clipVisible())) {
    e.preventDefault();
    rangeReady() ? toggleRangeCut() : toggleCutSel();
    return;
  }
  if (e.key === "Escape") { state.sel.clear(); updateSelClasses(); clearRange(); return; }
  // , . = one frame back / forward; + - zoom the seek bar, 0 shows the whole video (timeline.js). By key position,
  // so they also work with a Chinese input method on
  if (e.code === "Comma" || e.code === "Period") { e.preventDefault(); stepFrame(e.code === "Comma" ? -1 : 1); return; }
  if (e.code === "Equal" || e.code === "NumpadAdd") { e.preventDefault(); tlZoomKey(1 / TL_STEP); return; }
  if (e.code === "Minus" || e.code === "NumpadSubtract") { e.preventDefault(); tlZoomKey(TL_STEP); return; }
  if (e.code === "Digit0" || e.code === "Numpad0") { e.preventDefault(); tlFit(); return; }
  if (e.code === "KeyP") { e.preventDefault(); finalCutSet(!finalCut.on); return; }   // final-cut preview
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  // Arrows, Home, End move along the bar's time, so in the final-cut preview they never land on a cut part
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    e.preventDefault();
    const d = (e.shiftKey ? 0.1 : 1) * (e.key === "ArrowLeft" ? -1 : 1);
    video.currentTime = Math.min(video.duration || Infinity, tlT(Math.max(0, tlX(video.currentTime) + d)));
  }
  if (e.key === "Home") { e.preventDefault(); video.currentTime = tlT(0); }
  if (e.key === "End") { e.preventDefault(); video.currentTime = Math.min(video.duration || Infinity, tlT(tlDur())); }
});

// ---------------------------------------------------------------------------
// Subtitle list editing
// ---------------------------------------------------------------------------
/** Before a change to the subtitles, cuts or recordings: one undo step (history.js) that covers all three together.
 *  label: what the history list calls it (an i18n key, with args); tag: the tab it is listed under */
function snapshot(label = "hist.edit", args = null, tag = "cut") {
  histPush("edit", label, { args, tag });
}
function editState() { return JSON.stringify({ cues: state.cues, edit: state.edit, audio: state.audio }); }
function restoreEdit(str) {
  const s = JSON.parse(str);
  state.cues = s.cues;
  state.edit = s.edit;
  if (s.audio) state.audio = s.audio;
  fillPauseForm();
  renderCues();
  audioChanged();   // audio.js
  scheduleSave();
}
function savePayload() {
  return { cues: state.cues, style: state.style,
           edit: { ...state.edit, removed: state.removed }, audio: state.audio };
}

function scheduleSave() {
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(saveNow, 600);
}
async function saveNow() {
  clearTimeout(state.saveTimer);
  state.saveTimer = null;
  if (!state.project) return;
  state.cues.sort((a, b) => a.start - b.start);
  await api(`/api/projects/${state.project.id}`, { method: "PUT", json: savePayload() });
}

function autoSize(ta) { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + "px"; }

function renderCues() {
  const box = $("#cues");
  box.innerHTML = "";
  const max = +$("#maxChars").value || 14;
  $("#btnTranscribe").textContent = tr(state.cues.length ? "subs.regenerate" : "subs.generate");
  state.sel.clear();               // cues changed, so the cut-tab selection is stale
  recomputeEdit();
  const fixes = fixMarks();        // proofread.js: cue index -> pending proofreading suggestions
  const showEn = (state.style.lang || "zh") !== "zh" || hasEnglish();
  state.cues.forEach((c, i) => {
    const el = document.createElement("div");
    el.className = "cue" + (i === state.activeIdx ? " active" : "") + (displayLen(c.text) > max ? " long" : "")
      + (isCueCut(c) ? " cut" : "") + (fixes.has(i) ? " has-fix" : "");
    if (isCueCut(c)) el.title = tr("cue.cutTitle");
    else if (fixes.has(i)) el.title = tr("cue.fixTitle") + "\n" + fixes.get(i);
    el.dataset.idx = i;
    el.innerHTML = `
      <div class="cue-idx">${i + 1}</div>
      <div class="cue-times">
        <input class="t-start" value="${cueTimeText(c.start)}" title="${tr("cue.start")}">
        <span class="arrow">→</span>
        <input class="t-end" value="${cueTimeText(c.end)}" title="${tr("cue.end")}">
        <div class="cue-tools">
          <button data-act="setStart" title="${tr("cue.setStart")}">⇤</button>
          <button data-act="setEnd" title="${tr("cue.setEnd")}">⇥</button>
          <button data-act="split" title="${tr("cue.split")}">✂</button>
          <button data-act="merge" title="${tr("cue.merge")}">⤓</button>
          <button data-act="insert" title="${tr("cue.insert")}">＋</button>
          <button data-act="del" class="del" title="${tr("cue.del")}">✕</button>
        </div>
      </div>
      <textarea rows="1" spellcheck="false"></textarea>`;
    const ta = $("textarea", el);
    ta.value = c.text;
    if (showEn) el.appendChild(enInput(c));
    box.appendChild(el);
    autoSize(ta);
    if (showEn) autoSize($(".en-ta", el));

    el.addEventListener("click", (e) => {
      if (e.target.closest("input,textarea,button")) return;
      video.currentTime = c.start + 0.01;
    });
    ta.addEventListener("focus", () => { ta.dataset.before = ta.value; if (video.paused) video.currentTime = c.start + 0.01; });
    ta.addEventListener("input", () => {
      c.text = ta.value;
      autoSize(ta);
      el.classList.toggle("long", displayLen(ta.value) > max);
      scheduleSave();
    });
    ta.addEventListener("change", () => {
      // Record an undo point once a text edit is finished (blur)
      if (ta.dataset.before !== ta.value) {
        const cur = c.text; c.text = ta.dataset.before; snapshot("hist.cueText", { s: histShort(cur) }, "subs"); c.text = cur;
      }
    });
    for (const [cls, key] of [[".t-start", "start"], [".t-end", "end"]]) {
      const inp = $(cls, el);
      inp.addEventListener("change", () => {
        let v = parseTime(inp.value);
        if (v === null) { inp.value = cueTimeText(c[key]); return toast(tr("toast.timeFormat"), true); }
        if (finalCut.on) v = key === "start" ? outT(v) : outTEnd(v);   // typed in final-cut time
        snapshot("hist.cueTime", { s: histShort(c.text) }, "subs");
        c[key] = v;
        if (c.end <= c.start) c.end = c.start + 0.5;
        renderCues();
        scheduleSave();
      });
    }
    $$("button", el).forEach((b) => b.addEventListener("click", () => cueAction(b.dataset.act, i, ta)));
  });
  renderEditViews();
  renderFixes();   // proofread.js
}

/** Time fields in the subtitle list: source seconds, or seconds in the final cut while that view is on (they then
 *  match the player's clock and the final-cut SRT). The lines themselves always keep source times. */
function cueTimeText(t) { return fmtTime(finalCut.on ? outX(t) : t); }
/** Final-cut seconds -> source seconds for an end time: at a seam it stays at the end of the piece before it
 *  (outT, for start times, goes to the start of the piece after it) */
function outTEnd(x) {
  const K = finalCut.keep;
  if (!K.length) return 0;
  let k = 0;
  while (k + 1 < K.length && K[k + 1][2] < x) k++;
  return Math.min(K[k][1], K[k][0] + Math.max(0, x - K[k][2]));
}
let cueTimesFinal = false;
/** After switching the view or changing cuts: rewrite the time fields (final-cut times move with every cut) */
function refreshCueTimes() {
  if (!finalCut.on && !cueTimesFinal) return;   // source times don't move
  cueTimesFinal = finalCut.on;
  $$("#cues .cue").forEach((el) => {
    const c = state.cues[+el.dataset.idx];
    if (!c) return;
    for (const [cls, key] of [[".t-start", "start"], [".t-end", "end"]]) {
      const inp = $(cls, el);
      if (document.activeElement !== inp) inp.value = cueTimeText(c[key]);
    }
  });
}

/** The English line under a subtitle line. Typing in it counts as translating the current Chinese (en_from). */
function enInput(c) {
  const ta = document.createElement("textarea");
  ta.className = "en-ta";
  ta.rows = 1;
  ta.spellcheck = true;
  ta.lang = "en";
  ta.value = c.en || "";
  ta.placeholder = tr("cue.enPh");
  const stale = () => !!(c.en || "").trim() && c.en_from !== c.text;
  ta.classList.toggle("stale", stale());
  ta.title = stale() ? tr("cue.enStale") : tr("cue.en");
  ta.dataset.from = c.en_from || "";
  ta.addEventListener("focus", () => { ta.dataset.before = ta.value; if (video.paused) video.currentTime = c.start + 0.01; });
  ta.addEventListener("input", () => {
    c.en = ta.value;
    c.en_from = c.text;
    ta.classList.remove("stale");
    autoSize(ta);
    scheduleSave();
  });
  ta.addEventListener("change", () => {
    // Record an undo point once an English edit is finished (blur)
    if (ta.dataset.before !== ta.value) {
      const cur = [c.en, c.en_from];
      c.en = ta.dataset.before; c.en_from = ta.dataset.from; snapshot("hist.cueEn", { s: histShort(cur[0]) }, "subs"); [c.en, c.en_from] = cur;
      ta.dataset.from = c.en_from;
    }
  });
  return ta;
}

const CUE_ACT = { setStart: "hist.cueTime", setEnd: "hist.cueTime", del: "hist.cueDel", insert: "hist.cueInsert",
                  merge: "hist.cueMerge", split: "hist.cueSplit" };
function cueAction(act, i, ta) {
  const c = state.cues[i], t = video.currentTime;
  // Refused before the undo step, so a refused action leaves no empty step
  if (act === "setEnd" && t <= c.start) return toast(tr("toast.endAfterStart"), true);
  if (act === "merge" && !state.cues[i + 1]) return toast(tr("toast.lastLine"));
  if (act === "split" && (!ta.selectionStart || ta.selectionStart >= c.text.length)) return toast(tr("toast.splitWhere"), true);
  snapshot(CUE_ACT[act] || "hist.edit", { s: histShort(c.text) }, "subs");
  if (act === "setStart") { c.start = t; if (c.end <= t) c.end = t + 1; }
  if (act === "setEnd") { if (t <= c.start) return toast(tr("toast.endAfterStart"), true); c.end = t; }
  if (act === "del") state.cues.splice(i, 1);
  if (act === "insert") {
    const nxt = state.cues[i + 1];
    const start = c.end, end = nxt ? Math.max(start + 0.5, Math.min(nxt.start, start + 2)) : start + 2;
    state.cues.splice(i + 1, 0, { start, end, text: tr("cue.new"), en: "" });
  }
  if (act === "merge") {
    const nxt = state.cues[i + 1];
    if (!nxt) return toast(tr("toast.lastLine"));
    const fresh = (x) => !(x.en || "").trim() || x.en_from === x.text;
    const en = [c.en, nxt.en].map((x) => (x || "").trim()).filter(Boolean).join(" ");
    const wasFresh = fresh(c) && fresh(nxt);
    c.text = (c.text + nxt.text).replace(/\s+/g, " ");
    c.en = en;
    c.en_from = en && wasFresh ? c.text : "";
    c.end = nxt.end;
    state.cues.splice(i + 1, 1);
  }
  if (act === "split") {
    const pos = ta.selectionStart;
    if (!pos || pos >= c.text.length) return toast(tr("toast.splitWhere"), true);
    // Estimate the split time from the character ratio
    const ratio = displayLen(c.text.slice(0, pos)) / displayLen(c.text);
    const mid = c.start + (c.end - c.start) * ratio;
    state.cues.splice(i + 1, 0, { start: mid, end: c.end, text: c.text.slice(pos).trim(), en: "" });
    c.text = c.text.slice(0, pos).trim();
    if (c.en) { c.en = ""; c.en_from = ""; toast(tr("toast.splitEn")); }
    c.end = mid;
  }
  renderCues();
  scheduleSave();
}

function setActive(idx) {
  state.activeIdx = idx;
  $$(".cue").forEach((el) => el.classList.toggle("active", +el.dataset.idx === idx));
  const el = $(`.cue[data-idx="${idx}"]`);
  const editing = document.activeElement && document.activeElement.closest(".cues");
  if (el && !video.paused && !editing) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  $$(".tc.playing").forEach((x) => x.classList.remove("playing"));
  const tc = $(`.tc[data-i="${idx}"]`);
  if (tc) {
    tc.classList.add("playing");
    if (!video.paused && clipVisible()) tc.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

// Generate / re-break lines
$("#btnTranscribe").onclick = async () => {
  if (state.cues.length && !confirm(tr("confirm.retranscribe"))) return;
  const btn = $("#btnTranscribe");
  btn.disabled = true;
  try {
    await saveNow();
    const job = await api(`/api/projects/${state.project.id}/transcribe`, { json: { max_chars: +$("#maxChars").value } });
    const done = await watchJob(job.id, $("#subJob"));
    const p = await api(`/api/projects/${state.project.id}`);
    histDrop("edit");   // history.js: earlier subtitles don't fit the new ones
    state.cues = p.cues;
    state.words = p.words || [];
    renderCues();
    toast(done.message);
    setTimeout(() => $("#subJob").classList.add("hidden"), 1500);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    refreshModel();
  }
};
$("#btnResplit").onclick = async () => {
  if (!confirm(tr("confirm.resplit"))) return;
  try {
    snapshot("hist.resplit", null, "subs");
    const p = await api(`/api/projects/${state.project.id}/resplit`, { json: { max_chars: +$("#maxChars").value } });
    state.cues = p.cues;
    renderCues();
    toast(tr("toast.resplit", { n: p.cues.length }));
  } catch (e) { toast(e.message, true); }
};
$("#maxChars").onchange = () => renderCues();

// ---------------------------------------------------------------------------
// Cutting: by text + pause removal
// Principle: never modify the video or delete subtitles; only maintain a list of cut time ranges -> restorable at any time.
//   edit.cuts   ranges removed by text cuts (source time)
//   edit.pause  pause-removal settings; the pauses themselves are recomputed from per-character timestamps
//   removed     both merged: skipped during playback, cut on export
// ---------------------------------------------------------------------------
const CUT_PAD = 0.05;      // cut 50 ms extra before a sentence so the previous word's tail doesn't linger
const MIN_PIECE = 0.12;    // fragments shorter than this between two cut ranges are cut too

function mergeRanges(rs) {
  const s = rs.filter((r) => r[1] > r[0]).map((r) => [r[0], r[1]]).sort((a, b) => a[0] - b[0]);
  const out = [];
  for (const r of s) {
    const last = out[out.length - 1];
    if (last && r[0] <= last[1] + 1e-3) last[1] = Math.max(last[1], r[1]);
    else out.push(r);
  }
  return out;
}
function subtractRange(rs, a, b) {
  const out = [];
  for (const [s, e] of rs) {
    if (e <= a || s >= b) { out.push([s, e]); continue; }
    if (s < a) out.push([s, a]);
    if (e > b) out.push([b, e]);
  }
  return out;
}
function overlapLen(rs, a, b) {
  let n = 0;
  for (const [s, e] of rs) n += Math.max(0, Math.min(e, b) - Math.max(s, a));
  return n;
}

/** A cue counts as cut when more than half of its duration lies inside text-cut ranges */
function isCueCut(c) {
  return overlapLen(state.cutsMerged, c.start, c.end) >= (c.end - c.start) * 0.5;
}

/** Ranges to cut for cues first..last (consecutive): the gaps between the sentences go too */
function runRange(first, last) {
  const c = state.cues[first], prev = state.cues[first - 1];
  const a = Math.min(c.start, Math.max(prev ? prev.end : 0, c.start - CUT_PAD));
  return [a, state.cues[last].end];
}

/** Find pauses: the silence between two adjacent characters that are not cut.
 *  Parts already removed by text cuts don't count toward pause length, so after cutting a sentence the gaps before and after it are judged as one.
 *  all = true: every pause (pause removal on). all = false: only "seams", gaps that contain deleted speech,
 *  so deleting a sentence never leaves its two surrounding silences joined into one long gap.
 *  A gap whose cut part has no speech (e.g. B-roll removed by a time cut) is not a seam: the footage kept around it stays.
 *  At the very start / end a seam only covers the silence on the far side of the deleted speech, so a kept intro / outro stays. */
function computePauses(all = state.edit.pause.on) {
  const P = state.edit.pause, dur = state.project.meta.duration, cuts = state.cutsMerged;
  if (!state.words.length) return [];
  const words = speechWords();   // audio.js: a re-recorded line counts its new speech, not the old words
  const isKept = ([s, e]) => overlapLen(cuts, s, e) < (e - s) * 0.5;
  const kept = words.filter(isKept), gone = words.filter((w) => !isKept(w));
  const lead = P.keep * 0.4, tail = P.keep * 0.6;   // breathing room: 40% before speech, 60% after (word tails get clipped more easily)
  const res = [];
  let prev = 0, g = 0;
  for (let i = 0; i <= kept.length; i++) {
    const isFirst = i === 0, isLast = i === kept.length;
    const next = isLast ? dur : kept[i][0];
    let first = null, last = null;             // deleted words inside this gap
    while (g < gone.length && gone[g][0] < next) {
      if (!first) first = gone[g];
      last = gone[g++];
    }
    const len = next - prev - overlapLen(cuts, prev, next);
    if (len >= P.min) {
      const a = isFirst ? 0 : prev + tail;     // leading silence is cut from 0
      const b = isLast ? dur : next - lead;    // trailing silence is cut to the end
      let eff = null;                          // [range, length] counted in this mode
      if (all) eff = [[a, b], len];
      else if (first && !(isFirst && isLast)) {
        if (isFirst) eff = [[last[1], b], next - last[1]];
        else if (isLast) eff = [[a, first[0]], first[0] - prev];
        else eff = [[a, b], len];
      }
      if (eff && eff[1] >= P.min && eff[0][1] - eff[0][0] > 0.05) {
        const [range, elen] = eff;
        const key = prev.toFixed(2);
        const auto = !(P.max > 0 && elen > P.max);    // very long gaps are probably B-roll, kept by default
        const ov = P.override[key];
        // A pause under a voice-over stays too: the picture there goes with what is said (audio.js)
        res.push({ key, a: prev, b: next, len: elen, range, broll: !auto, seam: !!first,
                   on: ov !== undefined ? ov : auto && !underVoice(range) });
      }
    }
    if (!isLast) prev = Math.max(prev, kept[i][1]);
  }
  return res;
}

function recomputeEdit() {
  if (!state.project || !state.edit) return;
  const dur = state.project.meta.duration;
  state.cutsMerged = mergeRanges(state.edit.cuts);
  state.pauses = computePauses();     // with pause removal off this holds only the seams left by deleted sentences
  const pr = state.pauses.filter((p) => p.on).map((p) => p.range);
  const out = [];
  for (const r of mergeRanges([...state.cutsMerged, ...pr])) {
    const last = out[out.length - 1];
    if (r[0] - (last ? last[1] : 0) < MIN_PIECE) {
      if (last) last[1] = Math.max(last[1], r[1]); else out.push([0, r[1]]);
    } else out.push(r);
  }
  if (out.length && dur - out[out.length - 1][1] < MIN_PIECE) out[out.length - 1][1] = dur;
  state.removed = out;
  finalCutBuild();   // timeline.js: what the final-cut preview shows
}

/** Clips a vlog project was joined from, with their place in the joined video ([] for other projects) */
function vlogClips() {
  return (state.project && state.project.vlog && state.project.vlog.clips) || [];
}

/** Yellow ticks on the seek bar where each joined clip starts (hover for its name) */
function renderSeams() {
  const box = $("#seamMarks"), clips = vlogClips();
  box.innerHTML = "";
  if (clips.length < 2) return;
  clips.slice(1).forEach((c, k) => {
    const x = tlPos(c.start);   // timeline.js: place in the (zoomed) window
    if (x < 0 || x > 1) return;
    const el = document.createElement("div");
    el.style.left = (x * 100).toFixed(3) + "%";
    el.title = tr("clip.seam", { k: k + 2, name: c.name, t: fmtMin(c.start) });
    box.appendChild(el);
  });
}

/** Everything cut-related on screen: red marks on the seek bar, cut-tab transcript, stats, the "cut" tags on the subtitle tab */
function renderEditViews() {
  if (!state.project) return;
  const dur = state.project.meta.duration;
  renderBarMarks();   // timeline.js: red marks and seam ticks on the seek bar

  const cutLen = state.removed.reduce((n, [a, b]) => n + (b - a), 0);
  const nCut = state.cues.filter(isCueCut).length;
  const nPause = state.pauses.filter((p) => p.on).length;
  $("#cueCount").textContent = cueCountText(nCut);
  refreshCueTimes();
  $("#clipSum").innerHTML = cutLen > 0 ? tr("clip.lenSum", { orig: fmtMin(dur), after: fmtMin(dur - cutLen) }) : tr("clip.none");
  $("#clipSub").textContent = cutLen > 0 ? tr("clip.cutStat", { len: cutLen.toFixed(1), n: nCut, p: nPause })
    : tr("clip.origLen", { orig: fmtMin(dur) });
  $("#btnRestoreAll").disabled = !(state.edit.cuts.length || state.edit.pause.on);

  const P = state.edit.pause;
  $("#btnPause").textContent = tr(P.on ? "clip.pauseRestore" : "clip.pauseBtn");
  $("#btnPause").classList.toggle("primary", !P.on);
  if (!state.words.length) $("#pauseInfo").textContent = tr("clip.needSubs");
  else if (P.on) {
    const broll = state.pauses.filter((p) => p.broll && !p.on).length;
    $("#pauseInfo").textContent = tr("clip.pauseCut", { n: nPause }) + (broll ? tr("clip.pauseBroll", { n: broll }) : "") + tr("clip.pauseToggle");
  } else {
    const seams = state.pauses.filter((p) => p.on).length;
    $("#pauseInfo").textContent = tr("clip.pauseFound", { n: computePauses(true).filter((p) => p.on).length })
      + (seams ? tr("clip.seams", { n: seams }) + tr("clip.pauseToggle") : "");
  }

  // Hint on the export tab
  const note = $("#expCutNote"), an = audioExportNote();   // audio.js: recordings mixed in
  note.classList.toggle("hidden", !cutLen && !an);
  note.textContent = (cutLen ? tr("export.cutNote", { len: cutLen.toFixed(1), after: fmtMin(dur - cutLen) }) + " " : "") + an;
  $("#srtNote").textContent = tr(cutLen ? "export.srtCut" : "export.srtNote");

  renderSegs();
  renderRange();
  renderReview();   // review.js: which suggestions are cut now
  if (clipVisible()) renderClip();
}
/** Subtitle tab head. The final-cut view hides the cut lines there (timeline.js finalCutUi), so it says how many */
function cueCountText(nCut) {
  const n = state.cues.length;
  if (!n) return tr("subs.noneHint");
  if (!finalCut.on) return tr("subs.count", { n });
  return nCut ? tr("subs.countFinal", { n: n - nCut, cut: nCut }) : tr("subs.countFinalAll", { n });
}
function fmtMin(t) {
  const m = Math.floor(t / 60), s = Math.round(t - m * 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}
function clipVisible() {
  return !$("#editor").classList.contains("hidden") && !$('[data-panel="clip"]').classList.contains("hidden");
}

/** Transcript on the cut tab: cues joined into paragraphs, pauses shown as small markers */
function renderClip() {
  const box = $("#transcript");
  if (!state.cues.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("transcript.needSubs");
    return;
  }
  // Final-cut view (timeline.js): only what is left in the cut; cut lines come back on the source view
  const fin = finalCut.on;
  const items = state.cues.flatMap((c, i) => (fin && isCueCut(c) ? [] : [{ t: c.start, i }]));
  // A pause marker sits right before the next sentence starts, so a pause spanning a cut sentence shows after that sentence.
  // With pause removal off, state.pauses only holds the seams, so those markers show alone.
  state.pauses.forEach((p) => { if (!(fin && p.on)) items.push({ t: p.b - 1e-4, p }); });
  items.sort((x, y) => x.t - y.t);
  // Vlog projects: a divider where each joined clip starts
  const clips = vlogClips();
  if (clips.length > 1) clips.forEach((clip, k) => items.push({ t: clip.start - 2e-4, clip, k }));
  items.sort((x, y) => x.t - y.t);
  const marks = reviewMarks();   // review.js: cue index -> why a pending suggestion would cut or keep it
  const frag = document.createDocumentFragment();
  let prevEnd = null;
  for (const it of items) {
    if (it.clip) {
      const el = document.createElement("div");
      el.className = "clip-sep";
      el.textContent = tr("clip.seam", { k: it.k + 1, name: it.clip.name, t: fmtMin(it.clip.start) });
      el.title = tr("clip.seamTitle");
      el.onclick = () => { video.currentTime = it.clip.start + 0.01; };
      frag.appendChild(el);
      prevEnd = null;
      continue;
    }
    if (it.p) {
      const p = it.p, el = document.createElement("span");
      el.className = "pz" + (p.on ? " on" : "") + (p.broll ? " broll" : "");
      el.textContent = `${p.on ? "✂" : "⏸"} ${p.len.toFixed(1)}s${p.broll && !p.on ? " " + tr("pause.broll") : ""}`;
      el.title = tr(p.on ? "pause.cutTitle" : "pause.keepTitle");
      el.onclick = () => togglePause(p.key, !p.on);
      frag.appendChild(el);
      continue;
    }
    const c = state.cues[it.i];
    if (prevEnd !== null && c.start - prevEnd > 1.5) frag.appendChild(Object.assign(document.createElement("span"), { className: "para-gap" }));
    prevEnd = c.end;
    const el = document.createElement("span");
    el.className = "tc" + (isCueCut(c) ? " cut" : "") + (fixes().some((k) => c.start < k.at + k.dur && c.end > k.at) ? " redub" : "") + (state.sel.has(it.i) ? " sel" : "") + (it.i === state.activeIdx ? " playing" : "")
      + (marks.has(it.i) ? (marks.get(it.i).keep ? " sug-keep" : " sug") : "");
    el.dataset.i = it.i;
    el.textContent = c.text;
    el.title = fmtTime(c.start) + (marks.has(it.i) ? " · " + marks.get(it.i).why : "");
    el.onclick = (e) => selectCue(it.i, e);
    frag.appendChild(el);
    frag.appendChild(document.createTextNode(" "));
  }
  box.replaceChildren(frag);
  updateSelInfo();
}

function selectCue(i, e) {
  clearRange();
  if (e.shiftKey && state.selAnchor >= 0) {
    const [a, b] = [Math.min(state.selAnchor, i), Math.max(state.selAnchor, i)];
    state.sel = new Set(Array.from({ length: b - a + 1 }, (_, k) => a + k));
  } else if (e.ctrlKey || e.metaKey) {
    state.sel.has(i) ? state.sel.delete(i) : state.sel.add(i);
    state.selAnchor = i;
  } else {
    state.sel = new Set([i]);
    state.selAnchor = i;
    video.currentTime = state.cues[i].start + 0.01;
  }
  updateSelClasses();
}
function updateSelClasses() {
  $$(".tc").forEach((el) => el.classList.toggle("sel", state.sel.has(+el.dataset.i)));
  updateSelInfo();
}
function updateSelInfo() {
  $("#selInfo").textContent = state.sel.size ? tr("clip.selInfo", { n: state.sel.size }) : "";
}

/** Cut / restore the selected sentences. Consecutive selections count as one block, including the gaps between them */
function setCutSel(cut) {
  const idx = [...state.sel].sort((a, b) => a - b);
  if (!idx.length) return toast(tr("toast.selectFirst"));
  snapshot(cut ? "hist.cutLines" : "hist.uncutLines", { n: idx.length });
  let cuts = state.edit.cuts;
  for (let k = 0; k < idx.length;) {
    let j = k;
    while (j + 1 < idx.length && idx[j + 1] === idx[j] + 1) j++;
    let [a, b] = runRange(idx[k], idx[j]);
    if (cut) [a, b] = bridgeNeighbors(idx[k], idx[j], a, b);
    cuts = cut ? [...cuts, [a, b]] : subtractRange(cuts, a, b);
    k = j + 1;
  }
  state.edit.cuts = mergeRanges(cuts);
  afterEdit();
}
/** When the previous / next sentence is already cut, also cut the gap in between, so no silent sliver is left between two cuts.
 *  Gaps longer than the B-roll threshold are left alone (maybe footage worth keeping); cut them by time if needed. */
function bridgeNeighbors(first, last, a, b) {
  const lim = state.edit.pause.max > 0 ? state.edit.pause.max : Infinity;
  const prev = state.cues[first - 1], next = state.cues[last + 1];
  if (prev && isCueCut(prev) && a - prev.end <= lim) a = Math.min(a, prev.end);
  if (next && isCueCut(next) && next.start - b <= lim) b = Math.max(b, next.start);
  return [a, b];
}
function toggleCutSel() {
  if (!state.sel.size) return;
  const allCut = [...state.sel].every((i) => isCueCut(state.cues[i]));
  setCutSel(!allCut);
}
function togglePause(key, on) {
  snapshot("hist.pauseOne");
  state.edit.pause.override[key] = on;
  afterEdit();
}
function afterEdit() {
  recomputeEdit();
  $$(".cue").forEach((el) => el.classList.toggle("cut", isCueCut(state.cues[+el.dataset.idx])));
  renderEditViews();
  scheduleSave();
}

/** Skip cut ranges during playback (preview of the cut result) */
function skipRemoved() {
  if (video.paused) return;
  const t = video.currentTime;
  const pv = state.preview;
  if (pv && t > pv[1] + 3) state.preview = null;
  const list = $("#skipCuts").checked || finalCut.on ? state.removed : [];
  // Jump 1.5 frames early. The browser has already queued the next frame and still shows it after the jump, so it
  // must be the last kept one: jumping one frame early flashed the cut's first frame, two frames early sometimes
  // dropped the last kept one (measured with requestVideoFrameCallback on a frame-numbered video)
  const f = projFps(), lead = f ? 1.5 / f : 0.05;
  const r = (state.preview ? [...list, state.preview] : list).find(([a, b]) => t >= a - lead && t < b - 0.03);
  if (r) video.currentTime = Math.min(r[1], video.duration || r[1]);
}

// The main loop uses requestAnimationFrame (checks every frame); rAF pauses in background tabs, so timeupdate is the fallback
video.addEventListener("timeupdate", skipRemoved);
video.addEventListener("pause", () => { state.preview = null; });
// The play button also follows the video's own events, in case the animation loop is slowed down (a background window)
for (const ev of ["play", "pause", "ended"]) video.addEventListener(ev, () => $("#btnPlay").classList.toggle("playing", !video.paused));

function fillPauseForm() {
  const P = state.edit.pause;
  $("#pMin").value = P.min;
  $("#pKeep").value = P.keep;
  $("#pMax").value = P.max;
}
for (const [id, key, lo, hi] of [["pMin", "min", 0.2, 5], ["pKeep", "keep", 0, 2], ["pMax", "max", 0, 120]]) {
  $("#" + id).addEventListener("change", (e) => {
    const v = parseFloat(e.target.value);
    if (!(v >= lo && v <= hi)) { e.target.value = state.edit.pause[key]; return toast(tr("toast.range", { lo, hi }), true); }
    snapshot("hist.pauseSet");
    state.edit.pause[key] = v;
    afterEdit();
  });
}
$("#btnPause").onclick = () => {
  if (!state.words.length) return toast(tr("toast.needWords"), true);
  snapshot(state.edit.pause.on ? "hist.pauseOff" : "hist.pauseOn");
  state.edit.pause.on = !state.edit.pause.on;
  afterEdit();
  if (state.edit.pause.on) $("#skipCuts").checked = true;
};
$("#btnCut").onclick = () => setCutSel(true);
$("#btnUncut").onclick = () => setCutSel(false);
$("#btnRestoreAll").onclick = () => {
  snapshot("hist.restoreAll");
  state.edit = { cuts: [], pause: { ...state.edit.pause, on: false, override: {} }, splits: state.edit.splits || [] };   // split points stay
  clearRange();
  afterEdit();
  toast(tr("toast.restoredAll"));
};

// ---------------------------------------------------------------------------
// Cut by time: set start/end by hand (I / O keys, or drag on the strip under the seek bar) to cut any range
// Shares edit.cuts with text cuts, so the cut list shows both kinds and each can be restored on its own
// ---------------------------------------------------------------------------
function rangeReady() { return state.range.a !== null && state.range.b !== null; }
function clearRange() {
  if (state.range.a === null && state.range.b === null) return;
  state.range = { a: null, b: null };
  renderRange();
}
function setRange(a, b) {
  state.range = { a, b };
  if (state.sel.size) { state.sel.clear(); updateSelClasses(); }
  renderRange();
}
function setRangeEnd(which) {
  if (!state.project) return;
  // On whole frames, both including the frame on screen: I starts the range at its start, O ends it after it
  const f = projFps(), t = f ? (frameAt(video.currentTime) + (which === "b" ? 1 : 0)) / f : video.currentTime;
  let { a, b } = state.range;
  if (which === "a") { a = t; if (b !== null && b <= a) b = null; }
  else { b = t; if (a !== null && a >= b) a = null; }
  setRange(a, b);   // shown on the timeline tool bar
}
/** Is the selected range already cut in full? (if so, Delete = restore) */
function rangeIsCut() {
  const { a, b } = state.range;
  return overlapLen(state.cutsMerged, a, b) >= (b - a) - 0.01;
}
function toggleRangeCut() {
  if (!rangeReady()) return toast(tr("toast.rangeFirst"), true);
  const { a, b } = state.range;
  if (b - a < (projFps() ? 0.5 / projFps() : 0.04)) return toast(tr("toast.rangeShort"), true);   // one frame is enough
  snapshot(rangeIsCut() ? "hist.rangeRestore" : "hist.rangeCut", { a: fmtTime(a), b: fmtTime(b) });
  const restore = rangeIsCut(), len = tlX(b) - tlX(a);   // final-cut view: a range over a join only takes out what is shown
  state.edit.cuts = restore ? mergeRanges(subtractRange(state.edit.cuts, a, b)) : mergeRanges([...state.edit.cuts, [a, b]]);
  state.range = { a: null, b: null };
  afterEdit();
  if (!restore) { $("#skipCuts").checked = true; video.currentTime = Math.max(0, a - 0.01); }
  toast(tr(restore ? "toast.restoredSec" : "toast.cutSec", { s: len.toFixed(1) }));
}

function renderRange() {
  if (!state.project) return;
  const { a, b } = state.range, f = projFps();
  placeRangeMark();   // timeline.js
  // On the timeline tool bar: short text, the whole of it in the tooltip; times in the time of the view
  const info = $("#rangeInfo"), btn = $("#btnRangeCut");
  const ready = rangeReady(), cut = ready && rangeIsCut();
  if (ready) {
    const xa = tlX(a), xb = tlX(b);
    info.textContent = tr("range.short", { len: (xb - xa).toFixed(2) }) + (f ? tr("range.frames", { n: Math.round((xb - xa) * f) }) : "");
    setTitle(info, tr("range.info", { a: fmtTime(xa), b: fmtTime(xb), len: (xb - xa).toFixed(2) }));
  } else {
    info.textContent = a !== null ? tr("range.startShort", { t: fmtTime(tlX(a)) }) :
      b !== null ? tr("range.endShort", { t: fmtTime(tlX(b)) }) : tr("clip.noRange");
    setTitle(info, a !== null ? tr("range.startOnly", { t: fmtTime(tlX(a)) }) : b !== null ? tr("range.endOnly", { t: fmtTime(tlX(b)) }) : "");
  }
  info.classList.toggle("is-cut", cut);
  btn.classList.toggle("restore", cut);   // red scissors to cut, blue arrow to restore
  $("use", btn).setAttribute("href", cut ? "#i-restore" : "#i-cut");
  setTitle(btn, tr(cut ? "clip.rangeRestoreTitle" : "clip.rangeCutTitle"));
  btn.disabled = !ready;
  $("#btnRangePlay").disabled = !ready;
  $$("#segList .seg").forEach((el) => el.classList.toggle("sel", ready &&
    Math.abs(+el.dataset.a - a) < 1e-3 && Math.abs(+el.dataset.b - b) < 1e-3));
}

/** The cut list (text cuts + time cuts; pause removal is managed by the markers in the transcript) */
function renderSegs() {
  const segs = state.cutsMerged;
  $("#segCount").textContent = segs.length;
  $("#segCount").classList.toggle("hidden", !segs.length);
  $("#segEmpty").classList.toggle("hidden", !!segs.length);
  const list = $("#segList");
  list.replaceChildren(...segs.map(([a, b]) => {
    const row = document.createElement("div");
    row.className = "seg";
    row.dataset.a = a; row.dataset.b = b;
    row.innerHTML = `<span>${fmtTime(a)} → ${fmtTime(b)}</span><span class="len">${tr("seg.len", { s: (b - a).toFixed(1) })}</span>` +
      `<button class="btn ghost small icon" title="${tr("seg.restore")}"><svg class="ic"><use href="#i-restore"/></svg></button>`;
    row.onclick = () => { setRange(a, b); video.currentTime = a; };
    row.querySelector("button").onclick = (e) => {
      e.stopPropagation();
      snapshot("hist.rangeRestore", { a: fmtTime(a), b: fmtTime(b) });
      state.edit.cuts = mergeRanges(subtractRange(state.edit.cuts, a, b));
      clearRange();
      afterEdit();
      toast(tr("toast.restoredSec", { s: (b - a).toFixed(1) }));
    };
    return row;
  }));
}

// Strip under the seek bar: drag = select a range; drag the end of a red mark = move that end of the cut, on whole frames
// (timeline.js); click a red mark = select that cut piece; click empty space = seek
(() => {
  const strip = $("#cutStrip");
  strip.addEventListener("mousemove", (e) => {
    if (!e.buttons) strip.style.cursor = state.project && cutEdgeAt(e.clientX) ? "ew-resize" : "";
  });
  strip.addEventListener("mousedown", (e) => {
    if (!state.project || e.button !== 0) return;
    e.preventDefault();
    const start = frameEdge(tlTimeAt(e.clientX)), startX = e.clientX, edge = cutEdgeAt(e.clientX);
    let moved = false, base = null;
    tl.busy = true;   // the zoomed window stays put while dragging
    const move = (ev) => {
      if (!moved && Math.abs(ev.clientX - startX) < 3) return;
      if (!moved && edge) { snapshot("hist.cutEdge"); base = bakeCutPiece(edge.seg); }
      moved = true;
      const t = frameEdge(tlTimeAt(ev.clientX));
      if (edge) dragCutEdge(edge, t, base);
      else {
        setRange(Math.min(start, t), Math.max(start, t));
        video.currentTime = t;
      }
    };
    const up = () => {
      tl.busy = false;
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      if (moved) {
        if (edge) afterEdit();   // a new range shows on the timeline tool bar, whatever tab is open
        return;
      }
      // Final-cut view: no cut part is shown, so a click only moves the playhead
      const seg = !finalCut.on && state.cutsMerged.find(([a, b]) => start >= a && start <= b);
      if (seg) { setRange(seg[0], seg[1]); video.currentTime = seg[0]; }
      else if (hasPieces()) {   // split into pieces (timeline.js): select the piece, Delete cuts it
        const [a, b] = pieceAt(start);
        setRange(a, b);
        video.currentTime = start;
      } else {
        video.currentTime = start;
        if (!finalCut.on && state.removed.some(([a, b]) => start >= a && start <= b)) toast(tr("toast.pauseCutHere"));
      }
    };
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });
})();

// ---------------------------------------------------------------------------
// Hover help. A small ? shows the note next to it (kept hidden in the page); anything with a title gets the same quick,
// styled tooltip instead of the browser's slow one. While the mouse is on it the title is parked in data-tip, so the
// browser does not show its own as well.
// ---------------------------------------------------------------------------
const tipPop = document.createElement("div");
tipPop.className = "tip-pop hidden";
document.body.appendChild(tipPop);
let tipFor = null, tipTimer = 0;
function showTip(el) {
  if (!el.isConnected) return;
  const note = el.classList.contains("tip") && el.dataset.note && $("#" + el.dataset.note);
  if (note) tipPop.innerHTML = note.innerHTML;
  else tipPop.textContent = el.dataset.tip || "";
  if (!tipPop.textContent.trim()) return;
  tipPop.classList.remove("hidden");
  // Below the element, or above it when there is no room; kept inside the window
  const r = el.getBoundingClientRect(), w = tipPop.offsetWidth, h = tipPop.offsetHeight;
  const top = r.bottom + 6 + h > innerHeight - 6 ? Math.max(6, r.top - h - 6) : r.bottom + 6;
  tipPop.style.top = top + "px";
  tipPop.style.left = Math.min(innerWidth - w - 6, Math.max(6, r.left + r.width / 2 - w / 2)) + "px";
}
function hideTip() {
  clearTimeout(tipTimer);
  tipPop.classList.add("hidden");
  if (tipFor) {
    if (!tipFor.hasAttribute("title") && tipFor.dataset.tip) tipFor.title = tipFor.dataset.tip;
    delete tipFor.dataset.tip;
  }
  tipFor = null;
}
/** Change a tooltip, also while it is showing */
function setTitle(el, text) {
  if (el !== tipFor) { el.title = text; return; }
  el.dataset.tip = text;
  if (!tipPop.classList.contains("hidden")) showTip(el);
}
document.addEventListener("mouseover", (e) => {
  const el = e.target.closest && e.target.closest(".tip[data-note], [title]");
  if (el === tipFor) return;
  hideTip();
  if (!el) return;
  tipFor = el;
  if (el.hasAttribute("title")) { el.dataset.tip = el.title; el.removeAttribute("title"); }
  tipTimer = setTimeout(() => showTip(el), el.classList.contains("tip") ? 0 : 350);
});
document.addEventListener("mousedown", hideTip, true);   // clicking or dragging: it would only be in the way
window.addEventListener("scroll", hideTip, true);
$$(".tip").forEach((b) => { b.onclick = (e) => { e.preventDefault(); showTip(b); }; });   // touch screens

// Cut tab tools: one open at a time (AI suggestions / pause removal / cut list). Clicking the open one, or the arrow,
// folds them away so the transcript gets the room; remembered for next time.
function setClipTool(name) {
  $$("#clipTools [data-tool]").forEach((b) => b.classList.toggle("on", b.dataset.tool === name));
  $$("#toolBody .tool").forEach((sec) => sec.classList.toggle("hidden", sec.dataset.tool !== name));
  $("#toolBody").classList.toggle("hidden", !name);
  $("#clipTools").classList.toggle("folded", !name);
  localStorage.setItem("clipTool", name);
  if (name) localStorage.setItem("clipToolLast", name);
  fitToolTabs();
}
/** Tab names that don't fit: the tabs not in use show only their icon (the name is in their tooltip) */
function fitToolTabs() {
  const nav = $("#clipTools");
  nav.classList.remove("compact");
  if ([...nav.querySelectorAll("button > span:not(.badge)")].some((s) => s.scrollWidth > s.clientWidth + 1)) nav.classList.add("compact");
}
new ResizeObserver(fitToolTabs).observe($("#clipTools"));
$$("#clipTools [data-tool]").forEach((b) => { b.onclick = () => setClipTool(b.classList.contains("on") ? "" : b.dataset.tool); });
$("#btnToolFold").onclick = () => setClipTool($("#clipTools").classList.contains("folded") ? localStorage.getItem("clipToolLast") || "ai" : "");
setClipTool(localStorage.getItem("clipTool") ?? "ai");

// Divider between the tools and the transcript: drag it to choose how tall the tools may get. Kept as a share of the
// panel, so it follows the window size. Dragging it to the top, or a double-click, folds the tools away; dragging it
// down while folded opens the last tool again. The tools never grow past their content, and the transcript keeps 120 px.
function applyToolHeight() {
  const pct = +localStorage.getItem("clipToolPct");
  $("#toolBody").style.maxHeight = pct > 0 ? pct + "%" : "";
}
$("#toolSplit").addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  const split = e.currentTarget, body = $("#toolBody"), panel = body.parentElement;
  const y0 = e.clientY;
  let start = body.offsetHeight, room = 0, h = start, moved = false;
  split.setPointerCapture(e.pointerId);
  split.onpointermove = (ev) => {
    const dy = ev.clientY - y0;
    if (!moved) {
      if (Math.abs(dy) < 3) return;   // a plain click (or the first half of a double-click) changes nothing
      moved = true;
      split.classList.add("drag");
      document.body.classList.add("resizing");
      if (body.classList.contains("hidden")) {
        setClipTool(localStorage.getItem("clipToolLast") || "ai");
        body.style.maxHeight = "0px";
        start = 0;
      }
      room = Math.max(0, body.offsetHeight + $("#transcript").offsetHeight - 120);
    }
    h = Math.min(room, Math.max(0, start + dy));
    body.style.maxHeight = h + "px";
  };
  split.onpointerup = split.onpointercancel = () => {
    split.onpointermove = split.onpointerup = split.onpointercancel = null;
    split.classList.remove("drag");
    document.body.classList.remove("resizing");
    if (!moved) return;
    if (h < 40) {
      applyToolHeight();
      setClipTool("");
      return;
    }
    const cs = getComputedStyle(panel);
    const inner = panel.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    localStorage.setItem("clipToolPct", ((h / inner) * 100).toFixed(1));
    applyToolHeight();
  };
});
$("#toolSplit").ondblclick = () => $("#btnToolFold").click();
applyToolHeight();
$("#btnIn").onclick = () => setRangeEnd("a");
$("#btnOut").onclick = () => setRangeEnd("b");
$("#btnRangeCut").onclick = toggleRangeCut;
$("#btnRangePlay").onclick = () => {
  if (!rangeReady()) return;
  const { a, b } = state.range;
  // Range not cut yet: skip it temporarily while previewing, to hear whether the result flows
  state.preview = rangeIsCut() ? null : [a, b];
  video.currentTime = Math.max(0, a - 2);
  video.play();
};

// ---------------------------------------------------------------------------
// Style panel
// ---------------------------------------------------------------------------
// Form controls <-> style fields (style stores relative proportions, same as subtitle.py)
/** A slider with a number box after it (span.num > input[type=number]): drag the one or type in the other. The box
 *  takes values past the slider's ends, within its data-min / data-max (the slider then sits at its end). onValue(v)
 *  gets each new number; the returned show(v) puts a value into both without calling onValue. Also used by cover.js. */
function linkNum(range, onValue) {
  const box = range.nextElementSibling.querySelector("input");
  const lo = +(box.dataset.min ?? range.min), hi = +(box.dataset.max ?? range.max);
  const tidy = (v) => Math.round(v * 100) / 100;
  const show = (v) => { range.value = v; box.value = tidy(v); };
  range.addEventListener("input", () => { box.value = range.value; onValue(+range.value); });
  box.addEventListener("input", () => {   // while typing: take it once it's a number in range
    const v = +box.value;
    if (box.value !== "" && v >= lo && v <= hi) { range.value = v; onValue(v); }
  });
  box.addEventListener("change", () => {  // on Enter / leaving the box: clamp what was typed
    const v = box.value === "" || isNaN(+box.value) ? +range.value : Math.min(hi, Math.max(lo, +box.value));
    show(v);
    onValue(v);
  });
  return show;
}

const styleFields = {
  stSize: { get: (s) => Math.round(s.font_size * 1080), set: (s, v) => (s.font_size = v / 1080) },
  stOutline: { get: (s) => Math.round(s.outline * 100), set: (s, v) => (s.outline = v / 100) },
  stShadow: { get: (s) => Math.round((s.shadow || 0) * 100), set: (s, v) => (s.shadow = v / 100) },
  stMargin: { get: (s) => Math.round(s.margin_bottom * 100), set: (s, v) => (s.margin_bottom = v / 100) },
  stEnScale: { get: (s) => Math.round((s.en_scale ?? 0.7) * 100), set: (s, v) => (s.en_scale = v / 100) },
  stBoxOpacity: {
    get: (s) => Math.round((1 - (s.box_alpha ?? 128) / 255) * 100),
    set: (s, v) => (s.box_alpha = Math.round(255 * (1 - v / 100))),
  },
};

function fillStyleForm() {
  const st = state.style;
  $("#stPreset").innerHTML = `<option value="">${tr("style.custom")}</option>` +
    Object.keys(state.meta.styles).map((n) => `<option>${n}</option>`).join("");
  // Fonts: Chinese display name in the Chinese UI, the font's own (English) name otherwise
  $("#stFont").innerHTML = state.meta.fonts
    .map((f) => `<option value="${f.name}">${LANG === "zh" ? f.label : f.name}</option>`).join("");
  if (!state.meta.fonts.some((f) => f.name === st.font)) {
    $("#stFont").insertAdjacentHTML("beforeend", `<option value="${st.font}">${st.font}</option>`);
  }
  $("#stFont").value = st.font;
  $("#stBold").checked = !!st.bold;
  $("#stColor").value = st.color;
  $("#stOutlineColor").value = st.outline_color;
  $("#stBoxColor").value = st.box_color || "#000000";
  $("#stBox").checked = !!st.box;
  $("#stLang").value = st.lang || "zh";
  syncLangRows();
  for (const [id, f] of Object.entries(styleFields)) styleNums[id](f.get(st));
  syncBoxRows();
}
/** English size only when English shows; which line is on top only for bilingual subtitles */
function syncLangRows() {
  const lang = state.style.lang || "zh";
  $$(".en-on").forEach((e) => e.classList.toggle("hidden", lang === "zh"));
  $$(".both-on").forEach((e) => e.classList.toggle("hidden", lang !== "both"));
  $$("#stEnFirst button").forEach((b) => b.classList.toggle("on", (b.dataset.top === "en") === !!state.style.en_first));
}
function syncBoxRows() {
  const on = $("#stBox").checked;
  $$(".box-on").forEach((e) => e.classList.toggle("hidden", !on));
  $$(".box-off").forEach((e) => e.classList.toggle("hidden", on));
  $("#lblOutline").textContent = tr(on ? "style.boxPad" : "style.outline");
}
function styleChanged() {
  $("#stPreset").value = "";
  scheduleSave();
}
/** Before a style change: an undo step (history.js); changes to one field in a row are one step */
function styleSnap(key, label = "hist.style", args = null) {
  histPush("style", label, { key: key && "st:" + key, args });
}
function styleState() { return JSON.stringify(state.style); }
function restoreStyle(str) {
  state.style = JSON.parse(str);
  fillStyleForm();
  renderCues();   // which subtitles show is part of the style
  scheduleSave();
}
// Each slider and its number box (linkNum); fillStyleForm shows the values through styleNums
const styleNums = {};
for (const [id, f] of Object.entries(styleFields)) {
  styleNums[id] = linkNum($("#" + id), (v) => { styleSnap(id); f.set(state.style, v); styleChanged(); });
}
$("#stFont").onchange = (e) => { styleSnap("font"); state.style.font = e.target.value; styleChanged(); };
$("#stBold").onchange = (e) => { styleSnap("bold"); state.style.bold = e.target.checked; styleChanged(); };
$("#stColor").oninput = (e) => { styleSnap("color"); state.style.color = e.target.value; styleChanged(); };
$("#stOutlineColor").oninput = (e) => { styleSnap("outlineColor"); state.style.outline_color = e.target.value; styleChanged(); };
$("#stBoxColor").oninput = (e) => { styleSnap("boxColor"); state.style.box_color = e.target.value; styleChanged(); };
$("#stBox").onchange = (e) => {
  styleSnap("box");
  state.style.box = e.target.checked;
  if (state.style.box && state.style.box_alpha === undefined) state.style.box_alpha = 96;
  syncBoxRows();
  styleChanged();
};
// Which subtitles show is part of the project, not of the look: presets neither set nor store it
$("#stLang").onchange = (e) => {
  styleSnap("lang", "hist.styleLang");
  state.style.lang = e.target.value;
  syncLangRows();
  if (e.target.value !== "zh" && !hasEnglish()) toast(tr("style.langNoEn"));
  renderCues();
  scheduleSave();
};
$$("#stEnFirst button").forEach((b) => {
  b.onclick = () => {
    styleSnap("enFirst", "hist.styleLang");
    state.style.en_first = b.dataset.top === "en";
    syncLangRows();
    scheduleSave();   // the preview follows on its next frame (renderOverlay compares the style)
  };
});
$("#stPreset").onchange = (e) => {
  const p = state.meta.styles[e.target.value];
  if (!p) return;
  styleSnap("", "hist.stylePreset", { name: e.target.value });
  state.style = { ...p, lang: state.style.lang, en_first: state.style.en_first, en_scale: p.en_scale ?? state.style.en_scale };
  delete state.style["说明"];
  fillStyleForm();
  $("#stPreset").value = e.target.value;
  scheduleSave();
};
$("#btnSavePreset").onclick = async () => {
  const name = prompt(tr("style.presetName"));
  if (!name) return;
  const { lang, en_first, ...look } = state.style;
  await api(`/api/styles/${encodeURIComponent(name)}`, { method: "PUT", json: look });
  state.meta = await api("/api/meta");
  fillStyleForm();
  $("#stPreset").value = name;
  toast(tr("toast.presetSaved"));
};

// ---------------------------------------------------------------------------
// Exact preview: the backend renders the current frame with FFmpeg
// ---------------------------------------------------------------------------
$("#btnExact").onclick = async () => {
  video.pause();
  const m = $("#exactModal"), img = $("#exactImg");
  m.classList.remove("hidden");
  $("#exactSpin").classList.remove("hidden");
  img.removeAttribute("src");
  try {
    const blob = await api(`/api/projects/${state.project.id}/frame`, {
      json: { t: stillTime(), cues: state.cues, style: state.style },
    });
    img.src = URL.createObjectURL(blob);
  } catch (e) {
    toast(e.message, true);
    m.classList.add("hidden");
  } finally {
    $("#exactSpin").classList.add("hidden");
  }
};

/** Where FFmpeg should seek for the frame on screen: a quarter frame before its start, since the seek keeps the first
 *  frame at or after that time (the raw playhead is often inside the frame, which would give the next one) */
function stillTime() {
  const f = projFps();
  return f ? Math.max(0, (frameAt(video.currentTime) - 0.25) / f) : video.currentTime;
}
/** Save the frame on screen as a full-size PNG of the original, for a cover. subs: with the subtitle drawn in */
async function saveStill(subs) {
  if (!state.project) return;
  video.pause();
  if (subs) await saveNow();   // the server draws the saved subtitles and style
  location.href = `/api/projects/${state.project.id}/still?t=${stillTime().toFixed(4)}&subs=${subs ? 1 : 0}&lang=${LANG}`;
}
$("#btnStill").onclick = () => saveStill(false);
$("#btnExactSave").onclick = () => saveStill(true);

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------
// SRT download. With cuts there are two versions, so ask: the final cut (only the kept lines, timed to the cut video,
// matching the exported video) or the original (every line, timed to the source video)
$("#btnSrt").addEventListener("click", async (e) => {
  e.preventDefault();
  if (state.removed.length) return $("#srtModal").classList.remove("hidden");
  await saveNow();
  location.href = $("#btnSrt").href;
});
$$("#srtModal .srt-opt").forEach((a) => a.addEventListener("click", async (e) => {
  e.preventDefault();
  $("#srtModal").classList.add("hidden");
  await saveNow();
  location.href = a.href;
}));
$("#btnExport").onclick = async () => {
  const burn = $("#expBurn").checked;
  if (burn && !state.cues.length) return toast(tr("toast.noSubsBurn"), true);
  if (!burn && !state.removed.length && !audioExportNote()) return toast(tr("toast.nothingToExport"), true);
  const btn = $("#btnExport");
  btn.disabled = true;
  $("#expDone").classList.add("hidden");
  try {
    await saveNow();
    const mode = $('input[name="mode"]:checked').value;
    const job = await api(`/api/projects/${state.project.id}/export`, { json: { mode, burn } });
    const done = await watchJob(job.id, $("#expJob"));
    $("#expDone").classList.remove("hidden");
    $("#btnDownload").href = `/api/projects/${state.project.id}/output?v=${Date.now()}`;
    toast(done.message);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
};
$("#btnReveal").onclick = () => api(`/api/projects/${state.project.id}/reveal`, { method: "POST" });

// ---------------------------------------------------------------------------
// Tabs, dialogs, hotwords
// ---------------------------------------------------------------------------
$$(".tab").forEach((t) => (t.onclick = () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
  $$(".panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== t.dataset.tab));
  if (t.dataset.tab === "clip") renderClip();
  if ((t.dataset.tab === "cover") !== CV.on) coverShow(t.dataset.tab === "cover");   // cover.js
  if (t.dataset.tab === "publish") pubShow();   // publish.js
}));
$$("[data-close]").forEach((b) => (b.onclick = () => b.closest(".modal").classList.add("hidden")));
$$(".modal").forEach((m) => m.addEventListener("click", (e) => { if (e.target === m) m.classList.add("hidden"); }));

$("#btnHotwords").onclick = async () => {
  const d = await api("/api/hotwords");
  $("#hotText").value = d.hotwords;
  $("#corrText").value = d.corrections;
  $("#hotModal").classList.remove("hidden");
};
$("#btnHotSave").onclick = async () => {
  await api("/api/hotwords", { method: "PUT", json: { hotwords: $("#hotText").value, corrections: $("#corrText").value } });
  $("#hotModal").classList.add("hidden");
  toast(tr("toast.saved"));
};
$("#goHome").onclick = async () => { if (state.project) { await saveNow(); await coverFlush(); await pubFlush(); } showHome(); };

// Settings: interface language. Switching saves pending edits and reloads, so every text is rebuilt in the new language.
$("#langSelect").innerHTML = Object.entries(LANGS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
$("#langSelect").value = LANG;
$("#langSelect").onchange = async (e) => {
  if (state.project) await saveNow();
  localStorage.setItem("lang", e.target.value);
  location.reload();
};
$("#btnSettings").onclick = () => $("#settingsModal").classList.remove("hidden");

async function refreshModel() {
  const m = await api("/api/meta");
  state.meta = m;
  const pill = $("#modelPill");
  const known = ["idle", "loading", "ready", "error"].includes(m.model);
  pill.textContent = known ? tr(`model.${m.model}`) : m.model;
  pill.className = "pill " + (m.model === "ready" ? "ready" : m.model === "loading" ? "loading" : "");
  return m;
}

window.addEventListener("beforeunload", () => {
  // Before the page closes, send unsaved changes (keepalive keeps the request from being cancelled)
  if (!state.project || !state.saveTimer) return;
  fetch(`/api/projects/${state.project.id}`, {
    method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" },
    body: JSON.stringify(savePayload()),
  });
});

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------
(async function init() {
  // Wait until the scripts after this one (timeline.js, library.js, ...) have run too. Each may first ask the server
  // whether it changed (Cache-Control: no-cache), so the fetch below could otherwise finish before them, and opening
  // the project in the address failed on a missing function
  if (document.readyState === "loading") await new Promise((r) => document.addEventListener("DOMContentLoaded", r, { once: true }));
  await refreshModel();
  const poll = setInterval(async () => {
    const m = await refreshModel();
    if (m.model === "ready" || m.model === "error") clearInterval(poll);
  }, 3000);
  const pid = location.hash.slice(1);
  if (pid.startsWith("lib/")) {
    try { await openLibrary(pid.slice(4)); } catch { showHome(); }
  } else if (pid.startsWith("ref/")) {
    try { await openReference(pid.slice(4)); } catch { showHome(); }
  } else if (pid.startsWith("tpl/")) {
    try { await openTemplate(pid.slice(4)); } catch { showHome(); }
  } else if (pid.startsWith("vlog/")) {
    try { await openVlog(pid.slice(5)); } catch { showHome(); }
  } else if (pid.startsWith("plan/")) {
    const [lid, planId] = pid.slice(5).split("/");
    try { await openPlan(lid, planId); } catch { showHome(); }
  } else if (pid) {
    try { await openProject(pid); } catch { showHome(); }
  } else {
    showHome();
  }
  requestAnimationFrame(loop);
})();
