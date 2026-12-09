/* Vlog rough cut: draft list on the home page ("Vlog" entry) and the page of one draft, where the clips are put
 * in order, then joined into one video that opens in subtitle editing.
 * Loaded after app.js and uses its helpers ($, $$, api, toast, watchJob, tr, fmtMin, openProject, showHome). */
"use strict";

const vl = {
  data: null,       // vlog.json of the open draft (+ job: id of a running join, canvas: [w, h, fps])
  uploading: false,
  merging: false,
  dragId: null,     // clip being dragged to a new place
};

// ---------------------------------------------------------------------------
// Home page: list of drafts
// ---------------------------------------------------------------------------
async function loadVlogs() {
  const box = $("#vlogs");
  let list;
  try {
    list = await api("/api/vlogs");
  } catch (e) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = e.message;
    return;
  }
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("vlog.none");
    return;
  }
  for (const v of list) {
    const el = document.createElement("div");
    el.className = "proj";
    el.innerHTML = '<div class="proj-title"></div><div class="proj-meta"></div><button class="proj-del">✕</button>';
    $(".proj-title", el).textContent = v.name;
    const parts = [tr("vlog.clipsN", { n: v.clips })];
    if (v.used) parts.push(fmtMin(v.duration));
    if (v.job) parts.push(tr("vlog.merging"));
    else if (v.project) parts.push(tr("vlog.merged"));
    parts.push(new Date(v.created * 1000).toLocaleString());
    $(".proj-meta", el).textContent = parts.join(" · ");
    $(".proj-del", el).title = tr("vlog.delete");
    el.onclick = () => openVlog(v.id).catch((e) => toast(e.message, true));
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("vlog.deleteConfirm", { name: v.name }))) return;
      try {
        await api(`/api/vlogs/${v.id}`, { method: "DELETE" });
      } catch (err) {
        toast(err.message, true);
      }
      loadVlogs();
    };
    box.appendChild(el);
  }
}

async function newVlogWithFiles(files) {
  if (!files.length) return;
  try {
    const v = await api("/api/vlogs", { json: {} });
    await openVlog(v.id);
    await uploadVlogFiles(files);
  } catch (e) {
    toast(e.message, true);
  }
}

$("#vlogFileInput").onchange = (e) => {
  newVlogWithFiles([...e.target.files]);
  e.target.value = "";
};

// ---------------------------------------------------------------------------
// Opening / closing a draft
// ---------------------------------------------------------------------------
async function openVlog(vid) {
  const data = await api(`/api/vlogs/${vid}`);
  closeLibrary();     // library.js
  closeReference();   // templates.js
  closePlan();        // plans.js
  vl.data = data;
  $("#home").classList.add("hidden");
  $("#editor").classList.add("hidden");
  $("#vlogPage").classList.remove("hidden");
  $("#vlogJob").classList.add("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", "#vlog/" + vid);
  renderVlog();
  if (data.job) followMerge(vid, data.job);
}

function closeVlog() {
  vl.data = null;
  $("#vlogPage").classList.add("hidden");
  $("#vlogJob").classList.add("hidden");
}

async function reloadVlog() {
  if (!vl.data) return;
  const vid = vl.data.id;
  const data = await api(`/api/vlogs/${vid}`);
  if (vl.data && vl.data.id === vid) {
    vl.data = data;
    renderVlog();
  }
}

/** Saves a change ({order}, {on}, {sort}, {name}) and redraws from what the server kept. */
async function saveVlog(body) {
  const vid = vl.data.id;
  try {
    await api(`/api/vlogs/${vid}`, { method: "PUT", json: body });
  } catch (e) {
    toast(e.message, true);
  }
  await reloadVlog();
}

// ---------------------------------------------------------------------------
// The draft page
// ---------------------------------------------------------------------------
const TAKEN_SRC = { meta: "vlog.src.meta", name: "vlog.src.name", modified: "vlog.src.modified", upload: "vlog.src.upload" };

function renderVlog() {
  const v = vl.data;
  const busy = vl.merging || !!v.job;
  if (document.activeElement !== $("#vlogName")) $("#vlogName").value = v.name;
  const used = v.clips.filter((c) => c.on);
  const secs = used.reduce((a, c) => a + c.meta.duration, 0);
  $("#vlogSum").textContent = [
    tr("vlog.sumClips", { n: v.clips.length, used: used.length }),
    fmtMin(secs),
    tr(v.sort === "time" ? "vlog.byTime" : "vlog.byHand"),
  ].join(" · ");
  $("#btnVlogSort").classList.toggle("hidden", v.sort === "time" || v.clips.length < 2);
  $("#btnVlogOpen").classList.toggle("hidden", !v.project);
  $("#btnVlogMerge").textContent = tr(v.project ? "vlog.remerge" : "vlog.merge");
  $("#btnVlogMerge").disabled = busy || vl.uploading || !used.length;
  $("#btnVlogSort").disabled = busy;

  const W = v.canvas && v.canvas[0], H = v.canvas && v.canvas[1];
  const vertical = (m) => m.h > m.w;
  $("#vlogNote").textContent = v.canvas
    ? tr(H > W ? "vlog.canvasV" : "vlog.canvasH", { w: W, h: H, fps: v.canvas[2] }) : "";

  const box = $("#vlogClips");
  box.innerHTML = "";
  if (!v.clips.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = tr("vlog.noClips");
    return;
  }
  let k = 0;
  for (const c of v.clips) {
    const el = document.createElement("div");
    el.className = "vclip" + (c.on ? "" : " off");
    el.dataset.id = c.id;
    el.draggable = !busy;
    el.innerHTML = `<span class="vc-handle">⠿</span><span class="vc-idx"></span><input type="checkbox">
      <img class="vc-thumb" alt=""><div class="vc-info"><b class="vc-name"></b><div class="vc-meta"></div></div>
      <button class="vc-del">✕</button>`;
    $(".vc-idx", el).textContent = c.on ? ++k : "";
    const cb = $("input", el);
    cb.checked = c.on;
    cb.disabled = busy;
    cb.title = tr("vlog.useTitle");
    cb.onchange = () => saveVlog({ on: { [c.id]: cb.checked } });
    if (c.thumb) $(".vc-thumb", el).src = `/api/vlogs/${v.id}/clips/${c.id}/thumb`;
    $(".vc-name", el).textContent = c.name;
    const meta = $(".vc-meta", el);
    const when = document.createElement("span");
    when.textContent = new Date(c.taken * 1000).toLocaleString() + " · " + tr(TAKEN_SRC[c.taken_src] || "vlog.src.upload");
    when.title = tr("vlog.srcTitle");
    meta.append(when, " · " + fmtMin(c.meta.duration) + " · " + `${c.meta.w}×${c.meta.h}`);
    const tag = (key) => {
      const t = document.createElement("span");
      t.className = "tag";
      t.textContent = tr(key);
      meta.append(t);
    };
    if (v.canvas && vertical(c.meta) !== H > W) tag(H > W ? "vlog.tagLandscape" : "vlog.tagPortrait");
    if (!c.meta.acodec) tag("vlog.tagSilent");
    const del = $(".vc-del", el);
    del.title = tr("vlog.remove");
    del.disabled = busy;
    del.onclick = async () => {
      if (!confirm(tr("vlog.removeConfirm", { name: c.name }))) return;
      try {
        await api(`/api/vlogs/${v.id}/clips/${c.id}`, { method: "DELETE" });
      } catch (e) {
        toast(e.message, true);
      }
      reloadVlog();
    };
    dragRow(el);
    box.appendChild(el);
  }
}

// Drag a row by its handle (or anywhere on it) to a new place; the line above/below shows where it lands
function dragRow(el) {
  el.addEventListener("dragstart", (e) => {
    vl.dragId = el.dataset.id;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", el.dataset.id);
    el.classList.add("dragging");
  });
  el.addEventListener("dragend", () => {
    vl.dragId = null;
    $$(".vclip").forEach((r) => r.classList.remove("dragging", "drop-before", "drop-after"));
  });
  el.addEventListener("dragover", (e) => {
    if (!vl.dragId || vl.dragId === el.dataset.id) return;
    e.preventDefault();
    const r = el.getBoundingClientRect();
    const after = e.clientY > r.top + r.height / 2;
    $$(".vclip").forEach((x) => x.classList.remove("drop-before", "drop-after"));
    el.classList.add(after ? "drop-after" : "drop-before");
  });
  el.addEventListener("drop", (e) => {
    if (!vl.dragId) return;
    e.preventDefault();
    const ids = vl.data.clips.map((c) => c.id).filter((id) => id !== vl.dragId);
    const at = ids.indexOf(el.dataset.id) + (el.classList.contains("drop-after") ? 1 : 0);
    ids.splice(at, 0, vl.dragId);
    vl.dragId = null;
    saveVlog({ order: ids });
  });
}

$("#vlogName").onchange = (e) => {
  const name = e.target.value.trim();
  if (name && vl.data) saveVlog({ name });
};
$("#btnVlogSort").onclick = () => saveVlog({ sort: "time" });
$("#btnVlogAdd").onclick = () => $("#vlogAddInput").click();
$("#vlogAddInput").onchange = (e) => {
  uploadVlogFiles([...e.target.files]);
  e.target.value = "";
};
$("#btnVlogOpen").onclick = () => {
  const pid = vl.data.project;
  closeVlog();
  openProject(pid).catch((e) => { toast(e.message, true); showHome(); });
};
$("#btnVlogMerge").onclick = () => startMerge();

// ---------------------------------------------------------------------------
// Uploading
// ---------------------------------------------------------------------------
function uploadVlogClip(vid, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    // The file's modified time is the fallback when neither the video nor its name says when it was shot
    xhr.open("POST", `/api/vlogs/${vid}/clips?name=${encodeURIComponent(file.name)}&modified=${file.lastModified || ""}`);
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

async function uploadVlogFiles(files) {
  if (!vl.data || !files.length) return;
  const vid = vl.data.id;
  const box = $("#vlogJob");
  box.classList.remove("hidden", "error");
  vl.uploading = true;
  renderVlog();
  const total = files.reduce((a, f) => a + f.size, 0) || 1;
  let sent = 0;
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    $("span", box).textContent = tr("vlog.uploading", { i: i + 1, n: files.length, name: f.name });
    try {
      await uploadVlogClip(vid, f, (p) => { $(".job-bar div", box).style.width = ((sent + p * f.size) / total * 100) + "%"; });
    } catch (e) {
      toast(e.message, true);
    }
    sent += f.size;
    if (vl.data && vl.data.id === vid) await reloadVlog();
  }
  vl.uploading = false;
  if (vl.data && vl.data.id === vid) {
    box.classList.add("hidden");
    renderVlog();
  }
}

// ---------------------------------------------------------------------------
// Joining
// ---------------------------------------------------------------------------
async function startMerge() {
  const v = vl.data;
  if (v.project && !confirm(tr("vlog.remergeConfirm"))) return;
  try {
    const job = await api(`/api/vlogs/${v.id}/merge`, { method: "POST" });
    await followMerge(v.id, job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Show a running join on the draft page; when done, open the new project in subtitle editing. */
async function followMerge(vid, jid) {
  const here = () => vl.data && vl.data.id === vid;
  vl.merging = true;
  renderVlog();
  try {
    const done = await watchJob(jid, $("#vlogJob"));
    if (done.note) toast(done.note, true); else toast(done.message);
    if (here() && done.result) {
      closeVlog();
      await openProject(done.result);
    }
  } catch (e) {
    if (here()) toast(e.message, true);
  } finally {
    vl.merging = false;
    if (here()) await reloadVlog();
  }
}

// Drag and drop: on the "Vlog" home entry = new draft; on an open draft = add to it. Rows dragged inside the
// list (no files) are handled by dragRow.
const vlogHomeActive = () => !$("#home").classList.contains("hidden") && !$("#entryVlog").classList.contains("hidden");
const vlogPageActive = () => !$("#vlogPage").classList.contains("hidden");
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, (e) => {
  if (!hasFiles(e)) return;
  if (vlogHomeActive()) $("#vlogDrop").classList.add("over");
  if (vlogPageActive()) $("#vlogPage").classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, () => {
  $("#vlogDrop").classList.remove("over");
  $("#vlogPage").classList.remove("over");
}));
document.addEventListener("drop", (e) => {
  const files = [...(e.dataTransfer?.files || [])];
  if (!files.length) return;
  if (vlogHomeActive()) newVlogWithFiles(files);
  else if (vlogPageActive()) uploadVlogFiles(files);
});
