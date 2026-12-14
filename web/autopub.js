// ---------------------------------------------------------------------------
// Publishing (the lower part of the 发布 / Publish tab, for the platform chosen at the top).
// Bilibili and Xiaohongshu: a browser window opens the site's upload page and fills in the video, title, description,
// tags / topics, cover, schedule and AI declaration (studio/autopub.py); it never clicks 发布 — the user checks the
// page and clicks it, and the window notices when it's posted. Each site is signed in once, in its own window.
// YouTube: uploads through the official API (studio/youtube.py) after connecting a Google account with the user's
// own OAuth client file. The records list every attempt for this project.
// ---------------------------------------------------------------------------
const AP = {
  acc: null, assets: null, pid: null, jobs: {},   // jobs: platform -> {id, kind, job}
  opts: JSON.parse(localStorage.getItem("apOpts") || "{}"),
};
const AP_CATEGORIES = ["22", "19", "24", "27", "26", "10", "15", "17", "20", "28", "1", "2", "23", "25"];
const apOpt = (p, k, dflt) => ((AP.opts[p] || {})[k] ?? dflt);
function apRemember(p, k, v) {
  AP.opts[p] = { ...(AP.opts[p] || {}), [k]: v };
  localStorage.setItem("apOpts", JSON.stringify(AP.opts));
}

/** The tab was opened (publish.js) */
async function apShow() {
  const pid = state.project && state.project.id;
  if (!pid) return;
  if (AP.pid !== pid) { AP.pid = pid; AP.assets = null; }
  apRender();
  await Promise.all([apAccounts(), apCoverSync().then(apAssets)]);
}
/** The covers published are the exports kept in the project (cover/export_16x9.jpg ...): where the Cover tab's design
 *  changed after the last export, export again now (kept in the project, not downloaded) */
async function apCoverSync() {
  try {
    const st = await coverExportState();
    const old = Object.keys(st).filter((r) => st[r] === "old");
    if (old.length) await coverRefreshExports(old);
    return old.length > 0;
  } catch (e) { toast(e.message, true); return false; }
}
async function apAccounts() {
  try { AP.acc = await api("/api/autopub/accounts"); } catch (e) { toast(e.message, true); return; }
  // Windows or uploads still going (e.g. after reloading the page): follow them again
  for (const [p, jid] of Object.entries(AP.acc.busy || {})) {
    if (/^[0-9a-f]{10}$/.test(jid) && !(AP.jobs[p] && AP.jobs[p].id === jid)) apWatch(p, jid, "publish");
  }
  apRender();
}
async function apAssets() {
  const pid = AP.pid;
  if (!pid) return;
  try {
    const a = await api(`/api/projects/${pid}/autopub`);
    if (AP.pid === pid) AP.assets = a;
  } catch (e) { toast(e.message, true); }
  apRender();
}
/** publish.js switched the platform */
function apPlatform() { apRender(); }

// ---------------------------------------------------------------------------
// Drawing
// ---------------------------------------------------------------------------
function apRender() {
  if (!$("#apBox")) return;
  const p = PB.platform, acc = AP.acc, a = AP.assets, yt = p === "yt";
  $("#apH").textContent = tr("ap.h." + p);

  // Account
  const info = acc ? acc[p] : null;
  let line = tr("ap.checking");
  if (info) {
    if (yt && !info.client) line = tr("ap.ytNoClient");
    else if (yt && info.expired) line = tr("ap.ytExpired");
    else if (info.ok) line = tr("ap.signedIn", { name: info.name ? ` · ${info.name}` : "" });
    else line = tr(yt ? "ap.ytNotConnected" : "ap.signedOut");
  }
  $("#apAccount").textContent = line;
  $("#apAccount").classList.toggle("ok", !!(info && info.ok && !info.expired));
  const job = AP.jobs[p], running = !!(job && !job.over);
  $("#apLogin").textContent = tr(yt ? "ap.ytConnect" : (info && info.ok ? "ap.relogin" : "ap.login"));
  $("#apLogin").classList.toggle("hidden", yt && !(info && info.client));
  $("#apLogin").disabled = running;
  $("#apCheck").classList.toggle("hidden", !(info && info.ok));
  $("#apCheck").disabled = running;
  $("#apLogout").classList.toggle("hidden", !(info && (info.ok || (yt && info.client))));
  $("#apLogout").textContent = tr(yt ? "ap.ytDisconnect" : "ap.logout");
  $("#apLogout").disabled = running;
  $("#apYtSetup").classList.toggle("hidden", !yt);
  $("#apYtClientState").textContent = yt && info && info.client ? tr("ap.ytClientOk", { project: info.project || "" }) : "";
  $("#apYtClient").textContent = tr(yt && info && info.client ? "ap.ytClientAgain" : "ap.ytClient");

  // Video
  const vids = (a && a.videos) || [];
  const keepV = $("#apVideo").value;
  $("#apVideo").innerHTML = vids.length
    ? vids.map((v) => `<option value="${esc(v.name)}">${esc(v.name)} · ${(v.size / 1e6).toFixed(0)} MB${v.last ? " · " + esc(tr("ap.lastExport")) : ""}</option>`).join("")
    : `<option value="">${esc(tr(a ? "ap.noVideo" : "ap.loading"))}</option>`;
  if (vids.some((v) => v.name === keepV)) $("#apVideo").value = keepV;

  // Cover
  const cv = (a && a.covers) || {}, has43 = !!cv["4x3"], has169 = !!cv["16x9"];
  let opts = [], dflt = "none", note = "";
  if (p === "bili") {
    if (has43 || has169) opts.push(["auto", tr("ap.coverBili")]);
    opts.push(["none", tr("ap.coverNoneBili")]);
    dflt = has43 || has169 ? "auto" : "none";
    note = !has43 && !has169 ? tr("ap.coverNone") : !has43 ? tr("ap.cover43From169") : "";
  } else if (p === "xhs") {
    if (has43) opts.push(["4x3", "4:3"]);
    if (has169) opts.push(["16x9", "16:9"]);
    opts.push(["none", tr("ap.coverNoneXhs")]);
    dflt = a && a.portrait ? "none" : has43 ? "4x3" : has169 ? "16x9" : "none";
    note = a && a.portrait ? tr("ap.coverPortrait") : !has43 && !has169 ? tr("ap.coverNone") : "";
  } else {
    if (has169 || has43) opts.push(["auto", has169 ? "16:9" : "4:3"]);
    opts.push(["none", tr("ap.coverNoneYt")]);
    dflt = has169 || has43 ? "auto" : "none";
    note = !has169 && !has43 ? tr("ap.coverNone") : !has169 ? tr("ap.coverYt43") : "";
  }
  const wantC = apOpt(p, "cover", dflt);
  $("#apCover").innerHTML = opts.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("");
  $("#apCover").value = opts.some(([v]) => v === wantC) ? wantC : (opts.some(([v]) => v === dflt) ? dflt : "none");
  $("#apCoverNote").textContent = note;
  // The pictures that will be uploaded, and where each goes
  const pick = $("#apCover").value;
  let pics = [];
  if (pick !== "none") {
    if (p === "bili") pics = [[has43 ? "4x3" : "16x9", tr("ap.picBili43")], ["16x9", tr("ap.picBili169")]];
    else if (p === "yt") pics = [[has169 ? "16x9" : "4x3", tr("ap.picYt")]];
    else pics = [[pick, tr("ap.picXhs")]];
  }
  $("#apCoverPics").innerHTML = pics.filter(([r]) => cv[r]).map(([r, label]) => {
    const c = cv[r], when = new Date(c.time * 1000).toLocaleString(LANG === "zh" ? "zh-CN" : "en",
      { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
    return `<figure class="ap-pic"><img src="/api/projects/${AP.pid}/cover/file/${encodeURIComponent(c.name)}?t=${c.time}" alt="">
      <figcaption>${esc(label)}<span>${esc(tr("ap.picTime", { t: when }))}</span></figcaption></figure>`;
  }).join("");

  // Schedule, AI, YouTube options
  $("#apSchedNote").textContent = tr("ap.schedNote." + p);
  $("#apAiRow").classList.toggle("hidden", yt);
  $("#apAi").checked = !!apOpt(p, "ai", false);
  $("#apYtOpts").classList.toggle("hidden", !yt);
  if (yt) {
    $("#apPrivacy").value = apOpt("yt", "privacy", "public");
    $("#apCategory").value = apOpt("yt", "category", "22");
    $("#apTitleMode").value = apOpt("yt", "title_mode", "both");
    $("#apSynthetic").checked = !!apOpt("yt", "synthetic", false);
  }
  $("#apHint").textContent = tr(yt ? "ap.hintYt" : "ap.hintBrowser", { p: pubName(p) });
  apGoLabel();
  $("#apGo").disabled = running || !vids.length || !(info && info.ok) || (yt && info.expired);
  $("#apStop").classList.toggle("hidden", !running);
  apJobView();
  apRecords();
}
/** The button says what will happen */
function apGoLabel() {
  const p = PB.platform;
  let k = p === "bili" ? "ap.goBili" : p === "xhs" ? "ap.goXhs" : "ap.goYt." + $("#apPrivacy").value;
  if (p === "yt" && $("#apSchedOn").checked) k = "ap.goYt.scheduled";
  $("#apGo").textContent = tr(k);
}
const AP_STEP = ["video", "title", "desc", "tags", "ai", "schedule", "upload", "cover"];
const apStep = (p, s) => tr(s === "tags" && p === "xhs" ? "ap.step.topics" : "ap.step." + s);
/** The running (or last) job of the shown platform */
function apJobView() {
  const p = PB.platform, j = AP.jobs[p], box = $("#apJob");
  box.classList.toggle("hidden", !j);
  $("#apResult").innerHTML = "";
  if (!j || !j.job) return;
  const job = j.job, r = job.result || {};
  $(".job-bar div", box).style.width = ((job.status === "running" ? job.progress : 1) * 100).toFixed(1) + "%";
  $("span", box).textContent = job.status === "error" ? job.error : job.message;
  box.classList.toggle("error", job.status === "error");
  const parts = [];
  if (r.filled && r.filled.length) parts.push(`<p>${esc(tr("ap.filled", { list: r.filled.filter((s) => AP_STEP.includes(s)).map((s) => apStep(p, s)).join("、") }))}</p>`);
  if (r.skipped && r.skipped.length) {
    parts.push(`<p class="warn">${esc(tr("ap.byHand"))}</p><ul>` + r.skipped.map((s) =>
      `<li><b>${esc(apStep(p, s.step))}</b> <small>${esc(s.why)}</small></li>`).join("") + "</ul>");
  }
  for (const n of r.notes || []) parts.push(`<p class="warn">${esc(tr("ap.note." + n.key, n))}</p>`);
  if (r.thumb_error) parts.push(`<p class="warn">${esc(tr("ap.thumbFailed", { why: r.thumb_error }))}</p>`);
  if (r.url) parts.push(`<p><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.url)}</a></p>`);
  $("#apResult").innerHTML = parts.join("");
}
function apRecords() {
  const p = PB.platform, list = ((AP.assets && AP.assets.records) || []).filter((r) => r.platform === p);
  $("#apRecordsH").classList.toggle("hidden", !list.length);
  $("#apRecords").innerHTML = list.slice(0, 20).map((r) => {
    const when = new Date(r.time * 1000).toLocaleString(LANG === "en" ? "en-GB" : "zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    const sched = r.schedule ? " · " + tr("ap.recSched", { t: new Date(r.schedule).toLocaleString(LANG === "en" ? "en-GB" : "zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) }) : "";
    const link = r.url ? ` · <a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.url.replace(/^https?:\/\//, ""))}</a>` : "";
    const hand = (r.skipped || []).length ? ` · ${esc(tr("ap.recHand", { list: r.skipped.map((s) => apStep(p, s.step)).join("、") }))}` : "";
    const err = r.error ? `<small>${esc(r.error)}</small>` : "";
    return `<div class="ap-rec ${esc(r.status)}"><span>${esc(when)}</span><b>${esc(tr("ap.status." + r.status))}</b>` +
      `<span class="ap-rec-t">${esc(r.title || r.file)}${sched}${link}${hand}</span>${err}</div>`;
  }).join("");
}

// ---------------------------------------------------------------------------
// Jobs
// ---------------------------------------------------------------------------
async function apWatch(p, jid, kind) {
  AP.jobs[p] = { id: jid, kind, job: null, over: false };
  apRender();
  while (AP.jobs[p] && AP.jobs[p].id === jid) {
    let j;
    try { j = await api(`/api/jobs/${jid}`); } catch { j = null; }
    if (!AP.jobs[p] || AP.jobs[p].id !== jid) return;
    if (!j) { AP.jobs[p].over = true; break; }
    AP.jobs[p].job = j;
    if (PB.platform === p) { apJobView(); }
    if (j.status !== "running") {
      AP.jobs[p].over = true;
      if (j.status === "error" && kind !== "publish") toast(j.error, true);
      break;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  await Promise.all([apAccounts(), apAssets()]);
}
$("#apGo").onclick = async () => {
  const p = PB.platform, pid = AP.pid;
  if (!pid) return;
  const body = { video: $("#apVideo").value, cover: $("#apCover").value, ai: $("#apAi").checked, schedule: "" };
  if ($("#apSchedOn").checked) {
    const d = new Date($("#apSched").value);
    if (isNaN(d)) return toast(tr("ap.badTime"), true);
    body.schedule = d.toISOString();
  }
  if (p === "yt") {
    Object.assign(body, { privacy: $("#apPrivacy").value, category: $("#apCategory").value,
      title_mode: $("#apTitleMode").value, synthetic: $("#apSynthetic").checked });
    if (!confirm(tr("ap.confirmYt", { what: $("#apGo").textContent }))) return;
  }
  await pubFlush();
  if (body.cover !== "none" && await apCoverSync()) await apAssets();
  try {
    const r = await api(`/api/projects/${pid}/autopub/${p}`, { json: body });
    apWatch(p, r.job, "publish");
  } catch (e) { toast(e.message, true); }
};
$("#apStop").onclick = async () => {
  const j = AP.jobs[PB.platform];
  if (!j || j.over) return;
  if (j.kind === "publish" && PB.platform === "yt" && !confirm(tr("ap.stopYt"))) return;
  try { await api(`/api/autopub/jobs/${j.id}/cancel`, { method: "POST" }); } catch (e) { toast(e.message, true); }
};
$("#apLogin").onclick = async () => {
  const p = PB.platform;
  if (p === "yt") {
    const w = window.open("about:blank", "ytAuth", "width=520,height=720");   // opened now, or it is blocked
    try {
      const r = await api("/api/autopub/yt/auth");
      if (w) w.location = r.url; else location.assign(r.url);
    } catch (e) { if (w) w.close(); toast(e.message, true); }
    return;
  }
  try {
    const r = await api(`/api/autopub/${p}/login`, { method: "POST" });
    apWatch(p, r.job, "login");
  } catch (e) { toast(e.message, true); }
};
window.addEventListener("message", (e) => {
  if (e.origin === location.origin && e.data && "ytAuth" in e.data) apAccounts();
});
$("#apCheck").onclick = async () => {
  const p = PB.platform, b = $("#apCheck");
  b.disabled = true;
  b.textContent = tr("ap.checkingBtn");
  try {
    AP.acc = await api(`/api/autopub/${p}/check`, { method: "POST" });
    toast(tr(AP.acc[p].ok ? "ap.checkOk" : "ap.checkNo"), !AP.acc[p].ok);
  } catch (e) { toast(e.message, true); await apAccounts(); }
  b.textContent = tr("ap.check");
  apRender();
};
$("#apLogout").onclick = async () => {
  const p = PB.platform;
  if (!confirm(tr(p === "yt" ? "ap.ytDisconnectConfirm" : "ap.logoutConfirm", { p: pubName(p) }))) return;
  try { AP.acc = await api(`/api/autopub/${p}/logout`, { method: "POST" }); } catch (e) { toast(e.message, true); }
  apRender();
};
$("#apYtClient").onclick = () => $("#apYtClientFile").click();
$("#apYtClientFile").onchange = async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  try {
    AP.acc = await api("/api/autopub/yt/client", { method: "POST", body: await f.arrayBuffer() });
    toast(tr("ap.ytClientSaved"));
  } catch (err) { toast(err.message, true); }
  apRender();
};

// ---------------------------------------------------------------------------
// Options
// ---------------------------------------------------------------------------
$("#apCover").onchange = () => { apRemember(PB.platform, "cover", $("#apCover").value); apRender(); };
$("#apAi").onchange = () => apRemember(PB.platform, "ai", $("#apAi").checked);
for (const [sel, k] of [["#apPrivacy", "privacy"], ["#apCategory", "category"], ["#apTitleMode", "title_mode"]]) {
  $(sel).onchange = () => { apRemember("yt", k, $(sel).value); apGoLabel(); };
}
$("#apSynthetic").onchange = () => apRemember("yt", "synthetic", $("#apSynthetic").checked);
/** A time to start from: tomorrow, at the next full hour */
function apDefaultTime() {
  const d = new Date(Date.now() + 86400000);
  d.setMinutes(0, 0, 0);
  d.setHours(d.getHours() + 1);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:00`;
}
$("#apSchedOn").onchange = () => {
  $("#apSched").disabled = !$("#apSchedOn").checked;
  if ($("#apSchedOn").checked && !$("#apSched").value) $("#apSched").value = apDefaultTime();
  apGoLabel();
};
$("#apSched").disabled = true;
$("#apCategory").innerHTML = AP_CATEGORIES.map((c) => `<option value="${c}" data-i18n="ap.cat.${c}">${esc(tr("ap.cat." + c))}</option>`).join("");
