/* AI proofreading and English subtitles on the subtitle tab (studio/proofread.py).
 * Proofreading: the model lists wrong words line by line. Each suggestion finds its line again by time and by
 * its exact text, so it shows as pending (the line still has the wrong text), done, or out of date (the line was
 * edited since). Accepting one is an ordinary text edit (Ctrl+Z works); ignored ones go into state.edit.ignored
 * (ids start with "f").
 * Translation: the server writes it into the lines (en, en_from = the Chinese it was made from); the page merges
 * it in when the job ends. Which language shows is the style's "lang" (style tab).
 * Loaded after app.js and uses its state and helpers. */
"use strict";

const pf = { jobFor: null };   // project id whose proofread / translate job this page is following

// ---------------------------------------------------------------------------
// State of one proofreading suggestion
// ---------------------------------------------------------------------------
function fixItems() { return (state.fixes && state.fixes.items) || []; }
function fixCue(f) {
  const mid = (f.a + f.b) / 2;
  return state.cues.find((c) => mid >= c.start && mid < c.end) || null;
}
function fixText(c, f) { return f.lang === "en" ? (c.en || "") : c.text; }
/** "open" (the line still has the wrong text), "done" (it has the fix instead) or "stale" (edited since) */
function fixState(f) {
  const c = fixCue(f);
  if (!c) return "stale";
  const t = fixText(c, f);
  if (t.includes(f.wrong)) return "open";
  return t.includes(f.right) ? "done" : "stale";
}
function fixIgnored(f) { return (state.edit.ignored || []).includes(f.id); }
function fixOpen(f) { return !fixIgnored(f) && fixState(f) === "open"; }

/** cue index -> tooltip, for lines with a pending suggestion (marked in the subtitle list) */
function fixMarks() {
  const m = new Map();
  if (!state.edit) return m;
  for (const f of fixItems().filter(fixOpen)) {
    const i = state.cues.indexOf(fixCue(f));
    const why = `${f.wrong} → ${f.right}` + (f.reason ? ` · ${f.reason}` : "");
    if (i >= 0) m.set(i, m.has(i) ? m.get(i) + "\n" + why : why);
  }
  return m;
}

function hasEnglish() { return state.cues.some((c) => (c.en || "").trim()); }

// ---------------------------------------------------------------------------
// Accept / undo / ignore
// ---------------------------------------------------------------------------
function applyFixes(list) {
  list = list.filter((f) => fixState(f) === "open");
  if (!list.length) return;
  snapshot("hist.fixApply", { n: list.length }, "subs");
  for (const f of list) {
    const c = fixCue(f);
    // A fix to the Chinese leaves en_from alone: the line is then marked "Chinese changed since the translation"
    if (f.lang === "en") c.en = c.en.replace(f.wrong, f.right);
    else c.text = c.text.replace(f.wrong, f.right);
  }
  renderCues();
  scheduleSave();
}

function undoFix(f) {
  const c = fixCue(f);
  if (!c || fixState(f) !== "done") return;
  snapshot("hist.fixUndo", { s: histShort(c.text) }, "subs");
  if (f.lang === "en") c.en = c.en.replace(f.right, f.wrong);
  else c.text = c.text.replace(f.right, f.wrong);
  renderCues();
  scheduleSave();
}

function ignoreFixes(list, on) {
  const ids = new Set(state.edit.ignored || []);
  list.forEach((f) => (on ? ids.add(f.id) : ids.delete(f.id)));
  state.edit.ignored = [...ids];
  scheduleSave();
  renderCues();
}

function showFix(f) {
  const i = state.cues.indexOf(fixCue(f));
  if (i < 0) return;
  video.currentTime = state.cues[i].start + 0.01;
  const el = $(`.cue[data-idx="${i}"]`);
  if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------
/** "…context【wrong→right】context…" built from the line as it was checked */
function fixDiff(el, f) {
  const at = f.line.indexOf(f.wrong);
  const sep = f.lang === "en" ? " " : "";
  let before = at >= 0 ? f.line.slice(0, at) : "", after = at >= 0 ? f.line.slice(at + f.wrong.length) : "";
  const room = f.lang === "en" ? 28 : 12;
  if (before.length > room) before = "…" + before.slice(-room);
  if (after.length > room) after = after.slice(0, room) + "…";
  el.append(before, Object.assign(document.createElement("del"), { textContent: f.wrong }), sep,
            Object.assign(document.createElement("ins"), { textContent: f.right }), after);
}

function renderFixes() {
  if (!state.project || !state.edit) return;
  const busy = pf.jobFor === state.project.id, en = hasEnglish();
  $("#btnFix").disabled = !state.cues.length || busy;
  $("#btnTranslate").disabled = !state.cues.length || busy;
  $("#btnTranslate").textContent = tr(en ? "trans.runMore" : "trans.run");
  $("#fixLang").classList.toggle("hidden", !en);
  renderLangNote();

  const F = state.fixes, items = fixItems();
  $("#fixBox").classList.toggle("hidden", !F);
  if (!F) return;
  const st = items.map(fixState);
  const open = items.filter(fixOpen), done = st.filter((s) => s === "done").length;
  const ign = items.filter((f, k) => fixIgnored(f) && st[k] === "open").length;
  const parts = [tr("fix.sum", { n: items.length, open: open.length, done, ign })];
  if (F.model) parts.push(F.model);
  if (F.usage && F.usage.cost != null) parts.push(tr("ai.cost", { cost: F.usage.cost.toFixed(3) }));
  $("#fixSum").textContent = items.length ? parts.join(" · ") : tr("fix.none") + (F.model ? " · " + F.model : "");
  $("#btnFixAll").disabled = !open.length;
  $("#btnFixIgnoreAll").disabled = !open.length;

  const list = $("#fixList");
  list.innerHTML = "";
  items.forEach((f, k) => {
    const s = st[k], ignored = fixIgnored(f) && s === "open";
    const el = document.createElement("div");
    el.className = "ai-item fix" + (s === "done" ? " done" : "") + (s === "stale" ? " stale" : "") + (ignored ? " ignored" : "");
    el.innerHTML = `<span class="tag k-${f.lang}"></span><div class="ai-txt"><span class="ai-text"></span>
      <div class="ai-why"></div></div><div class="ai-acts"></div>`;
    $(".tag", el).textContent = tr(f.lang === "en" ? "fix.tagEn" : "fix.tagZh");
    fixDiff($(".ai-text", el), f);
    const i = state.cues.indexOf(fixCue(f));
    $(".ai-why", el).textContent = [i >= 0 ? tr("fix.line", { n: i + 1 }) : "", f.reason,
                                    s === "stale" ? tr("fix.stale") : ""].filter(Boolean).join(" · ");
    $(".ai-txt", el).onclick = () => showFix(f);
    $(".ai-txt", el).title = tr("fix.jump");
    const acts = $(".ai-acts", el);
    const btn = (key, fn, cls = "ghost") => {
      const b = document.createElement("button");
      b.className = `btn small ${cls}`;
      b.textContent = tr(key);
      b.onclick = fn;
      acts.appendChild(b);
    };
    if (s === "done") btn("fix.undo", () => undoFix(f));
    else if (s === "open" && ignored) btn("ai.unignore", () => ignoreFixes([f], false));
    else if (s === "open") {
      btn("fix.apply", () => applyFixes([f]), "");
      btn("ai.ignore", () => ignoreFixes([f], true));
    }
    list.appendChild(el);
  });
}

/** Export tab: which language the video and SRT get, and lines still without English */
function renderLangNote() {
  const lang = state.style.lang || "zh", note = $("#expLangNote");
  const missing = lang === "zh" ? 0 : state.cues.filter((c) => c.text.trim() && !(c.en || "").trim() && !isCueCut(c)).length;
  note.classList.toggle("hidden", lang === "zh" && !hasEnglish());
  note.textContent = tr("export.lang", { lang: tr("style.lang." + lang) }) + (missing ? tr("export.langMissing", { n: missing }) : "");
}

/** A project was opened: follow a running proofread / translate job */
async function proofreadOpened(p) {
  pf.jobFor = null;
  $("#subAiJob").classList.add("hidden");
  $("#fixLang").value = "both";
  renderFixes();
  try {
    const r = await api(`/api/projects/${p.id}/fixes`);
    if (r.job && state.project && state.project.id === p.id) followSubAi(p.id, r.job.id, r.job.kind);
  } catch { /* the library packages may be missing; the buttons say so when clicked */ }
}

function estText(est) {
  return { model: est.model, n: est.lines, tokens: (est.prompt + est.completion).toLocaleString(),
           cost: est.cost != null ? tr("ai.estCost", { cost: est.cost.toFixed(3) }) : tr("ai.estNoPrice") };
}

async function runFix() {
  const pid = state.project.id, lang = hasEnglish() ? $("#fixLang").value : "zh";
  try {
    await saveNow();   // the model reads the saved subtitles
    const est = await api(`/api/projects/${pid}/fixes/estimate`, { json: { lang } });
    if (fixItems().some((f) => fixState(f) === "open" && !fixIgnored(f)) && !confirm(tr("fix.replaceConfirm"))) return;
    const skip = est.skipped ? tr("fix.skipCut", { n: est.skipped }) : "";   // cut lines are not sent
    if (!confirm(tr("fix.confirm" + (lang === "zh" ? "" : lang === "en" ? "En" : "Both"), estText(est)) + skip)) return;
    const job = await api(`/api/projects/${pid}/fixes`, { json: { lang } });
    await followSubAi(pid, job.id, "fix");
  } catch (e) {
    toast(e.message, true);
  }
}

async function runTranslate() {
  const pid = state.project.id;
  // Same rule as the server: lines left in the cut, without English or whose Chinese changed since
  const todo = state.cues.filter((c) => c.text.trim() && !isCueCut(c) && (!(c.en || "").trim() || c.en_from !== c.text));
  let mode = "missing";
  if (!todo.length) {
    if (!confirm(tr("trans.allConfirm"))) return;
    mode = "all";
  }
  try {
    await saveNow();
    const est = await api(`/api/projects/${pid}/translate/estimate`, { json: { mode } });
    if (!confirm(tr("trans.confirm", estText(est)))) return;
    const job = await api(`/api/projects/${pid}/translate`, { json: { mode } });
    await followSubAi(pid, job.id, "translate");
  } catch (e) {
    toast(e.message, true);
  }
}

/** Bring in what a finished translation wrote into the saved lines (same start time and same Chinese text) */
function mergeTranslations(saved) {
  let n = 0;
  for (const s of saved) {
    if (!s.en) continue;
    const c = state.cues.find((x) => Math.abs(x.start - s.start) < 0.002 && x.text === s.text);
    if (c && (c.en !== s.en || c.en_from !== s.en_from)) {
      c.en = s.en;
      c.en_from = s.en_from;
      n++;
    }
  }
  return n;
}

async function followSubAi(pid, jid, kind) {
  const here = () => state.project && state.project.id === pid;
  pf.jobFor = pid;
  renderFixes();
  try {
    const done = await watchJob(jid, $("#subAiJob"));
    if (!here()) return;
    if (kind === "fix") {
      const r = await api(`/api/projects/${pid}/fixes`);
      state.fixes = r.fixes;
      // New suggestions: forget which of the old ones were ignored
      state.edit.ignored = (state.edit.ignored || []).filter((id) => !id.startsWith("f"));
      scheduleSave();
    } else {
      const p = await api(`/api/projects/${pid}`);
      if (!here()) return;
      snapshot("hist.translate", null, "subs");   // app.js: the English can be taken back
      mergeTranslations(p.cues || []);
      if ((state.style.lang || "zh") === "zh") {
        styleSnap("", "hist.styleLang");
        state.style.lang = "both";   // translated to show it: switch to bilingual (style tab can change it back)
        fillStyleForm();
        toast(tr("trans.shown"));
      }
      scheduleSave();
    }
    toast(done.note ? done.message + "\n" + done.note : done.message, !!done.note);
    $("#subAiJob").classList.add("hidden");
  } catch (e) {
    if (here()) toast(e.message, true);
  } finally {
    if (pf.jobFor === pid) pf.jobFor = null;
    if (here()) renderCues();
  }
}

$("#btnFix").onclick = runFix;
$("#btnTranslate").onclick = runTranslate;
$("#btnFixAll").onclick = () => applyFixes(fixItems().filter(fixOpen));
$("#btnFixIgnoreAll").onclick = () => ignoreFixes(fixItems().filter(fixOpen), true);
$("#btnFixClear").onclick = async () => {
  if (!confirm(tr("fix.clearConfirm"))) return;
  const pid = state.project.id;
  try {
    await api(`/api/projects/${pid}/fixes`, { method: "DELETE" });
    state.fixes = null;
    state.edit.ignored = (state.edit.ignored || []).filter((id) => !id.startsWith("f"));
    scheduleSave();
    renderCues();
  } catch (e) {
    toast(e.message, true);
  }
};
