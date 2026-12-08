/* Footage library: batch list on the home page ("Footage to video" entry) and the shot wall of one batch.
 * Loaded after app.js and uses its helpers ($, api, toast, watchJob, tr). */
"use strict";

const lib = {
  data: null,      // library.json of the open batch (+ job: id of the running analysis)
  refresh: null,   // timer that reloads the batch while it is being analyzed
  shotsSig: "",    // what the shot wall was last drawn from; skip redrawing when nothing changed
  uploading: false,
};

// ---------------------------------------------------------------------------
// Home page: list of batches
// ---------------------------------------------------------------------------
async function loadLibraries() {
  const box = $("#libraries");
  let list;
  try {
    list = await api("/api/libraries");
  } catch (e) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = e.message;
    return;
  }
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("lib.none");
    return;
  }
  for (const l of list) {
    const el = document.createElement("div");
    el.className = "proj";
    el.innerHTML = '<div class="proj-title"></div><div class="proj-meta"></div><button class="proj-del">✕</button>';
    $(".proj-title", el).textContent = l.name;
    const parts = [];
    if (l.videos) parts.push(tr("lib.videos", { n: l.videos }));
    if (l.photos) parts.push(tr("lib.photos", { n: l.photos }));
    parts.push(l.job ? tr("lib.analyzing") : tr("lib.shots", { n: l.shots }));
    if (l.tagged && !l.job) parts.push(tr("lib.sumTagged", { tagged: l.tagged }));
    parts.push(new Date(l.created * 1000).toLocaleString());
    $(".proj-meta", el).textContent = parts.join(" · ");
    $(".proj-del", el).title = tr("lib.delete");
    el.onclick = () => openLibrary(l.id);
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("lib.deleteConfirm", { name: l.name }))) return;
      try {
        await api(`/api/libraries/${l.id}`, { method: "DELETE" });
      } catch (err) {
        toast(err.message, true);
      }
      loadLibraries();
    };
    box.appendChild(el);
  }
}

async function newLibraryWithFiles(files) {
  if (!files.length) return;
  try {
    const l = await api("/api/libraries", { json: {} });
    await openLibrary(l.id);
    await uploadLibFiles(files);
  } catch (e) {
    toast(e.message, true);
  }
}

$("#libFileInput").onchange = (e) => {
  newLibraryWithFiles([...e.target.files]);
  e.target.value = "";
};

// ---------------------------------------------------------------------------
// Opening / closing a batch
// ---------------------------------------------------------------------------
async function openLibrary(lid) {
  const data = await api(`/api/libraries/${lid}`);
  if (data.kind === "reference") return openReference(lid);   // templates.js
  closeReference();
  closePlan();   // plans.js
  closeLibrary();
  lib.data = data;
  lib.shotsSig = "";
  $("#home").classList.add("hidden");
  $("#editor").classList.add("hidden");
  $("#library").classList.remove("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", "#lib/" + lid);
  for (const id of ["fSource", "fStatus", "fOrient", "fText", "fUse"]) $("#" + id).value = "";
  renderLibrary();
  loadPlans();   // plans.js
  if (data.plan_job) followPlan(lid, data.plan_job);
  else if (data.understand_job) followAnalysis(data.understand_job, true);
  else if (data.job) followAnalysis(data.job);
  // Files left unanalyzed (e.g. the program was closed halfway): carry on
  else if (data.sources.some((s) => s.status === "new" || (s.asr === "pending" && data.asr !== false))) startAnalysis();
}

function closeLibrary() {
  clearInterval(lib.refresh);
  lib.refresh = null;
  lib.data = null;
  stopHover();
  $("#library").classList.add("hidden");
  $("#libJob").classList.add("hidden");
}

async function reloadLibrary() {
  if (!lib.data) return;
  const data = await api(`/api/libraries/${lib.data.id}`);
  if (lib.data && lib.data.id === data.id) {
    lib.data = data;
    renderLibrary();
  }
}

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------
function renderLibrary() {
  const d = lib.data;
  if (document.activeElement !== $("#libName")) $("#libName").value = d.name;
  $("#libAsr").checked = d.asr !== false;
  renderSum();
  const u = d.usage;
  $("#libSpent").textContent = !u || !u.calls ? ""
    : u.cost != null ? tr("lib.spentCost", { tokens: (u.prompt + u.completion).toLocaleString("en"), cost: u.cost.toFixed(2) })
      : tr("lib.spent", { tokens: (u.prompt + u.completion).toLocaleString("en") });
  renderSources();
  renderShots();
}

function renderSum() {
  const d = lib.data, n = d.shots.length;
  const keep = d.shots.filter((s) => s.status === "keep").length;
  const tagged = d.shots.filter((s) => s.tags).length;
  let txt = n ? tr("lib.sum", { n, keep, exclude: n - keep }) : "";
  if (tagged) txt += " · " + tr("lib.sumTagged", { tagged });
  $("#libSum").textContent = txt;
}

function renderSources() {
  const d = lib.data;
  const box = $("#libSources");
  box.innerHTML = "";
  for (const s of d.sources) {
    const chip = document.createElement("span");
    chip.className = "src-chip " + s.status;
    chip.innerHTML = "<b></b><span></span><button>✕</button>";
    $("b", chip).textContent = `${s.id} ${s.name}`;
    const notes = [];
    if (s.status === "new") notes.push(tr("lib.src.new"));
    else if (s.status === "error") notes.push(tr("lib.src.error"));
    else notes.push(tr("lib.shots", { n: s.shots || 0 }));
    if (s.asr === "pending" && d.asr !== false) notes.push(tr("lib.src.asrPending"));
    if (s.asr === "error") notes.push(tr("lib.src.asrError"));
    $("span", chip).textContent = notes.join(" · ");
    if (s.error) chip.title = s.error;
    const del = $("button", chip);
    del.title = tr("lib.src.delete");
    del.onclick = async () => {
      if (!confirm(tr("lib.src.deleteConfirm", { name: s.name }))) return;
      try {
        await api(`/api/libraries/${d.id}/files/${s.id}`, { method: "DELETE" });
        reloadLibrary();
      } catch (e) {
        toast(e.message, true);
      }
    };
    box.appendChild(chip);
  }
  // Source filter: keep the current choice if that file still exists
  const sel = $("#fSource"), cur = sel.value;
  sel.innerHTML = "";
  sel.add(new Option(tr("lib.f.allSource"), ""));
  for (const s of d.sources) sel.add(new Option(`${s.id} ${s.name}`, s.id));
  sel.value = d.sources.some((s) => s.id === cur) ? cur : "";
}

/** Everything searchable about a shot: description, tags (also their translated names) and speech. */
function shotSearchText(s) {
  const t = s.tags || {};
  return [t.content, t.scene, ...(t.subjects || []), ...(t.mood || []), t.text_in_frame, t.note,
    t.shot_size && tr(`size.${t.shot_size}`), t.camera && tr(`cam.${t.camera}`),
    ...(t.use_for || []).map((u) => tr(`use.${u}`)), s.transcript].filter(Boolean).join(" ").toLowerCase();
}

function shotFilter() {
  const src = $("#fSource").value, st = $("#fStatus").value, or = $("#fOrient").value;
  const use = $("#fUse").value;
  const words = $("#fText").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return (s) => (!src || s.source === src) && (!st || s.status === st) && (!or || s.orientation === or)
    && (!use || (s.tags && s.tags.use_for.includes(use)))
    && (!words.length || words.every((w) => shotSearchText(s).includes(w)));
}

const kfUrl = (k) => `/api/libraries/${lib.data.id}/kf/${k.split("/").pop()}`;
const fmtSec = (s) => (s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);

function renderShots() {
  const d = lib.data;
  const shots = d.shots.filter(shotFilter());
  const sig = JSON.stringify([$("#fSource").value, $("#fStatus").value, $("#fOrient").value, $("#fUse").value,
    $("#fText").value, shots.map((s) => [s.id, s.status, s.must, s.transcript, s.tags, s.tags_error])]);
  if (sig === lib.shotsSig) return;
  lib.shotsSig = sig;
  stopHover();
  const box = $("#shots");
  box.innerHTML = "";
  if (!shots.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = !d.sources.length ? tr("lib.empty")
      : !d.shots.length ? tr("lib.waiting") : tr("lib.noMatch");
    return;
  }
  const names = Object.fromEntries(d.sources.map((s) => [s.id, s.name]));
  for (const s of shots) box.appendChild(shotCard(s, names[s.source] || s.source));
}

function shotCard(s, srcName) {
  const el = document.createElement("div");
  el.className = "shot" + (s.status === "exclude" ? " excluded" : "");
  el.innerHTML = `<div class="shot-media"><img loading="lazy" alt=""><span class="shot-dur"></span><span class="shot-flags"></span>
      <button class="shot-must">★</button><button class="shot-edit">✎</button></div>
    <div class="shot-info"><span class="shot-src"></span><span class="shot-state"></span></div>
    <div class="shot-text"></div><div class="shot-tags"></div>`;
  const kf = s.keyframes[Math.min(1, s.keyframes.length - 1)];
  $("img", el).src = kfUrl(kf);
  $(".shot-dur", el).textContent = s.type === "photo" ? tr("lib.photo") : fmtSec(s.duration);
  for (const f of s.flags) {
    const i = document.createElement("i");
    i.className = "flag";
    i.textContent = tr(`flag.${f}`);
    $(".shot-flags", el).appendChild(i);
  }
  $(".shot-src", el).textContent = s.type === "photo" ? srcName : `${srcName} · ${fmtSec(s.start)}`;
  const state = $(".shot-state", el);
  state.textContent = s.status === "keep" ? tr("lib.keep") : tr("lib.exclude");
  state.classList.add(s.status);
  // With tags: the description, plus chips for what the shot is good for, its size and scene. Without: the speech.
  const t = s.tags;
  const text = $(".shot-text", el);
  if (t) {
    text.textContent = t.content;
    const chips = [...t.use_for.map((u) => [tr(`use.${u}`), "use"]), [tr(`size.${t.shot_size}`), ""],
      ...(t.scene ? [[t.scene, ""]] : [])];
    for (const [label, cls] of chips) {
      const c = document.createElement("span");
      c.className = "tag " + cls;
      c.textContent = label;
      $(".shot-tags", el).appendChild(c);
    }
  } else if (s.tags_error) {
    text.textContent = tr("und.failedShort");
    text.classList.add("err");
  } else {
    text.textContent = s.transcript || "";
  }
  const m = s.metrics;
  const lines = [s.type === "photo"
    ? tr("lib.metricsPhoto", { sharp: m.sharpness, bright: m.brightness })
    : tr("lib.metrics", { sharp: m.sharpness, shake: m.shake, bright: m.brightness })];
  if (s.flags.length) lines.push(tr("lib.suggest", { flags: s.flags.map((f) => tr(`flag.${f}`)).join(", ") }));
  if (t && s.transcript) lines.push(`${tr("shot.speech")}: ${s.transcript}`);
  if (s.tags_error) lines.push(tr("und.failed", { error: s.tags_error }));
  el.title = lines.join("\n");

  const must = $(".shot-must", el);
  must.classList.toggle("on", !!s.must);
  must.title = tr(s.must ? "plan.mustOn" : "plan.mustOff");
  must.onclick = (e) => { e.stopPropagation(); toggleMust(s, must); };
  const edit = $(".shot-edit", el);
  edit.title = tr("shot.edit");
  edit.onclick = (e) => { e.stopPropagation(); openShot(s.id); };
  el.onclick = () => toggleShot(s, el);
  if (s.type === "video") {
    el.onmouseenter = () => startHover($(".shot-media", el), lib.data.id, s);
    el.onmouseleave = stopHover;
  }
  return el;
}

/** Must-use: the edit plan has to use this shot (plans.js). */
async function toggleMust(s, btn) {
  try {
    await api(`/api/libraries/${lib.data.id}/shots/${s.id}`, { method: "PUT", json: { must: !s.must } });
  } catch (e) {
    return toast(e.message, true);
  }
  s.must = !s.must;
  btn.classList.toggle("on", s.must);
  btn.title = tr(s.must ? "plan.mustOn" : "plan.mustOff");
  lib.shotsSig = "";
}

async function toggleShot(s, el) {
  const status = s.status === "keep" ? "exclude" : "keep";
  try {
    await api(`/api/libraries/${lib.data.id}/shots/${s.id}`, { method: "PUT", json: { status } });
  } catch (e) {
    return toast(e.message, true);
  }
  s.status = status;
  el.classList.toggle("excluded", status === "exclude");
  const st = $(".shot-state", el);
  st.textContent = status === "keep" ? tr("lib.keep") : tr("lib.exclude");
  st.className = "shot-state " + status;
  renderSum();
  // If a status filter is on, the shot no longer belongs on the wall; redraw on the next change
  lib.shotsSig = "";
  if ($("#fStatus").value) renderShots();
}

// ---------------------------------------------------------------------------
// Hover playback: one <video> at a time, looping over the shot's time range (also used by templates.js).
// Muted unless the user turned sound on with a .sound-toggle button (remembered in localStorage).
// ---------------------------------------------------------------------------
let hoverVideo = null;
let hoverSound = localStorage.getItem("hoverSound") === "1";
function updateSoundToggles() {
  document.querySelectorAll(".sound-toggle").forEach((b) => {
    b.dataset.i18n = hoverSound ? "lib.sound.on" : "lib.sound.off";
    b.textContent = tr(b.dataset.i18n);
    b.classList.toggle("on", hoverSound);
  });
}
document.querySelectorAll(".sound-toggle").forEach((b) => {
  b.onclick = () => {
    hoverSound = !hoverSound;
    localStorage.setItem("hoverSound", hoverSound ? "1" : "0");
    updateSoundToggles();
  };
});
updateSoundToggles();

function startHover(box, lid, s) {
  stopHover();
  const v = document.createElement("video");
  v.muted = !hoverSound;
  v.playsInline = true;
  v.preload = "auto";
  v.src = `/api/libraries/${lid}/media/${s.source}#t=${s.start}`;
  v.ontimeupdate = () => { if (v.currentTime >= s.end - 0.05) v.currentTime = s.start; };
  v.onended = () => { v.currentTime = s.start; v.play().catch(() => {}); };
  box.appendChild(v);
  // The browser may refuse sound before the page has had a click; fall back to muted then
  v.play().catch(() => { if (hoverVideo === v && !v.muted) { v.muted = true; v.play().catch(() => {}); } });
  hoverVideo = v;
}
function stopHover() {
  if (!hoverVideo) return;
  hoverVideo.pause();
  hoverVideo.removeAttribute("src");
  hoverVideo.load();
  hoverVideo.remove();
  hoverVideo = null;
}

// ---------------------------------------------------------------------------
// Uploading and analysis
// ---------------------------------------------------------------------------
function uploadOne(lid, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/libraries/${lid}/files?name=${encodeURIComponent(file.name)}`);
    xhr.setRequestHeader("X-Lang", LANG);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let res = {};
      try { res = JSON.parse(xhr.responseText || "{}"); } catch { /* not JSON */ }
      if (xhr.status === 200) resolve(res); else reject(new Error(res.error || tr("upload.failed")));
    };
    xhr.onerror = () => reject(new Error(tr("upload.failed")));
    xhr.send(file);
  });
}

async function uploadLibFiles(files) {
  if (!lib.data || !files.length) return;
  const lid = lib.data.id;
  const box = $("#libJob");
  box.classList.remove("hidden", "error");
  lib.uploading = true;
  const total = files.reduce((a, f) => a + f.size, 0) || 1;
  let sent = 0;
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    $("span", box).textContent = tr("lib.uploading", { i: i + 1, n: files.length, name: f.name });
    try {
      await uploadOne(lid, f, (p) => { $(".job-bar div", box).style.width = ((sent + p * f.size) / total * 100) + "%"; });
    } catch (e) {
      toast(e.message, true);
    }
    sent += f.size;
    if (lib.data && lib.data.id === lid) reloadLibrary();
  }
  lib.uploading = false;
  if (lib.data && lib.data.id === lid) await startAnalysis();
}

async function startAnalysis() {
  try {
    const job = await api(`/api/libraries/${lib.data.id}/analyze`, { method: "POST" });
    await followAnalysis(job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Follow a running job (file analysis, or shot understanding when understand is true) until it ends. */
async function followAnalysis(jid, understand = false) {
  const lid = lib.data.id;
  clearInterval(lib.refresh);
  // Shots (and their tags) appear on the wall while the job is still running
  lib.refresh = setInterval(() => { reloadLibrary().catch(() => {}); }, 2000);
  $("#btnUndStop").classList.toggle("hidden", !understand);
  $("#btnUndStop").disabled = false;
  $("#btnUnderstand").disabled = understand;
  try {
    const done = await watchJob(jid, $("#libJob"));
    if (lib.data && lib.data.id === lid) toast(done.message);
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("#btnUndStop").classList.add("hidden");
    $("#btnUnderstand").disabled = false;
    if (lib.data && lib.data.id === lid) {
      clearInterval(lib.refresh);
      lib.refresh = null;
      await reloadLibrary();
      if (!lib.uploading && !$("#libJob").classList.contains("error")) $("#libJob").classList.add("hidden");
    }
  }
}

// ---------------------------------------------------------------------------
// Shot understanding (the vision model writes a description and tags per shot; costs money)
// ---------------------------------------------------------------------------
async function startUnderstanding(shots = null) {
  if (!lib.data) return;
  try {
    if (!shots) {
      // Show what it will cost before spending anything
      const est = await api(`/api/libraries/${lib.data.id}/understand/estimate`);
      if (!est.shots) return toast(tr("und.nothing"));
      const lines = [tr("und.confirm", { n: est.shots, model: est.model })];
      if (est.cached) lines.push(tr("und.cached", { n: est.cached }));
      const tokens = (est.prompt + est.completion).toLocaleString("en");
      lines.push(est.cost != null ? tr("und.estCost", { tokens, cost: est.cost.toFixed(2) }) : tr("und.estTokens", { tokens }));
      if (!confirm(lines.join("\n"))) return;
    }
    const job = await api(`/api/libraries/${lib.data.id}/understand`, { json: shots ? { shots } : {} });
    await followAnalysis(job.id, true);
  } catch (e) {
    toast(e.message, true);
  }
}

$("#btnUnderstand").onclick = () => startUnderstanding();
$("#btnUndStop").onclick = async () => {
  $("#btnUndStop").disabled = true;
  await api(`/api/libraries/${lib.data.id}/understand/stop`, { method: "POST" });
};

// ---------------------------------------------------------------------------
// Shot details: keyframes, speech and the tags, editable by hand
// ---------------------------------------------------------------------------
const SIZES = ["closeup", "close", "medium", "full", "wide"];
const CAMERAS = ["static", "pan", "tilt", "push", "pull", "follow", "handheld", "aerial", "other"];
const USES = ["opening", "selling_point", "atmosphere", "transition", "ending"];
const splitList = (v) => v.split(/[,，、]/).map((x) => x.trim()).filter(Boolean);
let shotOpen = null;   // id of the shot shown in the dialog

function openShot(sid) {
  const s = lib.data.shots.find((x) => x.id === sid);
  if (!s) return;
  shotOpen = sid;
  stopHover();
  const kfs = $("#shotKfs");
  kfs.innerHTML = "";
  for (const k of s.keyframes) {
    const img = document.createElement("img");
    img.src = kfUrl(k);
    kfs.appendChild(img);
  }
  $("#shotSpeech").textContent = s.transcript ? `${tr("shot.speech")}: ${s.transcript}` : tr("shot.noSpeech");
  $("#shotWho").textContent = !s.tags ? tr("shot.noTags")
    : s.tags_by === "manual" ? tr("shot.byManual") : tr("shot.byModel", { model: s.tags_model || "" });
  const t = s.tags || {};
  $("#tgContent").value = t.content || "";
  $("#tgScene").value = t.scene || "";
  $("#tgSubjects").value = (t.subjects || []).join(", ");
  $("#tgMood").value = (t.mood || []).join(", ");
  $("#tgSize").innerHTML = SIZES.map((x) => `<option value="${x}">${tr(`size.${x}`)}</option>`).join("");
  $("#tgSize").value = t.shot_size || "medium";
  $("#tgCamera").innerHTML = CAMERAS.map((x) => `<option value="${x}">${tr(`cam.${x}`)}</option>`).join("");
  $("#tgCamera").value = t.camera || "static";
  $("#tgUse").innerHTML = USES.map((x) =>
    `<label class="inline"><input type="checkbox" value="${x}"> <span>${tr(`use.${x}`)}</span></label>`).join("");
  $$("input", $("#tgUse")).forEach((c) => { c.checked = (t.use_for || []).includes(c.value); });
  $("#tgAppeal").value = String(t.appeal || 3);
  $("#tgText").value = t.text_in_frame || "";
  $("#tgNote").value = t.note || "";
  $("#tgFace").checked = !!t.has_face;
  $("#tgPlate").checked = !!t.has_plate;
  $("#shotModal").classList.remove("hidden");
}

$("#btnShotSave").onclick = async () => {
  const tags = {
    content: $("#tgContent").value.trim(), scene: $("#tgScene").value.trim(),
    subjects: splitList($("#tgSubjects").value), mood: splitList($("#tgMood").value),
    shot_size: $("#tgSize").value, camera: $("#tgCamera").value,
    use_for: $$("input:checked", $("#tgUse")).map((c) => c.value), appeal: +$("#tgAppeal").value,
    text_in_frame: $("#tgText").value.trim(), note: $("#tgNote").value.trim(),
    has_face: $("#tgFace").checked, has_plate: $("#tgPlate").checked,
  };
  if (!tags.content) return toast(tr("shot.needContent"), true);
  try {
    await api(`/api/libraries/${lib.data.id}/shots/${shotOpen}`, { method: "PUT", json: { tags } });
  } catch (e) {
    return toast(e.message, true);
  }
  $("#shotModal").classList.add("hidden");
  toast(tr("toast.saved"));
  reloadLibrary();
};
$("#btnShotRedo").onclick = () => {
  if (!confirm(tr("shot.redoConfirm"))) return;
  $("#shotModal").classList.add("hidden");
  startUnderstanding([shotOpen]);
};

// ---------------------------------------------------------------------------
// Controls
// ---------------------------------------------------------------------------
$("#btnLibAdd").onclick = () => $("#libAddInput").click();
$("#libAddInput").onchange = (e) => {
  uploadLibFiles([...e.target.files]);
  e.target.value = "";
};
$("#libName").onchange = async (e) => {
  const name = e.target.value.trim();
  if (!name || !lib.data) return;
  await api(`/api/libraries/${lib.data.id}`, { method: "PUT", json: { name } });
  lib.data.name = name;
};
$("#libName").onkeydown = (e) => { if (e.key === "Enter") e.target.blur(); };
$("#libAsr").onchange = async (e) => {
  if (!lib.data) return;
  await api(`/api/libraries/${lib.data.id}`, { method: "PUT", json: { asr: e.target.checked } });
  lib.data.asr = e.target.checked;
  // Turned on afterwards: recognize the videos that were skipped
  if (e.target.checked && lib.data.sources.some((s) => s.asr === "pending") && !lib.refresh) startAnalysis();
  else renderSources();
};
["fSource", "fStatus", "fOrient", "fUse"].forEach((id) => { $("#" + id).onchange = renderShots; });
$("#fText").oninput = renderShots;

// Drag and drop on the "Footage to video" home entry: onto "Reference videos" = new references (templates.js),
// anywhere else = new batch. Onto an open batch = add to it.
const libHomeActive = () => !$("#home").classList.contains("hidden") && !$("#entryStudio").classList.contains("hidden");
const libPageActive = () => !$("#library").classList.contains("hidden");
const overRefDrop = (e) => e.target instanceof Element && !!e.target.closest("#refDrop");
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, (e) => {
  if (libHomeActive()) {
    $("#refDrop").classList.toggle("over", overRefDrop(e));
    $("#libDrop").classList.toggle("over", !overRefDrop(e));
  }
  if (libPageActive()) $("#library").classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, () => {
  $("#libDrop").classList.remove("over");
  $("#refDrop").classList.remove("over");
  $("#library").classList.remove("over");
}));
document.addEventListener("drop", (e) => {
  const files = [...e.dataTransfer.files];
  if (!files.length) return;
  if (libHomeActive()) {
    if (overRefDrop(e)) newReferences(files);
    else newLibraryWithFiles(files);
  } else if (libPageActive()) uploadLibFiles(files);
});
