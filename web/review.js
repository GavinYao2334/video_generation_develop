/* Edit suggestions on the cut tab: fillers and stutters found by local rules (free), retakes / half sentences /
 * off-topic lines (or the best few runs) found by the text model (paid, estimated first).
 * A suggestion is stored by time ({a, b}), so it still fits after lines are re-broken. Accepting one is an
 * ordinary text cut (undo, seams, export all work as before); whether it is cut is read from the cut ranges,
 * and only the ignored ones are remembered (state.edit.ignored).
 * Follow-up requests ("再提要求") give two more kinds: "request" (cut these lines) and "keep" (restore these cut
 * lines); a keep suggestion is done when its lines are no longer cut.
 * Loaded after app.js and uses its state and helpers. */
"use strict";

const rv = { jobFor: null };   // project id whose model job this page is following

const KIND_KEY = { filler: "ai.kind.filler", stutter: "ai.kind.stutter", retake: "ai.kind.retake",
                   incomplete: "ai.kind.incomplete", offtopic: "ai.kind.offtopic", notbest: "ai.kind.notbest",
                   request: "ai.kind.request", keep: "ai.kind.keep" };
// Id prefixes of edit.ignored entries: r = local rule, a = model check, q / k = follow-up request (cut / keep)

// ---------------------------------------------------------------------------
// State of one suggestion
// ---------------------------------------------------------------------------
function rvItems() { return (state.review && state.review.items) || []; }
function isIgnored(it) { return (state.edit.ignored || []).includes(it.id); }
function isItemCut(it) { return overlapLen(state.cutsMerged, it.a, it.b) >= (it.b - it.a) * 0.5; }
function isKeep(it) { return it.kind === "keep"; }
/** Done = the suggestion has been carried out: cut for most kinds, no longer cut for "keep" */
function isDone(it) { return isKeep(it) ? !isItemCut(it) : isItemCut(it); }
function isOpen(it) { return !isIgnored(it) && !isDone(it); }

/** Indices of the cues a line suggestion covers (their middle lies inside it), in runs of consecutive cues */
function itemRuns(it) {
  const idx = [];
  state.cues.forEach((c, i) => { const m = (c.start + c.end) / 2; if (m >= it.a - 0.01 && m <= it.b + 0.01) idx.push(i); });
  const runs = [];
  for (const i of idx) {
    const last = runs[runs.length - 1];
    if (last && last[1] === i - 1) last[1] = i; else runs.push([i, i]);
  }
  return runs;
}

/** cue index -> {why, keep}, for cues touched by a pending suggestion (underlined in the transcript) */
function reviewMarks() {
  const m = new Map();
  if (!state.review || !state.edit) return m;
  for (const it of rvItems().filter(isOpen)) {
    const mark = { why: tr(KIND_KEY[it.kind] || it.kind) + (it.reason ? " · " + it.reason : ""), keep: isKeep(it) };
    if (it.level === "line") itemRuns(it).forEach(([i, j]) => { for (let k = i; k <= j; k++) m.set(k, mark); });
    else {
      const mid = (it.a + it.b) / 2;
      const k = state.cues.findIndex((c) => mid >= c.start && mid < c.end);
      if (k >= 0) m.set(k, mark);
    }
  }
  return m;
}

// ---------------------------------------------------------------------------
// Accept / restore / ignore
// ---------------------------------------------------------------------------
/** Carry out these suggestions. Cut kinds: lines like "cut sentence" (gaps between sentences go too, already-cut
 *  neighbours are bridged), single words exactly; a stutter also drops the repeated copies from the subtitle
 *  text. "keep": restore the lines. */
function acceptItems(items) {
  if (!items.length) return;
  snapshot("hist.reviewAccept", { n: items.length });
  let cuts = state.edit.cuts, textChanged = false;
  for (const it of items.filter(isKeep)) cuts = uncutItem(cuts, it);
  state.cutsMerged = mergeRanges(cuts);
  for (const it of items.filter((x) => !isKeep(x))) {
    const runs = it.level === "line" ? itemRuns(it) : [];
    if (runs.length) {
      for (const [i, j] of runs) {
        const [a, b] = bridgeNeighbors(i, j, ...runRange(i, j));
        cuts = [...cuts, [a, b]];
        state.cutsMerged = mergeRanges(cuts);   // so the next suggestion bridges to this one
      }
    } else {
      cuts = [...cuts, [it.a, it.b]];
      state.cutsMerged = mergeRanges(cuts);
      const f = it.fix, mid = (it.a + it.b) / 2;
      const c = state.cues.find((x) => mid >= x.start && mid < x.end);
      if (f && c && f.from && c.text.includes(f.from)) {
        c.text = c.text.replace(f.from, f.to);
        textChanged = true;
      }
    }
  }
  state.edit.cuts = mergeRanges(cuts);
  if (textChanged) renderCues();
  afterEdit();
}

function uncutItem(cuts, it) {
  const runs = it.level === "line" ? itemRuns(it) : [];
  if (runs.length) for (const [i, j] of runs) cuts = subtractRange(cuts, ...runRange(i, j));
  else cuts = subtractRange(cuts, it.a, it.b);
  return cuts;
}

/** Undo a done suggestion: restore what a cut suggestion cut; cut again what a keep suggestion restored */
function undoItem(it) {
  if (isKeep(it)) return acceptItems([{ ...it, kind: "request" }]);
  snapshot("hist.reviewUndo");
  state.edit.cuts = mergeRanges(uncutItem(state.edit.cuts, it));
  afterEdit();
}

function setIgnored(items, on) {
  const ids = new Set(state.edit.ignored || []);
  items.forEach((it) => (on ? ids.add(it.id) : ids.delete(it.id)));
  state.edit.ignored = [...ids];
  scheduleSave();
  renderReview();
  if (clipVisible()) renderClip();
}

/** Jump to a suggestion: play from just before it and select its lines (Delete then works as usual) */
function showItem(it) {
  const runs = it.level === "line" ? itemRuns(it) : [];
  const mid = (it.a + it.b) / 2;
  const k = state.cues.findIndex((c) => mid >= c.start && mid < c.end);
  state.sel = new Set(runs.length ? runs.flatMap(([i, j]) => Array.from({ length: j - i + 1 }, (_, n) => i + n)) : k >= 0 ? [k] : []);
  state.selAnchor = state.sel.size ? Math.min(...state.sel) : -1;
  clearRange();
  updateSelClasses();
  video.currentTime = Math.max(0, it.a - 0.5);
  const el = $(`.tc[data-i="${[...state.sel][0]}"]`);
  if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------
function renderReview() {
  if (!state.project || !state.edit) return;
  const hasWords = state.words.length > 0;
  const busy = rv.jobFor === state.project.id;
  $("#btnAiLocal").disabled = !hasWords || busy;
  $("#btnAiRun").disabled = !state.cues.length || busy;
  $("#btnAiAsk").disabled = !state.cues.length || busy;
  renderAskLog();
  $("#aiInfo").textContent = hasWords ? "" : tr("clip.needSubs");
  $("#aiTarget").disabled = $('input[name="aiMode"]:checked').value !== "best";

  const R = state.review, items = rvItems();
  $("#aiBox").classList.toggle("hidden", !R || !items.length && !(R.highlights || []).length);
  if (!R) return;
  const open = items.filter(isOpen), done = items.filter(isDone), ign = items.filter((x) => isIgnored(x) && !isDone(x));
  const parts = [tr("ai.sum", { n: items.length, open: open.length, done: done.length, ign: ign.length })];
  if (R.mode) parts.push(tr(R.mode === "best" ? "ai.modeBest" : "ai.modeTrim") + (R.model ? ` · ${R.model}` : ""));
  if (R.usage && R.usage.cost != null) parts.push(tr("ai.cost", { cost: R.usage.cost.toFixed(3) }));
  $("#aiSum").textContent = parts.join(" · ");
  $("#btnAiAll").disabled = !open.length;
  $("#btnAiIgnoreAll").disabled = !open.length;

  // "Best" mode: what the model kept, and why
  const hl = $("#aiHl");
  hl.innerHTML = "";
  (R.highlights || []).forEach((h, k) => {
    const el = document.createElement("div");
    el.className = "ai-hl-row";
    el.innerHTML = '<b></b> <span class="ai-text"></span><div class="ai-why"></div>';
    $("b", el).textContent = tr("ai.highlight", { k: k + 1, t: `${fmtMin(h.a)}–${fmtMin(h.b)}` });
    $(".ai-text", el).textContent = h.text;
    $(".ai-why", el).textContent = h.reason || "";
    el.onclick = () => { video.currentTime = h.a; };
    hl.appendChild(el);
  });

  const list = $("#aiList");
  list.innerHTML = "";
  for (const it of items) {
    const done = isDone(it), ignored = isIgnored(it) && !done;
    const el = document.createElement("div");
    el.className = "ai-item" + (done ? (isKeep(it) ? " kept" : " cut") : "") + (ignored ? " ignored" : "");
    el.innerHTML = `<span class="tag k-${it.kind}"></span><div class="ai-txt"><span class="ai-text"></span>
      <div class="ai-why"></div></div><div class="ai-acts"></div>`;
    $(".tag", el).textContent = tr(KIND_KEY[it.kind] || it.kind);
    $(".ai-text", el).textContent = it.text;
    $(".ai-why", el).textContent = [fmtTime(it.a), it.reason].filter(Boolean).join(" · ");
    $(".ai-txt", el).onclick = () => showItem(it);
    $(".ai-txt", el).title = tr("ai.jump");
    const acts = $(".ai-acts", el);
    const btn = (key, fn, cls = "ghost") => {
      const b = document.createElement("button");
      b.className = `btn small ${cls}`;
      b.textContent = tr(key);
      b.onclick = fn;
      acts.appendChild(b);
    };
    if (done) btn(isKeep(it) ? "ai.accept" : "ai.restore", () => undoItem(it));
    else if (ignored) btn("ai.unignore", () => setIgnored([it], false));
    else {
      btn(isKeep(it) ? "ai.restore" : "ai.accept", () => acceptItems([it]), "");
      btn("ai.ignore", () => setIgnored([it], true));
    }
    list.appendChild(el);
  }
}

/** A project was opened: show its suggestions, set the default target length, follow a running model job */
async function reviewOpened(p) {
  rv.jobFor = null;
  $("#aiJob").classList.add("hidden");
  const dur = p.meta.duration || 0;
  $("#aiTarget").value = Math.max(5, Math.round(Math.min(60, dur * 0.4) / 5) * 5);
  renderReview();
  try {
    const r = await api(`/api/projects/${p.id}/review`);
    if (r.job && state.project && state.project.id === p.id) followReview(p.id, r.job);
  } catch { /* the library packages may be missing; the buttons say so when clicked */ }
}

function reviewOptions() {
  const mode = $('input[name="aiMode"]:checked').value;
  return { mode, note: $("#aiNote").value.trim(), target: mode === "best" ? parseFloat($("#aiTarget").value) || null : null };
}

async function runLocal() {
  const pid = state.project.id;
  try {
    await saveNow();   // the rules read the saved subtitles
    const r = await api(`/api/projects/${pid}/review/local`, { method: "POST" });
    if (!state.project || state.project.id !== pid) return;
    state.review = r.review;
    const n = r.found, shown = r.review.items.filter((x) => x.source === "rule").length;
    // Some may fall inside lines the model already suggests cutting; those aren't listed twice
    toast(!n ? tr("ai.localNone") : shown < n ? tr("ai.localFoundIn", { n, m: n - shown }) : tr("ai.localFound", { n }));
    renderReview();
    if (clipVisible()) renderClip();
  } catch (e) {
    toast(e.message, true);
  }
}

async function runModel() {
  const pid = state.project.id, opts = reviewOptions();
  try {
    await saveNow();   // the model reads the saved subtitles
    const est = await api(`/api/projects/${pid}/review/estimate`, { json: opts });
    const tokens = (est.prompt + est.completion).toLocaleString();
    const cost = est.cost != null ? tr("ai.estCost", { cost: est.cost.toFixed(3) }) : tr("ai.estNoPrice");
    if (state.review && state.review.items.some((x) => x.source === "ai") && !confirm(tr("ai.replaceConfirm"))) return;
    if (!confirm(tr("ai.confirm", { model: est.model, n: est.lines, tokens, cost }))) return;
    const job = await api(`/api/projects/${pid}/review`, { json: opts });
    await followReview(pid, job.id, "a");
  } catch (e) {
    toast(e.message, true);
  }
}

/** "再提要求": one sentence to the model, against what is cut now */
async function runAsk() {
  const pid = state.project.id, text = $("#aiAskText").value.trim();
  if (!text) return $("#aiAskText").focus();
  try {
    await saveNow();   // the model reads the saved subtitles and cuts
    const est = await api(`/api/projects/${pid}/review/estimate`, { json: { mode: "refine", text } });
    const tokens = (est.prompt + est.completion).toLocaleString();
    const cost = est.cost != null ? tr("ai.estCost", { cost: est.cost.toFixed(3) }) : tr("ai.estNoPrice");
    if (!confirm(tr("ai.askConfirm", { model: est.model, tokens, cost }))) return;
    const job = await api(`/api/projects/${pid}/review/refine`, { json: { text } });
    $("#aiAskText").value = "";
    await followReview(pid, job.id, "qk");
  } catch (e) {
    toast(e.message, true);
  }
}

/** Earlier requests and the model's one-line answers */
function renderAskLog() {
  const log = $("#aiLog"), reqs = (state.review && state.review.requests) || [];
  log.innerHTML = "";
  for (const r of reqs) {
    const el = document.createElement("div");
    el.className = "ai-log-row";
    el.innerHTML = '<div class="me"></div><div class="ai"></div>';
    $(".me", el).textContent = r.text;
    $(".ai", el).textContent = r.reply + " " + tr("ai.askN", { n: r.n })
      + (r.usage && r.usage.cost != null ? " · " + tr("ai.cost", { cost: r.usage.cost.toFixed(3) }) : "");
    log.appendChild(el);
  }
  log.scrollTop = log.scrollHeight;
}

/** prune: id prefixes of ignore flags that belong to the suggestions this job replaces */
async function followReview(pid, jid, prune = "") {
  const here = () => state.project && state.project.id === pid;
  rv.jobFor = pid;
  renderReview();
  try {
    const done = await watchJob(jid, $("#aiJob"));
    if (!here()) return;
    const r = await api(`/api/projects/${pid}/review`);
    state.review = r.review;
    // Replaced suggestions: forget which of them were ignored (the others keep their flags)
    state.edit.ignored = (state.edit.ignored || []).filter((id) => !prune.includes(id[0]));
    scheduleSave();
    toast(done.message);
    $("#aiJob").classList.add("hidden");
  } catch (e) {
    if (here()) toast(e.message, true);
  } finally {
    if (rv.jobFor === pid) rv.jobFor = null;
    if (here()) {
      renderReview();
      if (clipVisible()) renderClip();
    }
  }
}

$("#btnAiLocal").onclick = runLocal;
$("#btnAiRun").onclick = runModel;
$$('input[name="aiMode"]').forEach((r) => { r.onchange = renderReview; });
$("#btnAiAsk").onclick = runAsk;
$("#aiAskText").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); runAsk(); }
});
$("#btnAiAll").onclick = () => acceptItems(rvItems().filter(isOpen));
$("#btnAiIgnoreAll").onclick = () => setIgnored(rvItems().filter(isOpen), true);
$("#btnAiClear").onclick = async () => {
  if (!confirm(tr("ai.clearConfirm"))) return;
  const pid = state.project.id;
  try {
    await api(`/api/projects/${pid}/review`, { method: "DELETE" });
    state.review = null;
    state.edit.ignored = (state.edit.ignored || []).filter((id) => id.startsWith("f"));   // keep subtitle-fix flags
    scheduleSave();
    renderReview();
    if (clipVisible()) renderClip();
  } catch (e) {
    toast(e.message, true);
  }
};
