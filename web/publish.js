// ---------------------------------------------------------------------------
// Titles, descriptions and tags (the 发布 / Publish tab): the text model reads the subtitles left in the cut and writes
// title candidates (pick one, or edit it), a description of the main content, and tags (with the description). Three
// versions, switched at the top: Bilibili (Chinese), YouTube (titles in English and Chinese, the English written for
// viewers who don't read Chinese; the description is the Bilibili one translated into English; together they go
// English first: "English | 中文") and Xiaohongshu (a title of 20 characters at most, a post body, and topics). Each ask can take a request to steer it; left empty, the defaults in
// studio/publish.py apply. Asking again for titles adds new ones on top, different from the earlier ones.
// Everything is kept in the project (publish.json) for publishing (autopub.js); hand edits save as you type.
// ---------------------------------------------------------------------------
const PB_PLATFORMS = ["bili", "yt", "xhs"];
const PB = {
  pid: null, data: null, est: null, note: null, loading: null, dirty: false, saveTimer: 0,
  platform: PB_PLATFORMS.includes(localStorage.getItem("pubPlatform")) ? localStorage.getItem("pubPlatform") : "bili",
  busy: {}, fresh: { bili: new Set(), yt: new Set(), xhs: new Set() },   // fresh: candidates from the last ask, marked "new"
};
const PB_LIMIT = {
  bili: { title: 80, description: 2000, tags: 10 }, yt: { title: 100, description: 5000, tags: 500 },
  xhs: { title: 20, description: 1000, tags: 10 },
};
// Per platform: which box holds which saved field, and its buttons
const PB_UI = {
  bili: {
    fields: { title: "#pubTitle", description: "#pubDesc", tags: "#pubTags", title_prompt: "#pubTitlePrompt",
      desc_prompt: "#pubDescPrompt" },
    cands: "#pubCands", clear: "#pubClear", genTitles: "#pubGenTitles", genDesc: "#pubGenDesc",
  },
  yt: {
    fields: { title_zh: "#ytTitleZh", title_en: "#ytTitleEn", desc_zh: "#ytDescZh", desc_en: "#ytDescEn", tags: "#ytTags",
      title_prompt: "#ytTitlePrompt" },
    cands: "#ytCands", clear: "#ytClear", genTitles: "#ytGenTitles", genDesc: "#ytTranslate",   // the description: a translation
  },
  xhs: {
    fields: { title: "#xhsTitle", description: "#xhsDesc", tags: "#xhsTags", title_prompt: "#xhsTitlePrompt",
      desc_prompt: "#xhsDescPrompt" },
    cands: "#xhsCands", clear: "#xhsClear", genTitles: "#xhsGenTitles", genDesc: "#xhsGenDesc",
  },
};
const pubField = (p, k) => $(PB_UI[p].fields[k]);
/** Tags as typed ("a, b，c #d") -> a list; the backend cleans them the same way (publish.clean_tags) */
function pubTagList(s) {
  const out = [];
  for (const t of String(s || "").split(/[#＃,，、;；\n]+/)) {
    const x = t.replace(/\s+/g, " ").trim();
    if (x && !out.some((o) => o.toLowerCase() === x.toLowerCase())) out.push(x);
  }
  return out;
}
/** A box's value as saved (tags: a list) */
function pubGet(p, k) { const v = pubField(p, k).value; return k === "tags" ? pubTagList(v) : v; }
function pubPut(p, k, v) { pubField(p, k).value = k === "tags" ? (v || []).join(", ") : (v || ""); }
/** All platforms as shown (the boxes may hold text not saved yet), for undo (history.js) */
function pubState() {
  const d = {};
  for (const p of PB_PLATFORMS) {
    d[p] = { ...PB.data[p] };
    for (const k of Object.keys(PB_UI[p].fields)) d[p][k] = pubGet(p, k);
  }
  return JSON.stringify(d);
}
function pubRestore(str) {
  const d = JSON.parse(str);
  for (const p of PB_PLATFORMS) PB.data[p] = { ...PB.data[p], ...d[p] };
  pubFill();
  PB.dirty = true;
  pubFlush();
}
const pubName = (p) => (p === "bili" ? tr("pub.bili") : p === "xhs" ? tr("pub.xhs") : "YouTube");
function pubSnap(p, label, opts = {}) { histPush("publish", label, { ...opts, args: { p: pubName(p) } }); }
/** A YouTube title with both languages, as copied and counted */
function ytJoin(zh, en) { return [en.trim(), zh.trim()].filter(Boolean).join(" | "); }
function ytJoinDesc(zh, en) { return [en.trim(), zh.trim()].filter(Boolean).join("\n\n"); }
/** A candidate's key: the title (Bilibili) or both lines (YouTube) */
function pubKey(c) { return typeof c === "string" ? c : `${c.zh}\n${c.en}`; }
function pubOn() { return !$('.panel[data-panel="publish"]').classList.contains("hidden"); }

/** The tab was opened: load the project's titles and descriptions the first time; later, only estimate again (the
 *  subtitles or the cut may have changed), leaving the form as it is */
async function pubShow() {
  const first = !state.project || PB.pid !== state.project.id;
  try { await pubLoad(); } catch (e) { toast(e.message, true); return; }
  if (first) pubFill();
  else pubEstimate();
  apShow();
}
/** Another project was opened */
function pubReset() {
  pubFlush();
  Object.assign(PB, { pid: null, data: null, est: null, note: null, fresh: { bili: new Set(), yt: new Set(), xhs: new Set() } });
  if (pubOn()) pubShow();
}
function pubLoad() {
  if (!state.project || PB.pid === state.project.id) return Promise.resolve();
  const pid = state.project.id;
  if (PB.loading && PB.loading.pid === pid) return PB.loading;
  const job = (async () => {
    const d = await api(`/api/projects/${pid}/publish`);
    if (!state.project || state.project.id !== pid) return;
    Object.assign(PB, { pid, data: d.publish, est: d.estimate, note: d.note });
  })().finally(() => { if (PB.loading === job) PB.loading = null; });
  job.pid = pid;
  PB.loading = job;
  return job;
}
async function pubEstimate() {
  const pid = PB.pid;
  if (!pid) return;
  try {
    const d = await api(`/api/projects/${pid}/publish`);
    if (PB.pid === pid) Object.assign(PB, { est: d.estimate, note: d.note });
  } catch { /* keep the last estimate */ }
  pubInfo();
}

// ---------------------------------------------------------------------------
// Form
// ---------------------------------------------------------------------------
function pubFill() {
  if (!PB.data) return;
  for (const p of PB_PLATFORMS) {
    for (const k of Object.keys(PB_UI[p].fields)) pubPut(p, k, PB.data[p][k]);
    pubCands(p);
  }
  pubCounts();
  pubPlatform();
}
/** Show the chosen platform's form */
function pubPlatform() {
  $$("#pubPlatform button").forEach((b) => b.classList.toggle("on", b.dataset.p === PB.platform));
  $("#pubBili").classList.toggle("hidden", PB.platform !== "bili");
  $("#pubYt").classList.toggle("hidden", PB.platform !== "yt");
  $("#pubXhs").classList.toggle("hidden", PB.platform !== "xhs");
  pubInfo();
  if (typeof apPlatform === "function") apPlatform();   // the publishing part below (autopub.js)
}
$$("#pubPlatform button").forEach((b) => (b.onclick = () => {
  PB.platform = b.dataset.p;
  localStorage.setItem("pubPlatform", PB.platform);
  $("#pubStatus").textContent = "";
  pubPlatform();
}));

/** Title candidates, newest first; the one in use is marked */
function pubCands(p) {
  const list = PB.data[p].titles || [], ui = PB_UI[p];
  $(ui.cands).innerHTML = list.map((c, i) => {
    const text = p !== "yt" ? esc(c) : `${esc(c.zh)}<small>${esc(c.en)}</small>`;
    const len = p !== "yt" ? [...c].length : [...ytJoin(c.zh, c.en)].length;
    return `<div class="pub-cand" data-i="${i}" title="${esc(tr("pub.pick"))}"><span class="pub-cand-t">${text}</span>` +
      `${PB.fresh[p].has(pubKey(c)) ? `<i class="pub-new">${esc(tr("pub.new"))}</i>` : ""}<i>${len}</i></div>`;
  }).join("");
  $(ui.clear).classList.toggle("hidden", !list.length);
  $(ui.genTitles).textContent = tr(list.length ? (p !== "yt" ? "pub.moreTitles" : "pub.moreTitlesYt") : (p !== "yt" ? "pub.genTitles" : "pub.genTitlesYt"));
  pubMarkOn(p);
}
function pubMarkOn(p) {
  const list = PB.data[p].titles || [];
  const cur = p !== "yt" ? pubField(p, "title").value.trim()
    : `${pubField(p, "title_zh").value.trim()}\n${pubField(p, "title_en").value.trim()}`;
  $$(PB_UI[p].cands + " .pub-cand").forEach((row) => row.classList.toggle("on", pubKey(list[+row.dataset.i]) === cur));
}
function pubCounts() {
  const set = (sel, text, over) => { $(sel).textContent = text; $(sel).classList.toggle("warn", over); };
  for (const [p, k, sel] of [["bili", "title", "#pubTitleCount"], ["bili", "description", "#pubDescCount"],
    ["xhs", "title", "#xhsTitleCount"], ["xhs", "description", "#xhsDescCount"]]) {
    const n = [...pubField(p, k).value].length, max = PB_LIMIT[p][k];
    set(sel, tr(p === "bili" ? "pub.count" : "pub.countXhs", { n, max }), n > max);
  }
  for (const p of PB_PLATFORMS) {
    const tags = pubGet(p, "tags"), max = PB_LIMIT[p].tags, sel = { bili: "#pubTagsCount", yt: "#ytTagsCount", xhs: "#xhsTagsCount" }[p];
    if (p === "yt") {
      const c = ytTagChars(tags);
      set(sel, tr("pub.tagsCountYt", { n: tags.length, c, max }), c > max);
    } else {
      const long = p === "bili" && tags.some((t) => [...t].length > 20);
      set(sel, tr(p === "bili" ? "pub.tagsCount" : "pub.topicsCount", { n: tags.length, max }), tags.length > max || long);
    }
  }
  for (const [kind, a, b, join, sel] of [["title", "title_zh", "title_en", ytJoin, "#ytTitleCount"],
    ["description", "desc_zh", "desc_en", ytJoinDesc, "#ytDescCount"]]) {
    const zh = pubField("yt", a).value, en = pubField("yt", b).value, n = [...join(zh, en)].length, max = PB_LIMIT.yt[kind];
    set(sel, tr("pub.countYt", { zh: [...zh.trim()].length, en: [...en.trim()].length, n, max }), n > max);
  }
}
/** What one ask costs on the shown platform, or why it can't be asked */
function pubInfo() {
  const e = PB.est, p = PB.platform;
  for (const q of PB_PLATFORMS) {
    $(PB_UI[q].genTitles).disabled = !e || !!PB.busy[q + "titles"];
    $(PB_UI[q].genDesc).disabled = (!e && q !== "yt") || !!PB.busy[q + "description"];   // a translation needs no subtitles
  }
  if (!e) { $("#pubEst").textContent = PB.note || ""; return; }
  const cost = (x) => (x.cost != null ? tr("ai.estCost", { cost: x.cost.toFixed(3) }) : "");
  $("#pubEst").textContent = tr(p === "yt" ? "pub.estYt" : "pub.est", {
    model: e.model, chars: e.chars.toLocaleString(), t: e[p].titles.tokens.toLocaleString(), tc: cost(e[p].titles),
    d: e[p].description.tokens.toLocaleString(), dc: cost(e[p].description),
  }) + (e[p].titles.cost == null ? " " + tr("ai.estNoPrice") : "") + (e.part ? " " + tr("pub.part") : "");
}
/** How YouTube counts its 500-character limit on tags: commas between them, quotes around tags with spaces */
function ytTagChars(tags) { return tags.reduce((n, t) => n + [...t].length + (t.includes(" ") ? 2 : 0), 0) + Math.max(0, tags.length - 1); }

function pubSave() {
  PB.dirty = true;
  clearTimeout(PB.saveTimer);
  PB.saveTimer = setTimeout(pubFlush, 600);
}
function pubFlush(keepalive = false) {
  clearTimeout(PB.saveTimer);
  if (!PB.dirty || !PB.pid || !PB.data) return;
  PB.dirty = false;
  const body = {};
  for (const p of PB_PLATFORMS) {
    body[p] = Object.fromEntries(Object.keys(PB_UI[p].fields).map((k) => [k, pubGet(p, k)]));
    Object.assign(PB.data[p], body[p]);
    body[p].titles = PB.data[p].titles;   // undo can bring candidates back
  }
  return fetch(`/api/projects/${PB.pid}/publish`, {
    method: "PUT", body: JSON.stringify(body), keepalive, headers: { "Content-Type": "application/json", "X-Lang": LANG },
  }).catch(() => { PB.dirty = true; });
}
window.addEventListener("pagehide", () => pubFlush(true));

let pubTyping = null;   // what the boxes held when one got focus: typing in it until it loses focus is one undo step
for (const p of PB_PLATFORMS) {
  for (const sel of Object.values(PB_UI[p].fields)) {
    $(sel).addEventListener("focus", () => { if (PB.data) pubTyping = { before: pubState(), key: "pub:" + sel + ":" + Date.now() }; });
    $(sel).addEventListener("blur", () => { pubTyping = null; });
    $(sel).addEventListener("input", () => {
      if (!PB.data) return;
      if (pubTyping) pubSnap(p, "hist.pubType", { key: pubTyping.key, hold: true, before: pubTyping.before });
      pubSave();
      pubCounts();
      pubMarkOn(p);
    });
  }
  $(PB_UI[p].cands).addEventListener("click", (e) => {
    const row = e.target.closest(".pub-cand");
    if (!row) return;
    const c = PB.data[p].titles[+row.dataset.i];
    pubSnap(p, "hist.pubPick");
    if (p !== "yt") pubField(p, "title").value = c;
    else { pubField(p, "title_zh").value = c.zh; pubField(p, "title_en").value = c.en; }
    pubMarkOn(p);
    pubCounts();
    pubSave();
  });
  $(PB_UI[p].genTitles).onclick = () => pubAsk(p, "titles");
  $(PB_UI[p].genDesc).onclick = () => pubAsk(p, "description");
  $(PB_UI[p].clear).onclick = async () => {
    if (!confirm(tr("pub.clearConfirm"))) return;
    const before = pubState();
    try {
      const r = await api(`/api/projects/${PB.pid}/publish`, { method: "PUT", json: { [p]: { titles: [] } } });
      histPush("publish", "hist.pubClear", { before, args: { p: pubName(p) } });
      PB.data[p].titles = r.publish[p].titles;
      PB.fresh[p].clear();
      pubCands(p);
    } catch (err) { toast(err.message, true); }
  };
}

// ---------------------------------------------------------------------------
// Asking the model
// ---------------------------------------------------------------------------
async function pubAsk(p, kind) {
  if (!PB.pid || PB.busy[p + kind]) return;
  const pid = PB.pid, ui = PB_UI[p], v = (k) => pubField(p, k).value;
  if (kind === "description") {
    if (p === "yt" && !v("desc_zh").trim()) return toast(tr("pub.noZhDesc"), true);
    const has = p !== "yt" ? v("description").trim() : v("desc_en").trim();
    if (has && !confirm(tr(p !== "yt" ? "pub.replaceDesc" : "pub.replaceEn"))) return;
  }
  await pubFlush();
  PB.busy[p + kind] = true;
  pubInfo();
  const btn = $(kind === "titles" ? ui.genTitles : ui.genDesc), label = btn.textContent;
  btn.textContent = tr("pub.writing");
  $("#pubStatus").textContent = "";
  try {
    const r = kind === "titles"
      ? await api(`/api/projects/${pid}/publish/titles`, { json: { platform: p, prompt: v("title_prompt"), more: PB.data[p].titles.length > 0 } })
      : p === "yt" ? await api(`/api/projects/${pid}/publish/translate`, { json: { zh: v("desc_zh"), tags: pubGet("yt", "tags") } })
      : await api(`/api/projects/${pid}/publish/description`, {
        json: { platform: p, prompt: v("desc_prompt"), title: p !== "yt" ? v("title") : ytJoin(v("title_zh"), v("title_en")) },
      });
    if (PB.pid !== pid) return;
    pubSnap(p, kind === "titles" ? "hist.pubTitles" : "hist.pubDesc");   // undo gives the earlier ones back
    PB.data[p] = r.publish[p];   // this platform only; boxes typed into while waiting keep their text (and save it)
    if (kind === "titles") PB.fresh[p] = new Set(r.new.map(pubKey));
    else if (p !== "yt") pubField(p, "description").value = r.publish[p].description;
    else { pubField(p, "desc_zh").value = r.publish.yt.desc_zh; pubField(p, "desc_en").value = r.publish.yt.desc_en; }
    if (kind === "description") pubPut(p, "tags", r.publish[p].tags);
    pubCounts();
    const u = r.usage;
    const key = kind === "titles" ? (p === "yt" ? "pub.doneTitlesYt" : "pub.doneTitles")
      : ({ bili: "pub.doneDesc", yt: "pub.doneTranslate", xhs: "pub.doneDescXhs" })[p];
    $("#pubStatus").textContent = tr(key, {
      n: (r.new || []).length, model: r.model, tokens: (u.prompt + u.completion).toLocaleString(),
      cost: u.cost != null ? tr("ai.costPart", { cost: u.cost.toFixed(3) }) : "",
    });
  } catch (e) {
    toast(e.message, true);
  } finally {
    PB.busy[p + kind] = false;
    btn.textContent = label;
    if (kind === "titles" && PB.data) pubCands(p);
    pubInfo();
  }
}

// ---------------------------------------------------------------------------
// Copy
// ---------------------------------------------------------------------------
async function pubCopy(text) {
  text = text.trim();
  if (!text) return toast(tr("pub.nothingToCopy"));
  try { await navigator.clipboard.writeText(text); toast(tr("pub.copied")); } catch { toast(tr("pub.copyFailed"), true); }
}
$$("[data-copy]").forEach((b) => (b.onclick = () => pubCopy($(b.dataset.copy).value)));
$("#ytCopyTitleBoth").onclick = () => pubCopy(ytJoin(pubField("yt", "title_zh").value, pubField("yt", "title_en").value));
$("#ytCopyDescBoth").onclick = () => pubCopy(ytJoinDesc(pubField("yt", "desc_zh").value, pubField("yt", "desc_en").value));
/** YouTube's Chinese description and tags from the Bilibili version (then translated with the button under it) */
$("#ytFromBili").onclick = () => {
  if (!PB.data) return;
  const desc = pubField("bili", "description").value.trim(), tags = pubGet("bili", "tags");
  if (!desc && !tags.length) return toast(tr("pub.noBiliDesc"), true);
  if ((pubField("yt", "desc_zh").value.trim() || pubGet("yt", "tags").length) && !confirm(tr("pub.replaceZh"))) return;
  pubSnap("yt", "hist.pubFromBili");
  pubField("yt", "desc_zh").value = desc;
  pubPut("yt", "tags", tags);
  pubCounts();
  pubSave();
};
$("#xhsCopyTopics").onclick = () => pubCopy(pubGet("xhs", "tags").map((t) => "#" + t).join(" "));
