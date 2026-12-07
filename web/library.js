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
  closeLibrary();
  lib.data = data;
  lib.shotsSig = "";
  $("#home").classList.add("hidden");
  $("#editor").classList.add("hidden");
  $("#library").classList.remove("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", "#lib/" + lid);
  $("#fSource").value = "";
  $("#fStatus").value = "";
  $("#fOrient").value = "";
  renderLibrary();
  if (data.job) followAnalysis(data.job);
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
  const keep = d.shots.filter((s) => s.status === "keep").length;
  $("#libSum").textContent = d.shots.length
    ? tr("lib.sum", { n: d.shots.length, keep, exclude: d.shots.length - keep }) : "";
  renderSources();
  renderShots();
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

function shotFilter() {
  const src = $("#fSource").value, st = $("#fStatus").value, or = $("#fOrient").value;
  return (s) => (!src || s.source === src) && (!st || s.status === st) && (!or || s.orientation === or);
}

const kfUrl = (k) => `/api/libraries/${lib.data.id}/kf/${k.split("/").pop()}`;
const fmtSec = (s) => (s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);

function renderShots() {
  const d = lib.data;
  const shots = d.shots.filter(shotFilter());
  const sig = JSON.stringify([$("#fSource").value, $("#fStatus").value, $("#fOrient").value,
    shots.map((s) => [s.id, s.status, s.transcript])]);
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
  el.innerHTML = `<div class="shot-media"><img loading="lazy" alt=""><span class="shot-dur"></span><span class="shot-flags"></span></div>
    <div class="shot-info"><span class="shot-src"></span><span class="shot-state"></span></div>
    <div class="shot-text"></div>`;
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
  $(".shot-text", el).textContent = s.transcript || "";
  const m = s.metrics;
  const lines = [s.type === "photo"
    ? tr("lib.metricsPhoto", { sharp: m.sharpness, bright: m.brightness })
    : tr("lib.metrics", { sharp: m.sharpness, shake: m.shake, bright: m.brightness })];
  if (s.flags.length) lines.push(tr("lib.suggest", { flags: s.flags.map((f) => tr(`flag.${f}`)).join(", ") }));
  el.title = lines.join("\n");

  el.onclick = () => toggleShot(s, el);
  if (s.type === "video") {
    el.onmouseenter = () => startHover(el, s);
    el.onmouseleave = stopHover;
  }
  return el;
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
  const keep = lib.data.shots.filter((x) => x.status === "keep").length;
  $("#libSum").textContent = tr("lib.sum", { n: lib.data.shots.length, keep, exclude: lib.data.shots.length - keep });
  // If a status filter is on, the shot no longer belongs on the wall; redraw on the next change
  lib.shotsSig = "";
  if ($("#fStatus").value) renderShots();
}

// ---------------------------------------------------------------------------
// Hover playback: one muted <video> at a time, looping over the shot's time range
// ---------------------------------------------------------------------------
let hoverVideo = null;
function startHover(card, s) {
  stopHover();
  const v = document.createElement("video");
  v.muted = true;
  v.playsInline = true;
  v.preload = "auto";
  v.src = `/api/libraries/${lib.data.id}/media/${s.source}#t=${s.start}`;
  v.ontimeupdate = () => { if (v.currentTime >= s.end - 0.05) v.currentTime = s.start; };
  v.onended = () => { v.currentTime = s.start; v.play().catch(() => {}); };
  $(".shot-media", card).appendChild(v);
  v.play().catch(() => {});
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

async function followAnalysis(jid) {
  const lid = lib.data.id;
  clearInterval(lib.refresh);
  // Shots appear on the wall while the job is still running
  lib.refresh = setInterval(() => { reloadLibrary().catch(() => {}); }, 2000);
  try {
    const done = await watchJob(jid, $("#libJob"));
    if (lib.data && lib.data.id === lid) toast(done.message);
  } catch (e) {
    toast(e.message, true);
  } finally {
    if (lib.data && lib.data.id === lid) {
      clearInterval(lib.refresh);
      lib.refresh = null;
      await reloadLibrary();
      if (!lib.uploading && !$("#libJob").classList.contains("error")) $("#libJob").classList.add("hidden");
    }
  }
}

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
["fSource", "fStatus", "fOrient"].forEach((id) => { $("#" + id).onchange = renderShots; });

// Drag and drop: onto the "Footage to video" home entry = new batch; onto an open batch = add to it
const libHomeActive = () => !$("#home").classList.contains("hidden") && !$("#entryStudio").classList.contains("hidden");
const libPageActive = () => !$("#library").classList.contains("hidden");
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, () => {
  if (libHomeActive()) $("#libDrop").classList.add("over");
  if (libPageActive()) $("#library").classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, () => {
  $("#libDrop").classList.remove("over");
  $("#library").classList.remove("over");
}));
document.addEventListener("drop", (e) => {
  const files = [...e.dataTransfer.files];
  if (!files.length) return;
  if (libHomeActive()) newLibraryWithFiles(files);
  else if (libPageActive()) uploadLibFiles(files);
});
