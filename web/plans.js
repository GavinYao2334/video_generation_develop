/* Edit plans: the "Plan a video" dialog on a footage batch, the list of a batch's plans, and the storyboard
 * (one row per segment, editable, with a shot picker, a per-segment rewrite and a continuous preview).
 * Loaded after app.js, library.js and templates.js and uses their helpers ($, $$, api, toast, watchJob, tr, lib,
 * openLibrary, kfUrl-style URLs, fmtSec, shotSearchText). */
"use strict";

const plan = {
  lib: null,        // library.json of the batch the open plan belongs to
  data: null,       // the plan (versions carry their current checks)
  v: 0,             // version shown
  saveTimer: null,
  play: null,       // preview state {i, timer}
  pick: null,       // shot picker: {k: segment index to replace, or -1 to add}
};
const ANGLE_KEYS = ["steady", "selling", "mood"];

// ---------------------------------------------------------------------------
// On the batch page: plans list and the "Plan a video" dialog
// ---------------------------------------------------------------------------
async function loadPlans() {
  const box = $("#libPlans");
  if (!lib.data) return;
  const lid = lib.data.id;
  let list = [];
  try {
    list = await api(`/api/libraries/${lid}/plans`);
  } catch { /* shown as empty */ }
  if (!lib.data || lib.data.id !== lid) return;
  box.innerHTML = "";
  box.classList.toggle("hidden", !list.length);
  if (!list.length) return;
  const label = document.createElement("span");
  label.className = "hint";
  label.textContent = tr("plan.listLabel");
  box.appendChild(label);
  for (const p of list) {
    const chip = document.createElement("span");
    chip.className = "src-chip plan-chip";
    chip.innerHTML = "<b></b><span></span><button>✕</button>";
    $("b", chip).textContent = p.title;
    $("span", chip).textContent = tr("plan.chipMeta", { dur: p.duration, tpl: p.template_name, n: p.versions });
    chip.onclick = () => openPlan(lid, p.id).catch((e) => toast(e.message, true));
    $("button", chip).title = tr("plan.delete");
    $("button", chip).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("plan.deleteConfirm", { name: p.title }))) return;
      await api(`/api/libraries/${lid}/plans/${p.id}`, { method: "DELETE" }).catch((err) => toast(err.message, true));
      loadPlans();
    };
    box.appendChild(chip);
  }
}

async function openPlanDialog(brief = null) {
  const d = lib.data;
  if (!d) return;
  let tpls;
  try {
    tpls = await api("/api/templates");
  } catch (e) {
    return toast(e.message, true);
  }
  if (!tpls.length) return toast(tr("plan.noTemplates"), true);
  const sel = $("#pfTemplate");
  sel.innerHTML = "";
  for (const t of tpls) sel.add(new Option(`${t.name} · ${tr("tpl.meta", { n: t.shot_count, dur: t.duration, s: t.sections })}`, t.id));
  sel.onchange = () => { $("#pfDuration").value = Math.round(tpls.find((t) => t.id === sel.value).duration); };
  if (brief && tpls.some((t) => t.id === brief.template)) {
    sel.value = brief.template;
    $("#pfDuration").value = brief.duration;
    $("#pfPlatform").value = brief.platform;
    $("#pfHighlights").value = brief.highlights;
    $("#pfTone").value = brief.tone;
    $("#pfVersions").value = String(brief.versions);
  } else {
    sel.onchange();
    $("#pfVersions").value = "2";
  }
  const kept = d.shots.filter((s) => s.status === "keep");
  const tagged = kept.filter((s) => s.tags).length;
  const lines = [tr("plan.noteShots", { n: tagged, must: kept.filter((s) => s.must && s.tags).length })];
  if (kept.length > tagged) lines.push(tr("plan.noteUntagged", { n: kept.length - tagged }));
  lines.push(tr("plan.noteAngles"));
  $("#pfNote").textContent = lines.join(" ");
  $("#planModal").classList.remove("hidden");
}

function readBrief() {
  return {
    template: $("#pfTemplate").value, duration: +$("#pfDuration").value || 30, platform: $("#pfPlatform").value,
    highlights: $("#pfHighlights").value.trim(), tone: $("#pfTone").value.trim(), versions: +$("#pfVersions").value,
  };
}

/** Estimate, confirm, run the job, then open the new plan. */
async function makePlan(lid, brief) {
  try {
    const est = await api(`/api/libraries/${lid}/plans/estimate`, { json: brief });
    const tokens = (est.prompt + est.completion).toLocaleString("en");
    const lines = [tr("plan.confirm", { n: est.versions, model: est.model, shots: est.shots })];
    lines.push(est.cost != null ? tr("und.estCost", { tokens, cost: est.cost.toFixed(2) }) : tr("und.estTokens", { tokens }));
    if (!confirm(lines.join("\n"))) return;
    $("#planModal").classList.add("hidden");
    const job = await api(`/api/libraries/${lid}/plans`, { json: brief });
    await followPlan(lid, job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Show a running plan job on the batch page; when it ends, open the new plan (if the batch is still open). */
async function followPlan(lid, jid) {
  const here = () => lib.data && lib.data.id === lid;
  $("#btnUndStop").classList.remove("hidden");
  $("#btnUndStop").disabled = false;
  $("#btnPlan").disabled = $("#btnUnderstand").disabled = true;
  try {
    const done = await watchJob(jid, $("#libJob"));
    if (!here()) return;
    $("#libJob").classList.add("hidden");
    toast(done.message);
    if (done.result) await openPlan(lid, done.result);
    else loadPlans();
  } catch (e) {
    if (here()) toast(e.message, true);
  } finally {
    $("#btnUndStop").classList.add("hidden");
    $("#btnPlan").disabled = $("#btnUnderstand").disabled = false;
  }
}

$("#btnPlan").onclick = () => openPlanDialog();
$("#btnPlanGo").onclick = () => { if (lib.data) makePlan(lib.data.id, readBrief()); };

// ---------------------------------------------------------------------------
// Storyboard page
// ---------------------------------------------------------------------------
async function openPlan(lid, pid) {
  const [l, p] = await Promise.all([api(`/api/libraries/${lid}`), api(`/api/libraries/${lid}/plans/${pid}`)]);
  closePlan();
  closeLibrary();
  closeReference();
  plan.lib = l;
  plan.data = p;
  plan.v = 0;
  $("#home").classList.add("hidden");
  $("#editor").classList.add("hidden");
  $("#planPage").classList.remove("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", `#plan/${lid}/${pid}`);
  renderPlan();
  if (l.render_job) followRender(lid, l.render_job);
}

function closePlan() {
  flushPlanSave();
  stopPreview();
  plan.lib = plan.data = null;
  $("#planPage").classList.add("hidden");
  $("#planJob").classList.add("hidden");
}

const pver = () => plan.data.versions[plan.v];
const pshot = (id) => plan.lib.shots.find((s) => s.id === id);
const planKf = (s) => `/api/libraries/${plan.lib.id}/kf/${s.keyframes[Math.min(1, s.keyframes.length - 1)].split("/").pop()}`;

function renderPlan() {
  const p = plan.data;
  $("#planInfo").textContent = tr("plan.info", { tpl: p.template_name, dur: p.brief.duration, lib: plan.lib.name });
  const tabs = $("#planTabs");
  tabs.innerHTML = "";
  p.versions.forEach((ver, v) => {
    const b = document.createElement("button");
    b.className = "vtab" + (v === plan.v ? " on" : "");
    b.textContent = tr("plan.versionTab", { i: v + 1, angle: tr(`plan.angle.${ver.angle || ANGLE_KEYS[v]}`) });
    b.onclick = () => { flushPlanSave(); stopPreview(); plan.v = v; renderPlan(); };
    tabs.appendChild(b);
  });
  const ver = pver();
  $("#pvTitle").value = ver.title;
  $("#pvTags").value = (ver.hashtags || []).map((h) => "#" + h).join(" ");
  $("#btnOpenProject").classList.toggle("hidden", !ver.project_exists);
  renderPlanSegs();
  renderChecks();
}

function renderChecks() {
  const ver = pver();
  const box = $("#pvChecks");
  box.innerHTML = "";
  const checks = ver.checks || [];
  if (!checks.length) {
    box.innerHTML = '<span class="chk ok"></span>';
    $(".chk", box).textContent = tr("plan.checksOk");
  }
  for (const c of checks) {
    const el = document.createElement("div");
    el.className = "chk " + c.level;
    el.textContent = c.text;
    box.appendChild(el);
  }
  const total = ver.segments.reduce((a, s) => a + Math.max(0, s.out - s.in), 0);
  $("#pvSum").textContent = tr("plan.sum", { n: ver.segments.length, total: total.toFixed(1), target: plan.data.brief.duration });
  $$(".seg-row", $("#pvSegs")).forEach((row, k) => {
    row.classList.toggle("has-error", checks.some((c) => c.seg === k && c.level === "error"));
    row.classList.toggle("has-warn", checks.some((c) => c.seg === k && c.level === "warn"));
    $(".sr-dur", row).textContent = `${Math.max(0, ver.segments[k].out - ver.segments[k].in).toFixed(1)}s`;
  });
}

function renderPlanSegs() {
  const box = $("#pvSegs");
  box.innerHTML = "";
  pver().segments.forEach((seg, k) => box.appendChild(segRowEl(seg, k)));
}

function segRowEl(seg, k) {
  const el = document.createElement("div");
  el.className = "seg-row";
  el.innerHTML = `<div class="sr-idx"></div><div class="sr-media"><img alt=""><span class="sr-play">▶</span></div>
    <div class="sr-main">
      <div class="sr-head"><input class="sr-role"><span class="sr-shot"></span>
        <label class="inline"><span></span><input type="number" class="sr-in" step="0.1" min="0"></label>
        <label class="inline"><span></span><input type="number" class="sr-out" step="0.1" min="0"></label>
        <span class="sr-dur"></span><select class="sr-audio"><option value="mute"></option><option value="original"></option></select></div>
      <div class="sr-desc"></div>
      <div class="sr-fields"><label></label><textarea class="sr-cap" rows="1"></textarea><label></label><input class="sr-ov"></div>
    </div>
    <div class="sr-actions"><button class="btn ghost small sr-swap"></button><button class="btn ghost small sr-regen"></button>
      <span><button class="btn ghost small icon sr-up">↑</button><button class="btn ghost small icon sr-down">↓</button><button class="btn ghost small icon sr-del">✕</button></span></div>`;
  const s = pshot(seg.shot);
  $(".sr-idx", el).textContent = k + 1;
  if (s) $("img", el).src = planKf(s);
  $(".sr-role", el).value = seg.role;
  $(".sr-role", el).placeholder = tr("plan.role");
  const src = s && plan.lib.sources.find((x) => x.id === s.source);
  $(".sr-shot", el).textContent = !s ? seg.shot
    : s.type === "photo" ? `${seg.shot} · ${src ? src.name : ""}` : `${seg.shot} · ${src ? src.name : ""} · ${fmtSec(s.duration)}`;
  const [inLbl, outLbl] = $$(".sr-head label > span", el);
  inLbl.textContent = tr("plan.in");
  outLbl.textContent = tr("plan.out");
  $(".sr-in", el).value = seg.in;
  $(".sr-out", el).value = seg.out;
  const photo = s && s.type === "photo";
  $(".sr-in", el).disabled = photo;
  if (s && !photo) $(".sr-out", el).max = s.duration;
  const audio = $(".sr-audio", el);
  audio.options[0].textContent = tr("plan.mute");
  audio.options[1].textContent = tr("plan.original");
  audio.value = seg.audio;
  audio.disabled = photo;
  $(".sr-desc", el).textContent = s && s.tags ? s.tags.content + (s.transcript ? ` · ${tr("shot.speech")}: ${s.transcript}` : "")
    : (s ? s.transcript || "" : "");
  const [capLbl, ovLbl] = $$(".sr-fields > label", el);
  capLbl.textContent = tr("plan.caption");
  ovLbl.textContent = tr("plan.overlay");
  $(".sr-cap", el).value = seg.caption;
  $(".sr-ov", el).value = seg.overlay;
  $(".sr-swap", el).textContent = tr("plan.swap");
  $(".sr-regen", el).textContent = tr("plan.regen");
  $(".sr-regen", el).title = tr("plan.regenTitle");
  $(".sr-up", el).title = tr("tpl.secUp");
  $(".sr-down", el).title = tr("tpl.secDown");
  $(".sr-del", el).title = tr("plan.segDel");

  const bind = (sel, field, num = false) => {
    $(sel, el).oninput = (e) => {
      seg[field] = num ? (parseFloat(e.target.value) || 0) : e.target.value;
      scheduleSavePlan();
      if (num) renderChecks();
    };
  };
  bind(".sr-role", "role");
  bind(".sr-in", "in", true);
  bind(".sr-out", "out", true);
  bind(".sr-cap", "caption");
  bind(".sr-ov", "overlay");
  audio.onchange = () => { seg.audio = audio.value; scheduleSavePlan(); };
  $(".sr-media", el).onclick = () => startPreview(k);
  const segs = pver().segments;
  const move = (to) => {
    if (to < 0 || to >= segs.length) return;
    segs.splice(to, 0, segs.splice(k, 1)[0]);
    structureChanged();
  };
  $(".sr-up", el).onclick = () => move(k - 1);
  $(".sr-down", el).onclick = () => move(k + 1);
  $(".sr-del", el).onclick = () => { segs.splice(k, 1); structureChanged(); };
  $(".sr-swap", el).onclick = () => openPicker(k);
  $(".sr-regen", el).onclick = () => regenSegment(k, el);
  return el;
}

function structureChanged() {
  stopPreview();
  renderPlanSegs();
  savePlanNow();
}

// ---------------------------------------------------------------------------
// Saving (debounced while typing; at once after structural changes)
// ---------------------------------------------------------------------------
function planPayload() {
  const ver = pver();
  return {
    title: $("#pvTitle").value.trim(), hashtags: $("#pvTags").value.split(/[\s,，#]+/).filter(Boolean),
    segments: ver.segments.map((s) => ({ shot: s.shot, in: s.in, out: s.out, role: s.role, caption: s.caption,
      overlay: s.overlay, audio: s.audio })),
  };
}

function scheduleSavePlan() {
  clearTimeout(plan.saveTimer);
  plan.saveTimer = setTimeout(savePlanNow, 700);
}

function flushPlanSave() {
  if (plan.saveTimer && plan.data) savePlanNow();
}

async function savePlanNow() {
  clearTimeout(plan.saveTimer);
  plan.saveTimer = null;
  if (!plan.data) return;
  const { lib: l, data: p, v } = plan;
  if (!pver().segments.length) return toast(tr("plan.needSegment"), true);
  try {
    const ver = await api(`/api/libraries/${l.id}/plans/${p.id}/versions/${v}`, { method: "PUT", json: planPayload() });
    if (plan.data !== p || plan.v !== v) return;
    // in/out may have been moved inside the shot: show the saved values, keep focus where it is
    const cur = pver();
    cur.checks = ver.checks;
    cur.title = ver.title;
    cur.hashtags = ver.hashtags;
    ver.segments.forEach((s, k) => {
      const mine = cur.segments[k];
      if (!mine || (mine.in === s.in && mine.out === s.out)) return;
      mine.in = s.in;
      mine.out = s.out;
      const row = $$(".seg-row", $("#pvSegs"))[k];
      if (row && document.activeElement !== $(".sr-in", row)) $(".sr-in", row).value = s.in;
      if (row && document.activeElement !== $(".sr-out", row)) $(".sr-out", row).value = s.out;
    });
    renderChecks();
  } catch (e) {
    toast(e.message, true);
  }
}

$("#pvTitle").oninput = scheduleSavePlan;
$("#pvTags").oninput = scheduleSavePlan;

// ---------------------------------------------------------------------------
// Rewrite one segment (one model request)
// ---------------------------------------------------------------------------
async function regenSegment(k, row) {
  if (!confirm(tr("plan.regenConfirm", { i: k + 1 }))) return;
  flushPlanSave();
  const { lib: l, data: p, v } = plan;
  const btn = $(".sr-regen", row);
  btn.disabled = true;
  btn.textContent = tr("plan.regenBusy");
  try {
    const ver = await api(`/api/libraries/${l.id}/plans/${p.id}/versions/${v}/segments/${k}/regen`, { json: {} });
    if (plan.data !== p || plan.v !== v) return;
    p.versions[v] = ver;
    stopPreview();
    renderPlanSegs();
    renderChecks();
    toast(tr("plan.regenDone", { i: k + 1 }));
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false;
    btn.textContent = tr("plan.regen");
  }
}

// ---------------------------------------------------------------------------
// Shot picker: candidates with tags like the current shot's first, or search all kept shots
// ---------------------------------------------------------------------------
function similarity(a, b) {
  if (!a || !b || !a.tags || !b.tags) return 0;
  const x = a.tags, y = b.tags;
  const inter = (p, q) => (p || []).filter((v) => (q || []).includes(v)).length;
  return 3 * inter(x.use_for, y.use_for) + 2 * (x.scene && x.scene === y.scene) + (x.shot_size === y.shot_size)
    + inter(x.subjects, y.subjects) + inter(x.mood, y.mood);
}

function openPicker(k) {
  plan.pick = { k };
  const cur = k >= 0 ? pshot(pver().segments[k].shot) : null;
  $("#pickTitle").textContent = k >= 0 ? tr("plan.pickSwap", { i: k + 1 }) : tr("plan.pickAdd");
  $("#pickSearch").value = "";
  renderPicker(cur);
  $("#pickModal").classList.remove("hidden");
  $("#pickSearch").focus();
}

function renderPicker(cur = null) {
  const k = plan.pick.k;
  const used = new Set(pver().segments.filter((_, j) => j !== k).map((s) => s.shot));
  const words = $("#pickSearch").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  let list = plan.lib.shots.filter((s) => s.status === "keep" && !used.has(s.id) && (!cur || s.id !== cur.id));
  if (words.length) list = list.filter((s) => words.every((w) => shotSearchText(s).includes(w)));
  const score = (s) => (cur ? similarity(cur, s) * 10 : 0) + (s.tags ? s.tags.appeal || 3 : 0) + (s.must ? 2 : 0);
  list.sort((a, b) => score(b) - score(a));
  const grid = $("#pickGrid");
  grid.innerHTML = "";
  if (!list.length) {
    grid.innerHTML = '<div class="empty"></div>';
    $(".empty", grid).textContent = tr(words.length ? "lib.noMatch" : "plan.pickNone");
    return;
  }
  for (const s of list.slice(0, 60)) {
    const el = document.createElement("div");
    el.className = "pick";
    el.innerHTML = '<img loading="lazy" alt=""><div class="pick-text"></div>';
    $("img", el).src = planKf(s);
    $(".pick-text", el).textContent = `${s.id} · ${s.type === "photo" ? tr("lib.photo") : fmtSec(s.duration)}${s.must ? " · ★" : ""}\n${s.tags ? s.tags.content : s.transcript || ""}`;
    el.onclick = () => pickShot(s);
    grid.appendChild(el);
  }
}

$("#pickSearch").oninput = () => renderPicker(plan.pick.k >= 0 ? pshot(pver().segments[plan.pick.k].shot) : null);

function pickShot(s) {
  const segs = pver().segments;
  const k = plan.pick.k;
  const old = k >= 0 ? segs[k] : null;
  const want = old ? Math.max(0.6, old.out - old.in) : 2.5;
  const len = s.type === "photo" ? Math.min(Math.max(want, 1), 5) : Math.min(want, s.duration);
  const seg = { shot: s.id, in: 0, out: Math.round(len * 10) / 10, role: old ? old.role : "",
    caption: old ? old.caption : "", overlay: old ? old.overlay : "", audio: s.type === "photo" ? "mute" : (old ? old.audio : "mute") };
  if (k >= 0) segs[k] = seg; else segs.push(seg);
  $("#pickModal").classList.add("hidden");
  structureChanged();
}

$("#btnSegAdd").onclick = () => openPicker(-1);

// ---------------------------------------------------------------------------
// Preview: play the segments one after another straight from the footage (no rendering)
// ---------------------------------------------------------------------------
function startPreview(from = 0) {
  stopPreview();
  const segs = pver().segments;
  if (!segs.length) return;
  $("#planPlayer").classList.remove("hidden");
  plan.play = { i: from - 1, timer: null };
  nextSegment();
}

function nextSegment() {
  const st = plan.play;
  if (!st) return;
  clearTimeout(st.timer);
  const segs = pver().segments;
  st.i += 1;
  const v = $("#ppVideo"), img = $("#ppImg");
  $$(".seg-row", $("#pvSegs")).forEach((r, k) => r.classList.toggle("playing", k === st.i));
  if (st.i >= segs.length) return stopPreview(true);
  const seg = segs[st.i];
  const s = pshot(seg.shot);
  $("#ppCaption").textContent = seg.caption;
  $("#ppOverlay").textContent = seg.overlay;
  $("#ppInfo").textContent = tr("plan.playing", { i: st.i + 1, n: segs.length, role: seg.role || "" });
  if (!s) return nextSegment();
  const len = Math.max(0.3, seg.out - seg.in);
  if (s.type === "photo") {
    v.pause();
    v.classList.add("hidden");
    img.classList.remove("hidden");
    img.src = `/api/libraries/${plan.lib.id}/kf/${s.keyframes[0].split("/").pop()}`;
    st.timer = setTimeout(nextSegment, len * 1000);
    return;
  }
  img.classList.add("hidden");
  v.classList.remove("hidden");
  const url = `/api/libraries/${plan.lib.id}/media/${s.source}`;
  const a = s.start + seg.in, b = s.start + seg.out;
  v.muted = seg.audio !== "original";
  const go = () => {
    v.currentTime = a;
    v.play().catch(() => {});
  };
  if (!v.src.endsWith(url)) {
    v.src = url;
    v.onloadedmetadata = go;
  } else {
    go();
  }
  v.ontimeupdate = () => { if (plan.play === st && v.currentTime >= b - 0.04) nextSegment(); };
  // Safety net if timeupdate stalls (e.g. the file can't be played)
  st.timer = setTimeout(nextSegment, (len + 4) * 1000);
}

function stopPreview(keepPanel = false) {
  if (plan.play) clearTimeout(plan.play.timer);
  plan.play = null;
  const v = $("#ppVideo");
  v.pause();
  v.ontimeupdate = null;
  $$(".seg-row", $("#pvSegs")).forEach((r) => r.classList.remove("playing"));
  if (!keepPanel) $("#planPlayer").classList.add("hidden");
}

$("#btnPlanPlay").onclick = () => startPreview(0);
$("#btnPpStop").onclick = () => stopPreview();

// ---------------------------------------------------------------------------
// Page controls
// ---------------------------------------------------------------------------
$("#btnPlanBack").onclick = () => {
  const lid = plan.lib && plan.lib.id;
  closePlan();
  if (lid) openLibrary(lid).catch(() => showHome());
};
$("#btnPlanRemake").onclick = async () => {
  const lid = plan.lib.id, brief = plan.data.brief;
  closePlan();
  await openLibrary(lid);
  openPlanDialog(brief);
};
$("#btnPlanDelete").onclick = async () => {
  if (!confirm(tr("plan.deleteConfirm", { name: pver().title }))) return;
  const lid = plan.lib.id, pid = plan.data.id;
  plan.saveTimer = null;
  try {
    await api(`/api/libraries/${lid}/plans/${pid}`, { method: "DELETE" });
  } catch (e) {
    return toast(e.message, true);
  }
  closePlan();
  openLibrary(lid);
};

// ---------------------------------------------------------------------------
// Render: the version becomes a vertical video, opened as a new subtitle project (render.py)
// ---------------------------------------------------------------------------
const RENDER_DEFAULTS = { fit: "crop", music: "", music_volume: 0.25, duck: true, overlay: true };

async function openRenderDialog() {
  flushPlanSave();
  const errors = (pver().checks || []).filter((c) => c.level === "error");
  if (errors.length && !confirm(tr("render.hasErrors", { n: errors.length }))) return;
  const o = { ...RENDER_DEFAULTS, ...JSON.parse(localStorage.getItem("renderOpts") || "{}") };
  $("#rfFit").value = o.fit;
  $("#rfVolume").value = Math.round(o.music_volume * 100);
  $("#rfDuck").checked = o.duck;
  $("#rfOverlay").checked = o.overlay;
  const hasOverlay = pver().segments.some((s) => (s.overlay || "").trim());
  $("#rfOverlay").disabled = !hasOverlay;
  const kinds = new Set(pver().segments.map((s) => (pshot(s.shot) || {}).orientation));
  $("#rfFitNote").classList.toggle("hidden", !kinds.has("horizontal") && !kinds.has("square"));
  await loadMusic(o.music);
  updateVolumeLabel();
  $("#renderModal").classList.remove("hidden");
}

async function loadMusic(selected = "") {
  let list = [];
  try {
    list = await api("/api/music");
  } catch (e) {
    toast(e.message, true);
  }
  const sel = $("#rfMusic");
  sel.innerHTML = "";
  sel.add(new Option(tr("render.noMusic"), ""));
  for (const m of list) sel.add(new Option(m.duration ? `${m.name} · ${fmtSec(m.duration)}` : m.name, m.name));
  sel.value = list.some((m) => m.name === selected) ? selected : "";
  musicChanged();
}

function musicChanged() {
  const on = !!$("#rfMusic").value;
  $("#rfVolume").disabled = $("#rfDuck").disabled = !on;
  $("#btnMusicDel").classList.toggle("hidden", !on);
}

function updateVolumeLabel() {
  $("#rfVolumeVal").textContent = `${$("#rfVolume").value}%`;
}

function readRenderOpts() {
  return { fit: $("#rfFit").value, music: $("#rfMusic").value || null, music_volume: +$("#rfVolume").value / 100,
    duck: $("#rfDuck").checked, overlay: $("#rfOverlay").checked };
}

async function startRender() {
  const opts = readRenderOpts();
  localStorage.setItem("renderOpts", JSON.stringify({ ...opts, music: opts.music || "" }));
  const { lib: l, data: p, v } = plan;
  try {
    const job = await api(`/api/libraries/${l.id}/plans/${p.id}/versions/${v}/render`, { json: opts });
    $("#renderModal").classList.add("hidden");
    await followRender(l.id, job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Show a running render on the storyboard; when done, open the new project in subtitle editing. */
async function followRender(lid, jid) {
  const here = () => plan.lib && plan.lib.id === lid;
  $("#btnRender").disabled = true;
  try {
    const done = await watchJob(jid, $("#planJob"));
    toast(done.message);
    if (here() && done.result) {
      closePlan();
      await openProject(done.result);
    }
  } catch (e) {
    if (here()) toast(e.message, true);
  } finally {
    $("#btnRender").disabled = false;
  }
}

$("#btnRender").onclick = () => openRenderDialog();
$("#btnRenderGo").onclick = () => startRender();
$("#rfMusic").onchange = musicChanged;
$("#rfVolume").oninput = updateVolumeLabel;
$("#btnOpenProject").onclick = () => {
  const pid = pver().project;
  closePlan();
  openProject(pid).catch((e) => { toast(e.message, true); showHome(); });
};
$("#btnMusicAdd").onclick = () => $("#rfMusicInput").click();
$("#rfMusicInput").onchange = async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  const btn = $("#btnMusicAdd");
  btn.disabled = true;
  btn.textContent = tr("render.musicUploading");
  try {
    const data = await api(`/api/music?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    await loadMusic(data.name);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = tr("render.musicAdd");
  }
};
$("#btnMusicDel").onclick = async () => {
  const name = $("#rfMusic").value;
  if (!name || !confirm(tr("render.musicDelConfirm", { name }))) return;
  await api(`/api/music/${encodeURIComponent(name)}`, { method: "DELETE" }).catch((e) => toast(e.message, true));
  loadMusic();
};
