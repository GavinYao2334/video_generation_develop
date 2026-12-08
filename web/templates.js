/* Reference videos and style templates: the two lists on the "Footage to video" home entry, and the page that shows
 * a reference video's shots (left) next to the template made from it (right).
 * Loaded after app.js and library.js and uses their helpers ($, api, toast, watchJob, tr, uploadOne, fmtSec,
 * startHover, stopHover). */
"use strict";

const refp = {
  lib: null,       // the open reference video (library.json + stats), or null when only a template is open
  tpl: null,       // its template, or null
  secs: [],        // template sections being edited
  refresh: null,   // timer that reloads the reference while a job runs
  segsSig: "",     // what the shot list was last drawn from
};
const VIDEO_RE = /\.(mp4|mov|m4v|mkv|webm|avi|flv|wmv|3gp|mts|m2ts|ts)$/i;
let refListTimer = null;

// ---------------------------------------------------------------------------
// Home page lists
// ---------------------------------------------------------------------------
function homeList(box, items, emptyText, fill) {
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = emptyText;
    return;
  }
  for (const it of items) {
    const el = document.createElement("div");
    el.className = "proj";
    el.innerHTML = '<div class="proj-title"></div><div class="proj-meta"></div><button class="proj-del">✕</button>';
    fill(it, el);
    box.appendChild(el);
  }
}

async function loadTemplates() {
  const box = $("#templates");
  let list;
  try {
    list = await api("/api/templates");
  } catch (e) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = e.message;
    return;
  }
  homeList(box, list, tr("tpl.none"), (t, el) => {
    $(".proj-title", el).textContent = t.name;
    let meta = tr("tpl.meta", { n: t.shot_count, dur: t.duration, s: t.sections });
    if (t.reference_name) meta += " · " + tr("tpl.metaFrom", { name: t.reference_name });
    $(".proj-meta", el).textContent = meta;
    const sum = document.createElement("div");
    sum.className = "proj-sum";
    sum.textContent = t.summary || "";
    el.appendChild(sum);
    $(".proj-del", el).title = tr("tpl.delete");
    el.onclick = () => openTemplate(t.id).catch((e) => toast(e.message, true));
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("tpl.deleteConfirm", { name: t.name }))) return;
      try {
        await api(`/api/templates/${t.id}`, { method: "DELETE" });
      } catch (err) {
        toast(err.message, true);
      }
      loadTemplates();
    };
  });
}

async function loadReferences() {
  clearTimeout(refListTimer);
  const box = $("#references");
  let list;
  try {
    list = await api("/api/libraries?kind=reference");
  } catch (e) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = e.message;
    return;
  }
  homeList(box, list, tr("ref.none"), (l, el) => {
    $(".proj-title", el).textContent = l.name;
    const parts = l.job ? [tr("lib.analyzing")] : [tr("ref.metaShots", { n: l.shots, dur: l.duration }),
      l.template ? tr("ref.metaTpl") : tr("ref.metaNoTpl")];
    if (l.discarded) parts.push(tr("ref.metaDiscarded"));
    $(".proj-meta", el).textContent = parts.join(" · ");
    $(".proj-del", el).title = tr("ref.delete");
    el.onclick = () => openReference(l.id).catch((e) => toast(e.message, true));
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(tr("ref.deleteConfirm", { name: l.name }))) return;
      try {
        await api(`/api/libraries/${l.id}`, { method: "DELETE" });
      } catch (err) {
        toast(err.message, true);
      }
      loadReferences();
    };
  });
  // While some are being analyzed, keep the list current
  if (list.some((l) => l.job)) refListTimer = setTimeout(() => { if (libHomeActive()) loadReferences(); }, 3000);
}

/** Each dropped video becomes its own reference. One video: open it; several: stay on the list. */
async function newReferences(files) {
  const videos = files.filter((f) => f.type.startsWith("video/") || VIDEO_RE.test(f.name));
  for (const f of files) if (!videos.includes(f)) toast(tr("ref.videoOnly", { name: f.name }), true);
  if (!videos.length) return;
  const bar = $("#refUploadBar");
  bar.classList.remove("hidden");
  const total = videos.reduce((a, f) => a + f.size, 0) || 1;
  let sent = 0, last = null;
  for (const f of videos) {
    try {
      const l = await api("/api/libraries", { json: { name: f.name.replace(/\.[^.]+$/, ""), kind: "reference" } });
      try {
        await uploadOne(l.id, f, (p) => { $("div", bar).style.width = ((sent + p * f.size) / total * 100) + "%"; });
      } catch (e) {
        await api(`/api/libraries/${l.id}`, { method: "DELETE" }).catch(() => {});
        throw e;
      }
      await api(`/api/libraries/${l.id}/analyze`, { method: "POST" });
      last = l.id;
    } catch (e) {
      toast(e.message, true);
    }
    sent += f.size;
  }
  bar.classList.add("hidden");
  $("div", bar).style.width = "0";
  if (videos.length === 1 && last) openReference(last).catch((e) => toast(e.message, true));
  else loadReferences();
}

$("#refFileInput").onchange = (e) => {
  newReferences([...e.target.files]);
  e.target.value = "";
};

// ---------------------------------------------------------------------------
// Opening / closing the page
// ---------------------------------------------------------------------------
function showRefPage() {
  closePlan();   // plans.js
  closeLibrary();
  $("#home").classList.add("hidden");
  $("#editor").classList.add("hidden");
  $("#refPage").classList.remove("hidden");
  $("#projName").textContent = "";
}

async function openReference(lid) {
  const data = await api(`/api/libraries/${lid}`);
  if (data.kind !== "reference") return openLibrary(lid);
  const tpl = data.template ? await api(`/api/templates/${data.template}`).catch(() => null) : null;
  closeReference();
  refp.lib = data;
  refp.tpl = tpl;
  showRefPage();
  history.replaceState(null, "", "#ref/" + lid);
  renderRef();
  renderTplPane();
  const llmJob = data.template_job || data.understand_job;
  if (llmJob) followRef(llmJob, true);
  else if (data.job) followRef(data.job);
  // Left unanalyzed (e.g. the program was closed halfway): carry on
  else if (data.sources.some((s) => s.status === "new" || s.asr === "pending")) startRefAnalysis();
}

async function openTemplate(tid) {
  const tpl = await api(`/api/templates/${tid}`);
  if (tpl.reference_exists) return openReference(tpl.reference);
  closeReference();
  refp.tpl = tpl;
  showRefPage();
  history.replaceState(null, "", "#tpl/" + tid);
  renderRef();
  renderTplPane();
}

function closeReference() {
  clearInterval(refp.refresh);
  refp.refresh = null;
  refp.lib = refp.tpl = null;
  refp.segsSig = "";
  stopHover();
  $("#refPage").classList.add("hidden");
  $("#refJob").classList.add("hidden");
}

async function reloadRef() {
  if (!refp.lib) return;
  const data = await api(`/api/libraries/${refp.lib.id}`);
  if (refp.lib && refp.lib.id === data.id) {
    refp.lib = data;
    renderRef();
  }
}

// ---------------------------------------------------------------------------
// Left side and head: the reference video
// ---------------------------------------------------------------------------
const refAnalyzed = (d) => d.sources.length && d.sources.every((s) => s.status !== "new" && s.asr !== "pending");

function renderRef() {
  const d = refp.lib, t = refp.tpl;
  const name = $("#refName");
  if (document.activeElement !== name) name.value = d ? d.name : (t ? t.name : "");
  name.disabled = !d;
  const st = d && d.stats;
  $("#refSum").textContent = !st || !st.shot_count ? "" : [tr("ref.sum", { n: st.shot_count, dur: st.duration, avg: st.avg_shot }),
    st.speech_cps ? tr("ref.sumSpeech", { cps: st.speech_cps }) : tr("ref.sumNoSpeech")].join(" · ");
  const src = d && d.sources[0];
  $("#btnRefDiscard").classList.toggle("hidden", !src || !!src.discarded);
  $("#btnTplMake").classList.toggle("hidden", !d);
  $("#btnTplMake").textContent = t ? tr("tpl.remake") : tr("tpl.make");
  const running = refp.refresh !== null;
  $("#btnTplMake").disabled = running || !d || !refAnalyzed(d) || !d.shots.length;
  $("#btnRefDiscard").disabled = running || !d || !refAnalyzed(d);
  const u = d && d.usage;
  $("#refSpent").textContent = !u || !u.calls ? ""
    : u.cost != null ? tr("ref.spentCost", { tokens: (u.prompt + u.completion).toLocaleString("en"), cost: u.cost.toFixed(2) })
      : tr("ref.spent", { tokens: (u.prompt + u.completion).toLocaleString("en") });
  renderRefSegs();
}

function renderRefSegs() {
  const d = refp.lib, t = refp.tpl;
  const shots = d ? [...d.shots].sort((a, b) => a.start - b.start) : [];
  const secs = t ? t.sections : [];
  const sig = JSON.stringify([d && d.id, shots.map((s) => [s.id, s.transcript, s.tags, s.tags_error]),
    secs.map((x) => [x.role, x.duration, x.first]), d && d.sources.map((s) => [s.status, s.discarded])]);
  if (sig === refp.segsSig) return;
  refp.segsSig = sig;
  stopHover();
  const box = $("#refSegs");
  box.innerHTML = "";
  const note = !d ? tr("tpl.refGone") : !shots.length ? (refAnalyzed(d) ? tr("ref.noShots") : tr("ref.waiting")) : "";
  if (note) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = note;
    return;
  }
  const playable = !d.sources[0].discarded;
  shots.forEach((s, k) => {
    const sec = secs.find((x) => x.first === k + 1);
    if (sec) {
      const h = document.createElement("div");
      h.className = "seg-sec";
      h.textContent = tr("tpl.secHead", { role: sec.role, dur: sec.duration });
      box.appendChild(h);
    }
    box.appendChild(segRow(s, k + 1, playable));
  });
}

function segRow(s, i, playable) {
  const el = document.createElement("div");
  el.className = "seg";
  el.innerHTML = '<div class="seg-media"><img loading="lazy" alt=""></div><div class="seg-body"><div class="seg-head"></div><div class="seg-text"></div></div>';
  $("img", el).src = `/api/libraries/${refp.lib.id}/kf/${s.keyframes[Math.min(1, s.keyframes.length - 1)].split("/").pop()}`;
  const t = s.tags;
  const head = [`#${i}`, `${fmtSec(s.start)}–${fmtSec(s.end)}`, `${s.duration.toFixed(1)}s`];
  if (t) head.push(tr(`size.${t.shot_size}`), tr(`cam.${t.camera}`));
  if (t && t.presenter) head.push(tr("ref.presenter"));
  $(".seg-head", el).textContent = head.join(" · ");
  const text = $(".seg-text", el);
  text.textContent = t ? t.content : s.tags_error ? tr("und.failedShort") : tr("ref.notTagged");
  if (!t && s.tags_error) {
    text.classList.add("err");
    text.title = tr("und.failed", { error: s.tags_error });
  }
  const lines = [];
  if (t && t.overlay_text) lines.push(`${tr("ref.overlay")}: ${t.overlay_text}`);
  if (t && t.technique) lines.push(`${tr("ref.technique")}: ${t.technique}`);
  if (s.transcript) lines.push(`${tr("shot.speech")}: ${s.transcript}`);
  for (const line of lines) {
    const div = document.createElement("div");
    div.className = "seg-line";
    div.textContent = line;
    $(".seg-body", el).appendChild(div);
  }
  if (playable) {
    const media = $(".seg-media", el);
    media.onmouseenter = () => startHover(media, refp.lib.id, s);
    media.onmouseleave = stopHover;
  }
  return el;
}

// ---------------------------------------------------------------------------
// Analysis and making the template
// ---------------------------------------------------------------------------
async function startRefAnalysis() {
  try {
    const job = await api(`/api/libraries/${refp.lib.id}/analyze`, { method: "POST" });
    await followRef(job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Follow a job on the open reference: analysis, or (llm = true) shot understanding / making the template. */
async function followRef(jid, llm = false) {
  const lid = refp.lib.id;
  clearInterval(refp.refresh);
  refp.refresh = setInterval(() => { reloadRef().catch(() => {}); }, 2000);
  $("#btnRefStop").classList.toggle("hidden", !llm);
  $("#btnRefStop").disabled = false;
  renderRef();
  try {
    const done = await watchJob(jid, $("#refJob"));
    if (refp.lib && refp.lib.id === lid) {
      toast(done.message);
      if (done.result) {
        refp.tpl = await api(`/api/templates/${done.result}`);
        renderTplPane();
      }
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("#btnRefStop").classList.add("hidden");
    if (refp.lib && refp.lib.id === lid) {
      clearInterval(refp.refresh);
      refp.refresh = null;
      refp.segsSig = "";
      await reloadRef();
      if (!$("#refJob").classList.contains("error")) $("#refJob").classList.add("hidden");
    }
  }
}

async function makeTemplate() {
  const d = refp.lib;
  if (!d) return;
  try {
    if (refp.tpl && !confirm(tr("tpl.remakeConfirm"))) return;
    // Show what it will cost before spending anything
    const est = await api(`/api/libraries/${d.id}/template/estimate`);
    const u = est.understand, tmodel = est.summary.model;
    const lines = [u.shots ? tr("tpl.confirm", { n: u.shots, vmodel: u.model, tmodel }) : tr("tpl.confirmSummary", { tmodel })];
    if (u.cached) lines.push(tr("und.cached", { n: u.cached }));
    const tokens = est.tokens.toLocaleString("en");
    lines.push(est.cost != null ? tr("und.estCost", { tokens, cost: est.cost.toFixed(2) }) : tr("und.estTokens", { tokens }));
    if (!confirm(lines.join("\n"))) return;
    const job = await api(`/api/libraries/${d.id}/template`, { method: "POST" });
    await followRef(job.id, true);
  } catch (e) {
    toast(e.message, true);
  }
}

$("#btnTplMake").onclick = makeTemplate;
$("#btnRefStop").onclick = async () => {
  $("#btnRefStop").disabled = true;
  await api(`/api/libraries/${refp.lib.id}/understand/stop`, { method: "POST" });
};
$("#btnRefDiscard").onclick = async () => {
  const d = refp.lib, src = d && d.sources[0];
  if (!src || !confirm(tr("ref.discardConfirm", { name: d.name }))) return;
  try {
    await api(`/api/libraries/${d.id}/files/${src.id}/discard`, { method: "POST" });
  } catch (e) {
    return toast(e.message, true);
  }
  refp.segsSig = "";
  reloadRef();
};
$("#refName").onchange = async (e) => {
  const name = e.target.value.trim();
  if (!name || !refp.lib) return;
  await api(`/api/libraries/${refp.lib.id}`, { method: "PUT", json: { name } });
  refp.lib.name = name;
};
$("#refName").onkeydown = (e) => { if (e.key === "Enter") e.target.blur(); };

// ---------------------------------------------------------------------------
// Right side: the template, editable
// ---------------------------------------------------------------------------
function renderTplPane() {
  const t = refp.tpl;
  $("#tplEmpty").classList.toggle("hidden", !!t);
  $("#tplForm").classList.toggle("hidden", !t);
  if (!t) {
    $("#tplWho").textContent = "";
    $("#tplEmpty").textContent = tr("tpl.emptyPane");
    return;
  }
  const who = [tr("tpl.by", { model: t.model })];
  if (t.edited) who.push(tr("tpl.edited"));
  if (!refp.lib && t.reference_name) who.push(tr("tpl.metaFrom", { name: t.reference_name }));
  $("#tplWho").textContent = "· " + who.join(" · ");
  $("#tpName").value = t.name;
  $("#tpSummary").value = t.summary;
  const st = t.stats;
  $("#tpStats").textContent = [tr("tpl.statsLine", { dur: st.duration, n: st.shot_count, avg: st.avg_shot, cuts: st.first3_cuts }),
    st.speech_cps ? tr("ref.sumSpeech", { cps: st.speech_cps }) : tr("ref.sumNoSpeech")].join(" · ");
  $("#tpRhythm").value = t.rhythm;
  $("#tpCaption").value = t.caption_style;
  $("#tpOverlay").value = t.overlay_style;
  $("#tpVoice").value = t.voiceover;
  $("#tpTips").value = (t.tips || []).join("\n");
  refp.secs = t.sections.map((x) => ({ ...x }));
  renderSecs();
}

function renderSecs() {
  const box = $("#tpSections");
  box.innerHTML = "";
  refp.secs.forEach((sec, k) => {
    const el = document.createElement("div");
    el.className = "sec";
    el.innerHTML = `<div class="sec-top"><input class="sec-role"> <input type="number" class="sec-dur" min="0" step="0.1">
        <span></span> <input type="number" class="sec-shots" min="0" step="1"> <span></span>
        <button class="btn ghost small icon sec-up">↑</button><button class="btn ghost small icon sec-down">↓</button>
        <button class="btn ghost small icon sec-del">✕</button></div>
      <label></label><textarea class="sec-visual" rows="2"></textarea>
      <label></label><input class="sec-copy">
      <label></label><input class="sec-overlay">`;
    const spans = $$(".sec-top > span", el);
    spans[0].textContent = tr("tpl.secSec");
    spans[1].textContent = tr("tpl.secShots");
    const labels = $$(":scope > label", el);
    ["tpl.secVisual", "tpl.secCopy", "tpl.secOverlay"].forEach((key, j) => { labels[j].textContent = tr(key); });
    $(".sec-role", el).placeholder = tr("tpl.secRole");
    const bind = (sel, field, num = false) => {
      const input = $(sel, el);
      input.value = sec[field] ?? "";
      input.oninput = () => { sec[field] = num ? +input.value || 0 : input.value; };
    };
    bind(".sec-role", "role");
    bind(".sec-dur", "duration", true);
    bind(".sec-shots", "shots", true);
    bind(".sec-visual", "visual");
    bind(".sec-copy", "copy_pattern");
    bind(".sec-overlay", "overlay");
    const move = (to) => {
      if (to < 0 || to >= refp.secs.length) return;
      refp.secs.splice(to, 0, refp.secs.splice(k, 1)[0]);
      renderSecs();
    };
    $(".sec-up", el).title = tr("tpl.secUp");
    $(".sec-down", el).title = tr("tpl.secDown");
    $(".sec-del", el).title = tr("tpl.secDel");
    $(".sec-up", el).onclick = () => move(k - 1);
    $(".sec-down", el).onclick = () => move(k + 1);
    $(".sec-del", el).onclick = () => { refp.secs.splice(k, 1); renderSecs(); };
    box.appendChild(el);
  });
}

$("#btnSecAdd").onclick = () => {
  refp.secs.push({ role: "", duration: 0, shots: 0, visual: "", copy_pattern: "", overlay: "", first: null, last: null });
  renderSecs();
  $$(".sec-role", $("#tpSections")).pop().focus();
};

$("#btnTplSave").onclick = async () => {
  const t = refp.tpl;
  if (!t) return;
  const body = {
    name: $("#tpName").value.trim(), summary: $("#tpSummary").value.trim(), rhythm: $("#tpRhythm").value.trim(),
    sections: refp.secs.map((x) => ({ ...x, role: x.role.trim(), visual: x.visual.trim(),
      copy_pattern: x.copy_pattern.trim(), overlay: x.overlay.trim() })),
    caption_style: $("#tpCaption").value.trim(), overlay_style: $("#tpOverlay").value.trim(),
    voiceover: $("#tpVoice").value.trim(), tips: $("#tpTips").value.split("\n").map((x) => x.trim()).filter(Boolean),
  };
  if (!body.name) return toast(tr("tpl.needName"), true);
  if (!body.sections.length || body.sections.some((x) => !x.role)) return toast(tr("tpl.needSection"), true);
  try {
    const doc = await api(`/api/templates/${t.id}`, { method: "PUT", json: body });
    refp.tpl = { ...doc, reference_exists: t.reference_exists };
  } catch (e) {
    return toast(e.message, true);
  }
  renderTplPane();
  renderRef();
  toast(tr("toast.saved"));
};

$("#btnTplDelete").onclick = async () => {
  const t = refp.tpl;
  if (!t || !confirm(tr("tpl.deleteConfirm", { name: t.name }))) return;
  try {
    await api(`/api/templates/${t.id}`, { method: "DELETE" });
  } catch (e) {
    return toast(e.message, true);
  }
  if (!refp.lib) return showHome();
  refp.tpl = null;
  renderTplPane();
  renderRef();
};
