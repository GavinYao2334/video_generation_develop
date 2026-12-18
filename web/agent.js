// AI agents edit through this page. An agent (for example Claude, through the MCP server mcp_server.py) sends a
// request to the backend (studio/api_agent.py); this page picks it up and carries it out with the same functions as
// the buttons. So an agent's edit shows at once, is saved as usual, and is one step in the undo history marked "AI":
// Ctrl+Z takes it back like any other step. Reading (the project list, the transcript, a frame) doesn't need the
// page; mcp_server.py asks the backend for those itself.
//
// Line numbers are positions in the subtitle list sorted by start time, as get_transcript lists them; times are
// seconds in the original video.
"use strict";

/** The subtitle lines in a form that compares the page's copy with the backend's (order and rounding aside). */
function agentCueSig(cues) {
  return (cues || []).map((c) => `${(+c.start).toFixed(2)}|${c.text}`).sort().join("\n");
}

/** Make sure the project is the one open here (opening it if not) and show the Cut tab, where cuts can be seen.
 *  When it is open already but its subtitles changed outside the page (an agent ran recognition), load it again
 *  instead of saving: the page's old copy would overwrite the new subtitles. */
async function agentOpen(pid) {
  if (!pid) throw new Error(tr("agent.noProject"));
  if (state.project && state.project.id === pid) {
    if (state.saveTimer) await saveNow();   // edits made here that the backend hasn't seen yet
    else {
      const p = await api(`/api/projects/${pid}`);
      if (agentCueSig(p.cues) !== agentCueSig(state.cues)) await openProject(pid);
      else await saveNow();   // saving sorts the lines by start, the order get_transcript numbers them in
    }
  } else {
    if (state.project) await saveNow();
    await openProject(pid);
  }
  const tab = $('.tab[data-tab="clip"]');
  if (tab && !tab.classList.contains("active")) tab.click();
}

function agentState() {
  if (!state.project) return { project_id: null };
  const dur = state.project.meta.duration;
  const cut = state.removed.reduce((n, [a, b]) => n + (b - a), 0);
  return {
    project_id: state.project.id, name: state.project.name, lines: state.cues.length,
    cut_lines: state.cues.filter(isCueCut).length, duration: +dur.toFixed(2), final_duration: +(dur - cut).toFixed(2),
    pause_removal: !!state.edit.pause.on, undo_steps: HIST.undo.length,
  };
}

/** Run one edit and mark the undo steps it made as the agent's (history.js shows them with "AI"), with a toast. */
function agentStep(fn) {
  const before = HIST.undo.length, top = HIST.undo[before - 1];
  fn();
  const made = HIST.undo.slice(HIST.undo[before - 1] === top ? before : 0);
  made.forEach((e) => (e.ai = true));
  histRender();
  if (made.length) toast(tr("agent.did", { what: tr(made[made.length - 1].label, made[made.length - 1].args || {}) }));
}

function agentLines(lines) {
  const n = state.cues.length;
  const idx = [...new Set((lines || []).map(Number))].filter((i) => Number.isInteger(i) && i >= 0 && i < n);
  if (!idx.length) throw new Error(tr("agent.badLines", { n: n - 1 }));
  return idx.sort((a, b) => a - b);
}

async function agentCutLines({ project_id, lines }, cut) {
  await agentOpen(project_id);
  const idx = agentLines(lines);
  const sel = state.sel;
  state.sel = new Set(idx);
  agentStep(() => setCutSel(cut));
  state.sel = sel;
  updateSelClasses();
  updateSelInfo();
  await saveNow();
  return { ...agentState(), changed: idx.map((i) => ({ line: i, text: state.cues[i].text, cut: isCueCut(state.cues[i]) })) };
}

const AGENT_TOOLS = {
  async get_editor_state() { return agentState(); },

  async open_project({ project_id }) {
    await agentOpen(project_id);
    return agentState();
  },

  cut_lines(args) { return agentCutLines(args, true); },
  restore_lines(args) { return agentCutLines(args, false); },

  async cut_time_range({ project_id, start, end, restore = false }) {
    await agentOpen(project_id);
    const dur = state.project.meta.duration;
    const a = Math.max(0, +start), b = Math.min(dur, +end);
    if (!(b - a >= 0.04)) throw new Error(tr("agent.badRange", { d: dur.toFixed(2) }));
    agentStep(() => {
      snapshot(restore ? "hist.rangeRestore" : "hist.rangeCut", { a: fmtTime(a), b: fmtTime(b) });
      state.edit.cuts = restore ? mergeRanges(subtractRange(state.edit.cuts, a, b)) : mergeRanges([...state.edit.cuts, [a, b]]);
      afterEdit();
    });
    await saveNow();
    return agentState();
  },

  async set_pause_removal({ project_id, on = true }) {
    await agentOpen(project_id);
    if (!state.words.length) throw new Error(tr("toast.needWords"));
    if (!!state.edit.pause.on !== !!on) agentStep(() => $("#btnPause").onclick());
    await saveNow();
    return { ...agentState(), pauses_removed: state.pauses.filter((p) => p.on).length };
  },

  async undo({ steps = 1 }) {
    if (!state.project) throw new Error(tr("agent.noProject"));
    const done = [];
    for (let i = 0; i < Math.min(50, Math.max(1, +steps || 1)); i++) {
      const e = histStep(true, true);
      if (!e) break;
      done.push(tr(e.label, e.args || {}));
    }
    if (done.length) toast(tr("agent.undone", { n: done.length }));
    await saveNow();
    return { ...agentState(), undone: done };
  },

  async seek({ project_id, time }) {
    await agentOpen(project_id);
    video.pause();
    video.currentTime = Math.min(Math.max(0, +time || 0), state.project.meta.duration);
    return { time: +video.currentTime.toFixed(2) };
  },

  async export_video({ project_id, burn_subtitles = true, quality = "fast" }) {
    await agentOpen(project_id);
    const mode = quality === "quality" ? "quality" : "fast";
    if (burn_subtitles && !state.cues.length) throw new Error(tr("toast.noSubsBurn"));
    $("#expBurn").checked = !!burn_subtitles;
    $(`input[name="mode"][value="${mode}"]`).checked = true;
    await saveNow();
    const pid = state.project.id;
    const job = await api(`/api/projects/${pid}/export`, { json: { mode, burn: !!burn_subtitles } });
    toast(tr("agent.exporting"));
    $("#expDone").classList.add("hidden");
    watchJob(job.id, $("#expJob")).then((done) => {
      if (!state.project || state.project.id !== pid) return;
      $("#expDone").classList.remove("hidden");
      $("#btnDownload").href = `/api/projects/${pid}/output?v=${Date.now()}`;
      toast(done.message);
    }).catch((e) => toast(e.message, true));
    return { job_id: job.id };
  },
};

/** Wait for requests (studio/api_agent.py answers after 20 s with none) and carry them out, one at a time. */
async function agentLoop() {
  for (;;) {
    let cmd = null;
    try {
      cmd = (await api("/api/agent/next")).cmd;
    } catch {
      await new Promise((r) => setTimeout(r, 3000));   // the app was restarted, or is stopping
      continue;
    }
    if (!cmd) continue;
    let reply;
    try {
      const fn = AGENT_TOOLS[cmd.tool];
      if (!fn) throw new Error(tr("agent.unknown", { name: cmd.tool }));
      reply = { ok: true, result: await fn(cmd.args || {}) };
    } catch (e) {
      reply = { ok: false, error: e.message || String(e) };
    }
    try { await api(`/api/agent/done/${cmd.id}`, { json: reply }); } catch { /* the caller gave up */ }
  }
}
agentLoop();
