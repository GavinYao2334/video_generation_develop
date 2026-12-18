// ---------------------------------------------------------------------------
// Undo / redo for the whole project, like a drawing program's history. It covers the subtitles, cuts and recordings
// ("edit"), the subtitle style, the cover and the titles / descriptions. Ctrl+Z steps back and Ctrl+Y (or
// Ctrl+Shift+Z) steps forward, in the order things were done, whatever tab they were done on. The History list in the
// top bar shows every step and jumps to any of them; the steps after it stay listed, greyed, to redo.
//
// Each step keeps how its part of the project looked just before the change (that part only). Stepping back puts it
// back and keeps the part's current look for redo, so the parts never mix. While typing in a box, Ctrl+Z is the box's
// own undo. The history lasts while the project is open in this page.
// ---------------------------------------------------------------------------
const HIST = { undo: [], redo: [], last: { key: "", t: 0 } };
const HIST_MAX = 200;
// The tab each step is listed under
const HIST_TAG = { subs: "hist.tag.subs", cut: "hist.tag.cut", audio: "hist.tag.audio", style: "hist.tag.style",
                   cover: "hist.tag.cover", publish: "hist.tag.publish" };

/** The parts of the project that undo covers: get() its state as a string, set() puts one back */
const HIST_AREAS = {
  edit: { get: editState, set: restoreEdit },         // app.js: subtitles, cuts, recordings
  style: { get: styleState, set: restoreStyle },      // app.js: the subtitle look
  cover: { get: () => JSON.stringify(CV.doc), set: cvRestore },   // cover.js
  publish: { get: pubState, set: pubRestore },        // publish.js
};

/** Before a change: remember how its part looks now. label: an i18n key for the list (args: its values; tag: the
 *  tab it shows under). Changes with the same key in a row (typing, dragging a slider) are one step: within a
 *  moment, or as long as nothing else is done in between when hold is set. before: the look, when it was taken
 *  earlier. */
function histPush(area, label, { key = "", args = null, tag = area, hold = false, before = null } = {}) {
  if (!state.project) return;
  const now = Date.now();
  if (key && key === HIST.last.key && (hold || now - HIST.last.t < 900) && HIST.undo.length) {
    HIST.last.t = now;
    return;
  }
  HIST.last = { key, t: now };
  HIST.undo.push({ area, label, args, tag, t: now, state: before ?? HIST_AREAS[area].get() });
  if (HIST.undo.length > HIST_MAX) HIST.undo.shift();
  HIST.redo = [];
  histRender();
}
/** One step back (or forward). quiet: no message (jumping several steps from the list) */
function histStep(back = true, quiet = false) {
  const from = back ? HIST.undo : HIST.redo, to = back ? HIST.redo : HIST.undo;
  const e = from.pop();
  if (!e) {
    if (!quiet) toast(tr(back ? "toast.noUndo" : "hist.noRedo"));
    return null;
  }
  const a = HIST_AREAS[e.area];
  to.push({ ...e, state: a.get() });
  a.set(e.state);
  HIST.last = { key: "", t: 0 };
  if (!quiet) toast(tr(back ? "hist.undone" : "hist.redone", { what: histText(e) }));
  histRender();
  return e;
}
/** Go to the point where n steps are done (0: as the project was opened) */
function histGo(n) {
  let moved = 0;
  while (HIST.undo.length > n && histStep(true, true)) moved--;
  while (HIST.undo.length < n && histStep(false, true)) moved++;
  if (moved) toast(tr(moved < 0 ? "hist.backN" : "hist.forwardN", { n: Math.abs(moved) }));
}
/** Another project was opened */
function histClear() {
  HIST.undo = []; HIST.redo = []; HIST.last = { key: "", t: 0 };
  histRender();
}
/** Forget one part's steps (the subtitles were made again: older states don't fit the new timing) */
function histDrop(area) {
  HIST.undo = HIST.undo.filter((e) => e.area !== area);
  HIST.redo = HIST.redo.filter((e) => e.area !== area);
  HIST.last = { key: "", t: 0 };
  histRender();
}
/** A short piece of a line's text for the list */
function histShort(s, n = 12) {
  s = String(s || "").replace(/\s+/g, " ").trim();
  return [...s].length > n ? [...s].slice(0, n).join("") + "…" : s;
}
// e.ai: a step an AI agent made (agent.js)
function histText(e) { return `${e.ai ? tr("agent.tag") + " · " : ""}${tr(HIST_TAG[e.tag])} · ${tr(e.label, e.args || {})}`; }

// ---------------------------------------------------------------------------
// Top bar: undo, redo and the History list
// ---------------------------------------------------------------------------
function histRender() {
  $("#btnUndo").disabled = !HIST.undo.length;
  $("#btnRedo").disabled = !HIST.redo.length;
  $("#btnUndo").title = HIST.undo.length ? tr("hist.undoWhat", { what: histText(HIST.undo.at(-1)) }) : tr("hist.undoTip");
  $("#btnRedo").title = HIST.redo.length ? tr("hist.redoWhat", { what: histText(HIST.redo.at(-1)) }) : tr("hist.redoTip");
  if ($("#histPop").classList.contains("hidden")) return;
  const n = HIST.undo.length, m = HIST.redo.length;
  const time = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const row = (e, pos, future) =>
    `<div class="hist-row${future ? " future" : ""}${pos === n ? " cur" : ""}" data-n="${pos}">` +
    (e.ai ? `<span class="hist-tag hist-ai">${esc(tr("agent.tag"))}</span>` : "") +
    `<span class="hist-tag">${esc(tr(HIST_TAG[e.tag]))}</span><span class="hist-what">${esc(tr(e.label, e.args || {}))}</span>` +
    `<span class="hist-time">${time(e.t)}</span></div>`;
  const rows = [];
  HIST.redo.forEach((e, i) => rows.push(row(e, n + m - i, true)));   // redo[0] is the furthest step
  for (let j = n - 1; j >= 0; j--) rows.push(row(HIST.undo[j], j + 1, false));
  rows.push(`<div class="hist-row start${n === 0 ? " cur" : ""}" data-n="0"><span class="hist-what">${esc(tr("hist.start"))}</span></div>`);
  $("#histList").innerHTML = rows.join("");
}
$("#btnUndo").onclick = () => histStep(true);
$("#btnRedo").onclick = () => histStep(false);
$("#btnHist").onclick = (e) => {
  e.stopPropagation();
  $("#histPop").classList.toggle("hidden");
  histRender();
};
$("#histList").onclick = (e) => {
  const r = e.target.closest(".hist-row");
  if (r) histGo(+r.dataset.n);
};
$("#histPop").onclick = (e) => e.stopPropagation();
document.addEventListener("click", () => $("#histPop").classList.add("hidden"));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#histPop").classList.contains("hidden")) { $("#histPop").classList.add("hidden"); e.stopPropagation(); }
}, true);
histRender();
