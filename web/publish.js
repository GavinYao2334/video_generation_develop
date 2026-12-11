// ---------------------------------------------------------------------------
// Titles and descriptions (the 标题 / Title tab): the text model reads the subtitles left in the cut and writes title
// candidates (pick one, or edit it) and a description of the main content. Two versions, switched at the top:
// Bilibili (Chinese) and YouTube (Chinese and English; the English is written for viewers who don't read Chinese,
// and both can be copied together: "中文 | English"). Each ask can take a request to steer it; left empty, the
// defaults in studio/publish.py apply. Asking again for titles adds new ones on top, different from the earlier ones.
// Everything is kept in the project (publish.json) for publishing later; hand edits save as you type.
// ---------------------------------------------------------------------------
const PB = {
  pid: null, data: null, est: null, note: null, loading: null, dirty: false, saveTimer: 0,
  platform: localStorage.getItem("pubPlatform") === "yt" ? "yt" : "bili",
  busy: {}, fresh: { bili: new Set(), yt: new Set() },   // fresh: candidates from the last ask, marked "new"
};
const PB_LIMIT = { bili: { title: 80, description: 2000 }, yt: { title: 100, description: 5000 } };
// Per platform: which box holds which saved field, and its buttons
const PB_UI = {
  bili: {
    fields: { title: "#pubTitle", description: "#pubDesc", title_prompt: "#pubTitlePrompt", desc_prompt: "#pubDescPrompt" },
    cands: "#pubCands", clear: "#pubClear", genTitles: "#pubGenTitles", genDesc: "#pubGenDesc",
  },
  yt: {
    fields: { title_zh: "#ytTitleZh", title_en: "#ytTitleEn", desc_zh: "#ytDescZh", desc_en: "#ytDescEn",
      title_prompt: "#ytTitlePrompt", desc_prompt: "#ytDescPrompt" },
    cands: "#ytCands", clear: "#ytClear", genTitles: "#ytGenTitles", genDesc: "#ytGenDesc",
  },
};
const pubField = (p, k) => $(PB_UI[p].fields[k]);
/** A YouTube title with both languages, as copied and counted */
function ytJoin(zh, en) { return [zh.trim(), en.trim()].filter(Boolean).join(" | "); }
function ytJoinDesc(zh, en) { return [zh.trim(), en.trim()].filter(Boolean).join("\n\n"); }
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
}
/** Another project was opened */
function pubReset() {
  pubFlush();
  Object.assign(PB, { pid: null, data: null, est: null, note: null, fresh: { bili: new Set(), yt: new Set() } });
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
  for (const p of ["bili", "yt"]) {
    for (const [k, sel] of Object.entries(PB_UI[p].fields)) $(sel).value = PB.data[p][k] || "";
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
  pubInfo();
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
    const text = p === "bili" ? esc(c) : `${esc(c.zh)}<small>${esc(c.en)}</small>`;
    const len = p === "bili" ? [...c].length : [...ytJoin(c.zh, c.en)].length;
    return `<div class="pub-cand" data-i="${i}" title="${esc(tr("pub.pick"))}"><span class="pub-cand-t">${text}</span>` +
      `${PB.fresh[p].has(pubKey(c)) ? `<i class="pub-new">${esc(tr("pub.new"))}</i>` : ""}<i>${len}</i></div>`;
  }).join("");
  $(ui.clear).classList.toggle("hidden", !list.length);
  $(ui.genTitles).textContent = tr(list.length ? (p === "bili" ? "pub.moreTitles" : "pub.moreTitlesYt") : (p === "bili" ? "pub.genTitles" : "pub.genTitlesYt"));
  pubMarkOn(p);
}
function pubMarkOn(p) {
  const list = PB.data[p].titles || [];
  const cur = p === "bili" ? pubField(p, "title").value.trim()
    : `${pubField(p, "title_zh").value.trim()}\n${pubField(p, "title_en").value.trim()}`;
  $$(PB_UI[p].cands + " .pub-cand").forEach((row) => row.classList.toggle("on", pubKey(list[+row.dataset.i]) === cur));
}
function pubCounts() {
  const set = (sel, text, over) => { $(sel).textContent = text; $(sel).classList.toggle("warn", over); };
  for (const [k, sel] of [["title", "#pubTitleCount"], ["description", "#pubDescCount"]]) {
    const n = [...pubField("bili", k).value].length, max = PB_LIMIT.bili[k];
    set(sel, tr("pub.count", { n, max }), n > max);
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
  for (const q of ["bili", "yt"]) {
    $(PB_UI[q].genTitles).disabled = !e || !!PB.busy[q + "titles"];
    $(PB_UI[q].genDesc).disabled = !e || !!PB.busy[q + "description"];
  }
  if (!e) { $("#pubEst").textContent = PB.note || ""; return; }
  const cost = (x) => (x.cost != null ? tr("ai.estCost", { cost: x.cost.toFixed(3) }) : "");
  $("#pubEst").textContent = tr("pub.est", {
    model: e.model, chars: e.chars.toLocaleString(), t: e[p].titles.tokens.toLocaleString(), tc: cost(e[p].titles),
    d: e[p].description.tokens.toLocaleString(), dc: cost(e[p].description),
  }) + (e[p].titles.cost == null ? " " + tr("ai.estNoPrice") : "") + (e.part ? " " + tr("pub.part") : "");
}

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
  for (const p of ["bili", "yt"]) {
    body[p] = Object.fromEntries(Object.entries(PB_UI[p].fields).map(([k, sel]) => [k, $(sel).value]));
    Object.assign(PB.data[p], body[p]);
  }
  return fetch(`/api/projects/${PB.pid}/publish`, {
    method: "PUT", body: JSON.stringify(body), keepalive, headers: { "Content-Type": "application/json", "X-Lang": LANG },
  }).catch(() => { PB.dirty = true; });
}
window.addEventListener("pagehide", () => pubFlush(true));

for (const p of ["bili", "yt"]) {
  for (const sel of Object.values(PB_UI[p].fields)) {
    $(sel).addEventListener("input", () => {
      if (!PB.data) return;
      pubSave();
      pubCounts();
      pubMarkOn(p);
    });
  }
  $(PB_UI[p].cands).addEventListener("click", (e) => {
    const row = e.target.closest(".pub-cand");
    if (!row) return;
    const c = PB.data[p].titles[+row.dataset.i];
    if (p === "bili") pubField(p, "title").value = c;
    else { pubField(p, "title_zh").value = c.zh; pubField(p, "title_en").value = c.en; }
    pubMarkOn(p);
    pubCounts();
    pubSave();
  });
  $(PB_UI[p].genTitles).onclick = () => pubAsk(p, "titles");
  $(PB_UI[p].genDesc).onclick = () => pubAsk(p, "description");
  $(PB_UI[p].clear).onclick = async () => {
    if (!confirm(tr("pub.clearConfirm"))) return;
    try {
      const r = await api(`/api/projects/${PB.pid}/publish`, { method: "PUT", json: { [p]: { titles: [] } } });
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
    const has = p === "bili" ? v("description").trim() : (v("desc_zh").trim() || v("desc_en").trim());
    if (has && !confirm(tr("pub.replaceDesc"))) return;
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
      : await api(`/api/projects/${pid}/publish/description`, {
        json: { platform: p, prompt: v("desc_prompt"), title: p === "bili" ? v("title") : ytJoin(v("title_zh"), v("title_en")) },
      });
    if (PB.pid !== pid) return;
    PB.data[p] = r.publish[p];   // this platform only; boxes typed into while waiting keep their text (and save it)
    if (kind === "titles") PB.fresh[p] = new Set(r.new.map(pubKey));
    else if (p === "bili") pubField(p, "description").value = r.publish.bili.description;
    else { pubField(p, "desc_zh").value = r.publish.yt.desc_zh; pubField(p, "desc_en").value = r.publish.yt.desc_en; }
    pubCounts();
    const u = r.usage;
    const key = kind === "titles" ? (p === "yt" ? "pub.doneTitlesYt" : "pub.doneTitles")
      : (p === "yt" ? "pub.doneDescYt" : "pub.doneDesc");
    $("#pubStatus").textContent = tr(key, {
      n: (r.new || []).length, model: r.model, tokens: (u.prompt + u.completion).toLocaleString(),
      cost: u.cost != null ? tr("ai.cost", { cost: u.cost.toFixed(3) }) : "",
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
