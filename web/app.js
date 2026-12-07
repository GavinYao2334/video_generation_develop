/* 字幕工作台前端：原生 JS，无需构建 */
"use strict";

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers = { "Content-Type": "application/json" };
    init.method = opts.method || "POST";
  }
  const r = await fetch(path, init);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.blob();
  if (!r.ok) throw new Error((data && data.error) || `请求失败 ${r.status}`);
  return data;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", isErr);
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), isErr ? 5000 : 2500);
}

function fmtTime(t) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${String(m).padStart(2, "0")}:${s.toFixed(2).padStart(5, "0")}`;
}
function parseTime(str) {
  const m = String(str).trim().match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  return (m[1] ? +m[1] * 60 : 0) + +m[2];
}
function displayLen(s) {
  let n = 0;
  for (const ch of s) n += ch.codePointAt(0) > 0x2e80 ? 1 : 0.5;
  return n;
}
function hexToRgba(hex, alpha255 = 0) {
  const h = hex.replace("#", "");
  const r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${((255 - alpha255) / 255).toFixed(3)})`;
}

// ---------------------------------------------------------------------------
// 全局状态
// ---------------------------------------------------------------------------
const state = {
  meta: null,        // /api/meta：字体、预设、模型状态
  project: null,     // 当前项目
  cues: [],          // [{start,end,text}]
  style: null,
  activeIdx: -1,
  history: [],       // 撤销栈
  saveTimer: null,
  // 剪辑（只记录剪掉的时间段，原视频和字幕都不动）
  words: [],         // 逐字时间戳 [[start,end],...]，用来找说话停顿
  edit: null,        // {cuts:[[a,b]], pause:{on,min,keep,max,override}}，存进 project.json
  cutsMerged: [],    // 文字剪辑剪掉的区间（合并后）
  pauses: [],        // 找到的停顿 [{key,a,b,len,range,broll,on}]
  removed: [],       // 最终剪掉的区间 = 文字剪辑 ∪ 去停顿，播放和导出都用它
  sel: new Set(),    // 剪辑页选中的字幕序号
  selAnchor: -1,
  range: { a: null, b: null },   // 手动选的时间区间（开头/结尾），用来按时间剪
  preview: null,     // 试听时临时跳过的区间（还没真剪）
};
const PAUSE_DEFAULT = { on: false, min: 0.6, keep: 0.3, max: 3, override: {} };
const video = $("#video");

// ---------------------------------------------------------------------------
// 页面切换
// ---------------------------------------------------------------------------
function showHome() {
  state.project = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
  $("#editor").classList.add("hidden");
  $("#home").classList.remove("hidden");
  $("#projName").textContent = "";
  history.replaceState(null, "", "#");
  showEntry(localStorage.getItem("homeEntry") || "subtitle");
}

// 首页两个入口：字幕剪辑 / 素材成片（记住上次选的）
function showEntry(name) {
  if (name !== "studio") name = "subtitle";
  localStorage.setItem("homeEntry", name);
  document.querySelectorAll(".entry").forEach((b) => b.classList.toggle("on", b.dataset.entry === name));
  $("#entrySubtitle").classList.toggle("hidden", name !== "subtitle");
  $("#entryStudio").classList.toggle("hidden", name !== "studio");
  if (name === "subtitle") loadProjects(); else loadLlm();
}
document.querySelectorAll(".entry").forEach((b) => { b.onclick = () => showEntry(b.dataset.entry); });

async function loadLlm() {
  const box = $("#llmList");
  const s = await api("/api/llm");
  box.innerHTML = "";
  if (s.error) {
    box.innerHTML = '<div class="empty"></div>';
    $(".empty", box).textContent = s.error;
    return;
  }
  const names = { vision: "看图", text: "文字" };
  for (const [role, m] of Object.entries(s.models)) {
    const el = document.createElement("div");
    el.className = "llm-row";
    el.innerHTML = '<span class="role"></span><span class="model"></span><span class="key"></span>';
    $(".role", el).textContent = names[role] || role;
    $(".model", el).textContent = `${m.provider} · ${m.model}`;
    $(".key", el).textContent = "API key " + m.key;
    $(".key", el).classList.add(m.key === "未配置" ? "no" : "ok");
    box.appendChild(el);
  }
  if (!box.children.length) box.innerHTML = '<div class="empty">config.toml 里还没有配置模型。</div>';
}

async function loadProjects() {
  const list = await api("/api/projects");
  const box = $("#projects");
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = '<div class="empty">还没有项目，拖一个视频进来试试。</div>';
    return;
  }
  for (const p of list) {
    const el = document.createElement("div");
    el.className = "proj";
    el.innerHTML = `<div class="proj-title"></div>
      <div class="proj-meta">${fmtTime(p.duration)} · ${p.cues ? p.cues + " 条字幕" : "未生成字幕"} · ${new Date(p.created * 1000).toLocaleString()}</div>
      <button class="proj-del" title="删除项目">✕</button>`;
    $(".proj-title", el).textContent = p.name;
    el.onclick = () => openProject(p.id);
    $(".proj-del", el).onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`删除项目「${p.name}」？\n会删除工作区里的视频副本、字幕和导出文件（原视频不受影响）。`)) return;
      await api(`/api/projects/${p.id}`, { method: "DELETE" });
      loadProjects();
    };
    box.appendChild(el);
  }
}

async function openProject(pid, pendingJob = null) {
  const p = await api(`/api/projects/${pid}`);
  state.project = p;
  state.cues = p.cues || [];
  state.style = { ...p.style };
  state.history = [];
  state.activeIdx = -1;
  state.words = p.words || [];
  const e = p.edit || {};
  state.edit = { cuts: e.cuts || [], pause: { ...PAUSE_DEFAULT, ...(e.pause || {}) } };
  state.edit.pause.override = { ...(state.edit.pause.override || {}) };
  state.sel = new Set();
  state.range = { a: null, b: null };
  state.preview = null;
  fillPauseForm();
  $("#home").classList.add("hidden");
  $("#editor").classList.remove("hidden");
  $("#projName").textContent = p.name;
  $("#maxChars").value = p.max_chars || 14;
  history.replaceState(null, "", "#" + pid);
  fillStyleForm();
  renderCues();
  $("#expDone").classList.toggle("hidden", !p.last_export);
  $("#expJob").classList.add("hidden");
  $("#btnSrt").href = `/api/projects/${pid}/srt`;
  $("#btnSrtSource").href = `/api/projects/${pid}/srt?timeline=source`;
  $("#btnDownload").href = `/api/projects/${pid}/output`;

  if (pendingJob && pendingJob.kind === "proxy") {
    stageMsg("这个视频格式浏览器无法直接播放，正在生成预览副本…<br>（只用于预览，导出仍用原视频）");
    await watchJob(pendingJob.id, null);
    stageMsg(null);
  }
  video.src = `/api/projects/${pid}/media?v=${Date.now()}`;
}

function stageMsg(html) {
  const m = $("#stageMsg");
  m.classList.toggle("hidden", !html);
  if (html) m.innerHTML = html;
}

// ---------------------------------------------------------------------------
// 上传
// ---------------------------------------------------------------------------
function uploadFile(file) {
  const bar = $("#uploadBar");
  bar.classList.remove("hidden");
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/upload?name=${encodeURIComponent(file.name)}`);
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("div", bar).style.width = (e.loaded / e.total * 100) + "%"; };
  xhr.onload = () => {
    bar.classList.add("hidden");
    $("div", bar).style.width = "0";
    const res = JSON.parse(xhr.responseText || "{}");
    if (xhr.status !== 200) return toast(res.error || "上传失败", true);
    openProject(res.project.id, res.job);
  };
  xhr.onerror = () => { bar.classList.add("hidden"); toast("上传失败", true); };
  xhr.send(file);
}

const drop = $("#drop");
// 只有首页的“字幕剪辑”入口可见时，拖进来的视频才上传
const dropActive = () => !$("#home").classList.contains("hidden") && !$("#entrySubtitle").classList.contains("hidden");
$("#fileInput").onchange = (e) => e.target.files[0] && uploadFile(e.target.files[0]);
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, (e) => {
  e.preventDefault();
  if (dropActive()) drop.classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, (e) => {
  e.preventDefault();
  drop.classList.remove("over");
}));
document.addEventListener("drop", (e) => {
  const f = e.dataTransfer.files[0];
  if (f && dropActive()) uploadFile(f);
});

// ---------------------------------------------------------------------------
// 后台任务轮询
// ---------------------------------------------------------------------------
async function watchJob(jid, box) {
  if (box) {
    box.classList.remove("hidden", "error");
  }
  while (true) {
    const j = await api(`/api/jobs/${jid}`);
    if (box) {
      $(".job-bar div", box).style.width = (j.progress * 100).toFixed(1) + "%";
      $("span", box).textContent = j.status === "error" ? j.error : j.message;
    }
    if (j.status === "done") return j;
    if (j.status === "error") {
      if (box) box.classList.add("error");
      throw new Error(j.error);
    }
    await new Promise((r) => setTimeout(r, 500));
  }
}

// ---------------------------------------------------------------------------
// 字幕叠加预览：按 subtitle.py 里 write_ass 完全相同的公式计算
// ---------------------------------------------------------------------------
const fontScaleCache = {};
/** libass 把“字号”定义为字体的 (上伸+下伸) 总高度，而 CSS 的 font-size 是 em。
 *  这里用 canvas 量出字体的上下伸高度，得到换算系数，保证预览和导出一样大。 */
function fontScale(font, bold) {
  const key = font + bold;
  if (fontScaleCache[key]) return fontScaleCache[key];
  const ctx = document.createElement("canvas").getContext("2d");
  ctx.font = `${bold ? "700 " : ""}100px "${font}"`;
  const m = ctx.measureText("测试");
  const h = (m.fontBoundingBoxAscent || 0) + (m.fontBoundingBoxDescent || 0);
  return (fontScaleCache[key] = h > 0 ? 100 / h : 1);
}

function videoRect() {
  // video 用 object-fit: contain，算出画面实际显示的区域
  const W = video.clientWidth, H = video.clientHeight;
  const { w, h } = state.project.meta;
  const ar = w / h;
  let dw = W, dh = W / ar;
  if (dh > H) { dh = H; dw = H * ar; }
  return { x: (W - dw) / 2, y: (H - dh) / 2, w: dw, h: dh, s: dh / h };
}

function outlineShadows(r, color) {
  // 用一圈 text-shadow 模拟 ASS 的圆形描边
  if (r <= 0) return [];
  const out = [];
  const steps = Math.max(16, Math.ceil(r * 3));
  for (const rr of r > 2 ? [r, r * 0.66, r * 0.33] : [r]) {
    for (let i = 0; i < steps; i++) {
      const a = (i / steps) * Math.PI * 2;
      out.push(`${(Math.cos(a) * rr).toFixed(2)}px ${(Math.sin(a) * rr).toFixed(2)}px 0 ${color}`);
    }
  }
  return out;
}

function renderOverlay() {
  const ov = $("#overlay");
  if (!state.project) return;
  const R = videoRect();
  Object.assign(ov.style, { left: R.x + "px", top: R.y + "px", width: R.w + "px", height: R.h + "px" });

  const t = video.currentTime;
  const idx = state.cues.findIndex((c) => t >= c.start && t < c.end);
  if (idx !== state.activeIdx) setActive(idx);
  const cue = state.cues[idx];
  // 内容、样式、尺寸都没变就不重画(播放时每帧都会调用)
  const key = cue ? JSON.stringify([cue.text, state.style, R.w, R.h]) : "";
  if (key === renderOverlay.lastKey) return;
  renderOverlay.lastKey = key;
  if (!cue || !cue.text.trim()) { ov.innerHTML = ""; return; }

  const st = state.style, { w, h } = state.project.meta;
  const short = Math.min(w, h);
  const fs = Math.round(short * st.font_size);
  const outline = Math.round(fs * st.outline);
  const shadow = Math.round(fs * (st.shadow || 0));
  const marginV = Math.round(h * st.margin_bottom);
  const marginLR = Math.round(w * 0.06);
  const s = R.s;

  const wrap = document.createElement("div");
  wrap.className = "sub-wrap";
  Object.assign(wrap.style, { left: marginLR * s + "px", right: marginLR * s + "px", bottom: marginV * s + "px" });
  const lines = cue.text.split("\n");
  lines.forEach((ln, i) => {
    const span = document.createElement("span");
    span.className = "sub-line";
    span.textContent = ln;
    Object.assign(span.style, {
      fontFamily: `"${st.font}"`,
      fontWeight: st.bold ? 700 : 400,
      fontSize: fs * fontScale(st.font, st.bold) * s + "px",
      lineHeight: fs * s + "px",
      color: st.color,
      letterSpacing: (st.spacing || 0) * s + "px",
    });
    if (st.box) {
      Object.assign(span.style, {
        background: hexToRgba(st.box_color || "#000000", st.box_alpha ?? 128),
        padding: `${outline * s}px ${outline * s}px`,
        textShadow: "none",
      });
    } else {
      const sh = outlineShadows(outline * s, st.outline_color);
      if (shadow > 0) {
        const d = shadow * s, c = "rgba(0,0,0,0.61)";
        sh.push(...outlineShadows(outline * s, c).map((x) => {
          const [a, b, ...rest] = x.split(" ");
          return `${(parseFloat(a) + d).toFixed(2)}px ${(parseFloat(b) + d).toFixed(2)}px ${rest.join(" ")}`;
        }));
        sh.push(`${d}px ${d}px 0 ${c}`);
      }
      span.style.textShadow = sh.join(",");
    }
    wrap.appendChild(span);
    if (i < lines.length - 1) wrap.appendChild(document.createElement("br"));
  });
  ov.replaceChildren(wrap);
}

// 播放时每一帧刷新叠加层
function loop() {
  skipRemoved();
  renderOverlay();
  updateTransport();
  requestAnimationFrame(loop);
}

// ---------------------------------------------------------------------------
// 播放控制
// ---------------------------------------------------------------------------
const seek = $("#seek");
let seeking = false;
function updateTransport() {
  if (!state.project) return;
  $("#timeNow").textContent = fmtTime(video.currentTime);
  $("#timeDur").textContent = fmtTime(video.duration || state.project.meta.duration);
  if (!seeking && video.duration) seek.value = (video.currentTime / video.duration) * 1000;
  $("#btnPlay").textContent = video.paused ? "▶" : "❚❚";
}
seek.oninput = () => { seeking = true; if (video.duration) video.currentTime = (seek.value / 1000) * video.duration; };
seek.onchange = () => { seeking = false; seek.blur(); };
$("#btnPlay").onclick = togglePlay;
video.onclick = togglePlay;
function togglePlay() { video.paused ? video.play() : video.pause(); }
video.onerror = () => {
  if (state.project && video.getAttribute("src")) stageMsg("浏览器无法播放这个视频文件。<br>可以继续生成和导出字幕，但无法预览。");
};

document.addEventListener("keydown", (e) => {
  if ($("#editor").classList.contains("hidden")) return;
  // 只有焦点在“能打字”的地方才让出快捷键。进度条(range)、复选框、按钮被点过之后也会拿着焦点，
  // 以前把所有 INPUT 都当成在打字，结果拖过进度条后空格、I/O 全失效。
  const ae = document.activeElement;
  const typing = ae.tagName === "TEXTAREA" || ae.tagName === "SELECT" || ae.isContentEditable ||
    (ae.tagName === "INPUT" && !["range", "checkbox", "radio", "button"].includes(ae.type));
  if ((e.ctrlKey || e.metaKey) && e.key === "z" && !typing) { e.preventDefault(); undo(); return; }
  if (typing) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  // 下面这些键由我们处理，阻止浏览器默认行为：否则焦点在按钮上时空格会再点一次按钮，
  // 焦点在进度条上时方向键会让进度条自己也跳一下
  if (e.code === "KeyI") { e.preventDefault(); setRangeEnd("a"); return; }
  if (e.code === "KeyO") { e.preventDefault(); setRangeEnd("b"); return; }
  if (clipVisible() && (e.key === "Delete" || e.key === "Backspace")) {
    e.preventDefault();
    rangeReady() ? toggleRangeCut() : toggleCutSel();
    return;
  }
  if (e.key === "Escape") { state.sel.clear(); updateSelClasses(); clearRange(); return; }
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  if (e.key === "ArrowLeft") { e.preventDefault(); video.currentTime = Math.max(0, video.currentTime - (e.shiftKey ? 0.1 : 1)); }
  if (e.key === "ArrowRight") { e.preventDefault(); video.currentTime += e.shiftKey ? 0.1 : 1; }
});

// ---------------------------------------------------------------------------
// 字幕列表编辑
// ---------------------------------------------------------------------------
function snapshot() {
  // 字幕和剪辑一起记，Ctrl+Z 两边都能撤销
  state.history.push(JSON.stringify({ cues: state.cues, edit: state.edit }));
  if (state.history.length > 100) state.history.shift();
}
function undo() {
  const prev = state.history.pop();
  if (!prev) return toast("没有可撤销的操作");
  const s = JSON.parse(prev);
  state.cues = s.cues;
  state.edit = s.edit;
  fillPauseForm();
  renderCues();
  scheduleSave();
}
function savePayload() {
  return { cues: state.cues, style: state.style,
           edit: { ...state.edit, removed: state.removed } };
}

function scheduleSave() {
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(saveNow, 600);
}
async function saveNow() {
  clearTimeout(state.saveTimer);
  state.saveTimer = null;
  if (!state.project) return;
  state.cues.sort((a, b) => a.start - b.start);
  await api(`/api/projects/${state.project.id}`, { method: "PUT", json: savePayload() });
}

function autoSize(ta) { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + "px"; }

function renderCues() {
  const box = $("#cues");
  box.innerHTML = "";
  const max = +$("#maxChars").value || 14;
  $("#cueCount").textContent = state.cues.length ? `共 ${state.cues.length} 条字幕` : "还没有字幕，点“生成字幕”";
  $("#btnTranscribe").textContent = state.cues.length ? "重新识别" : "生成字幕";
  state.sel.clear();               // 字幕条目变了，剪辑页的选择作废
  recomputeEdit();
  state.cues.forEach((c, i) => {
    const el = document.createElement("div");
    el.className = "cue" + (i === state.activeIdx ? " active" : "") + (displayLen(c.text) > max ? " long" : "")
      + (isCueCut(c) ? " cut" : "");
    if (isCueCut(c)) el.title = "这句在“剪辑”页被剪掉了";
    el.dataset.idx = i;
    el.innerHTML = `
      <div class="cue-idx">${i + 1}</div>
      <div class="cue-times">
        <input class="t-start" value="${fmtTime(c.start)}" title="开始时间">
        <span class="arrow">→</span>
        <input class="t-end" value="${fmtTime(c.end)}" title="结束时间">
        <div class="cue-tools">
          <button data-act="setStart" title="开始时间 = 当前播放位置">⇤</button>
          <button data-act="setEnd" title="结束时间 = 当前播放位置">⇥</button>
          <button data-act="split" title="在光标处拆成两条">✂</button>
          <button data-act="merge" title="和下一条合并">⤓</button>
          <button data-act="insert" title="在后面插入一条">＋</button>
          <button data-act="del" class="del" title="删除">✕</button>
        </div>
      </div>
      <textarea rows="1" spellcheck="false"></textarea>`;
    const ta = $("textarea", el);
    ta.value = c.text;
    box.appendChild(el);
    autoSize(ta);

    el.addEventListener("click", (e) => {
      if (e.target.closest("input,textarea,button")) return;
      video.currentTime = c.start + 0.01;
    });
    ta.addEventListener("focus", () => { ta.dataset.before = ta.value; if (video.paused) video.currentTime = c.start + 0.01; });
    ta.addEventListener("input", () => {
      c.text = ta.value;
      autoSize(ta);
      el.classList.toggle("long", displayLen(ta.value) > max);
      scheduleSave();
    });
    ta.addEventListener("change", () => {
      // 文字改完(失焦)记一次撤销点
      if (ta.dataset.before !== ta.value) {
        const cur = c.text; c.text = ta.dataset.before; snapshot(); c.text = cur;
      }
    });
    for (const [cls, key] of [[".t-start", "start"], [".t-end", "end"]]) {
      const inp = $(cls, el);
      inp.addEventListener("change", () => {
        const v = parseTime(inp.value);
        if (v === null) { inp.value = fmtTime(c[key]); return toast("时间格式：分:秒，如 01:23.45", true); }
        snapshot();
        c[key] = v;
        if (c.end <= c.start) c.end = c.start + 0.5;
        renderCues();
        scheduleSave();
      });
    }
    $$("button", el).forEach((b) => b.addEventListener("click", () => cueAction(b.dataset.act, i, ta)));
  });
  renderEditViews();
}

function cueAction(act, i, ta) {
  const c = state.cues[i], t = video.currentTime;
  snapshot();
  if (act === "setStart") { c.start = t; if (c.end <= t) c.end = t + 1; }
  if (act === "setEnd") { if (t <= c.start) return toast("结束时间要晚于开始时间", true); c.end = t; }
  if (act === "del") state.cues.splice(i, 1);
  if (act === "insert") {
    const nxt = state.cues[i + 1];
    const start = c.end, end = nxt ? Math.max(start + 0.5, Math.min(nxt.start, start + 2)) : start + 2;
    state.cues.splice(i + 1, 0, { start, end, text: "新字幕" });
  }
  if (act === "merge") {
    const nxt = state.cues[i + 1];
    if (!nxt) return toast("已经是最后一条");
    c.text = (c.text + nxt.text).replace(/\s+/g, " ");
    c.end = nxt.end;
    state.cues.splice(i + 1, 1);
  }
  if (act === "split") {
    const pos = ta.selectionStart;
    if (!pos || pos >= c.text.length) return toast("先在文字里点一下要拆开的位置", true);
    // 按字数比例估算拆分时间点
    const ratio = displayLen(c.text.slice(0, pos)) / displayLen(c.text);
    const mid = c.start + (c.end - c.start) * ratio;
    state.cues.splice(i + 1, 0, { start: mid, end: c.end, text: c.text.slice(pos).trim() });
    c.text = c.text.slice(0, pos).trim();
    c.end = mid;
  }
  renderCues();
  scheduleSave();
}

function setActive(idx) {
  state.activeIdx = idx;
  $$(".cue").forEach((el) => el.classList.toggle("active", +el.dataset.idx === idx));
  const el = $(`.cue[data-idx="${idx}"]`);
  const editing = document.activeElement && document.activeElement.closest(".cues");
  if (el && !video.paused && !editing) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  $$(".tc.playing").forEach((x) => x.classList.remove("playing"));
  const tc = $(`.tc[data-i="${idx}"]`);
  if (tc) {
    tc.classList.add("playing");
    if (!video.paused && clipVisible()) tc.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

// 生成 / 重新断句
$("#btnTranscribe").onclick = async () => {
  if (state.cues.length && !confirm("重新识别会覆盖当前所有字幕（包括你的修改），继续吗？")) return;
  const btn = $("#btnTranscribe");
  btn.disabled = true;
  try {
    await saveNow();
    const job = await api(`/api/projects/${state.project.id}/transcribe`, { json: { max_chars: +$("#maxChars").value } });
    const done = await watchJob(job.id, $("#subJob"));
    const p = await api(`/api/projects/${state.project.id}`);
    state.history = [];
    state.cues = p.cues;
    state.words = p.words || [];
    renderCues();
    toast(done.message);
    setTimeout(() => $("#subJob").classList.add("hidden"), 1500);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    refreshModel();
  }
};
$("#btnResplit").onclick = async () => {
  if (!confirm("按新的字数重新断句，会覆盖你对字幕的修改，继续吗？")) return;
  try {
    snapshot();
    const p = await api(`/api/projects/${state.project.id}/resplit`, { json: { max_chars: +$("#maxChars").value } });
    state.cues = p.cues;
    renderCues();
    toast(`已重新断句，共 ${p.cues.length} 条（可 Ctrl+Z 撤销）`);
  } catch (e) { toast(e.message, true); }
};
$("#maxChars").onchange = () => renderCues();

// ---------------------------------------------------------------------------
// 剪辑：按文字剪 + 去停顿
// 原则：不改视频、不删字幕，只维护“剪掉的时间段”列表 → 随时一键恢复。
//   edit.cuts   文字剪辑剪掉的区间（原视频时间）
//   edit.pause  去停顿的参数；停顿本身每次根据逐字时间戳现算
//   removed     两者合并后的最终结果，播放时跳过、导出时剪掉
// ---------------------------------------------------------------------------
const CUT_PAD = 0.05;      // 剪句子时往前多剪 50ms，免得留下上一个字的尾音
const MIN_PIECE = 0.12;    // 夹在两段剪掉区间之间、短于这个的碎片一起剪掉

function mergeRanges(rs) {
  const s = rs.filter((r) => r[1] > r[0]).map((r) => [r[0], r[1]]).sort((a, b) => a[0] - b[0]);
  const out = [];
  for (const r of s) {
    const last = out[out.length - 1];
    if (last && r[0] <= last[1] + 1e-3) last[1] = Math.max(last[1], r[1]);
    else out.push(r);
  }
  return out;
}
function subtractRange(rs, a, b) {
  const out = [];
  for (const [s, e] of rs) {
    if (e <= a || s >= b) { out.push([s, e]); continue; }
    if (s < a) out.push([s, a]);
    if (e > b) out.push([b, e]);
  }
  return out;
}
function overlapLen(rs, a, b) {
  let n = 0;
  for (const [s, e] of rs) n += Math.max(0, Math.min(e, b) - Math.max(s, a));
  return n;
}

/** 一条字幕被剪掉的判定：一半以上的时长落在文字剪辑区间里 */
function isCueCut(c) {
  return overlapLen(state.cutsMerged, c.start, c.end) >= (c.end - c.start) * 0.5;
}

/** 剪掉第 first..last 条字幕(连续)要剪的区间：句子之间的空隙一起剪掉 */
function runRange(first, last) {
  const c = state.cues[first], prev = state.cues[first - 1];
  const a = Math.min(c.start, Math.max(prev ? prev.end : 0, c.start - CUT_PAD));
  return [a, state.cues[last].end];
}

/** 找说话停顿：相邻两个“没被剪掉的字”之间的空白。
 *  已被文字剪辑剪掉的部分不算停顿时长，这样剪掉一句后，前后两段空白会合成一段来判断。 */
function computePauses() {
  const P = state.edit.pause, dur = state.project.meta.duration, cuts = state.cutsMerged;
  if (!state.words.length) return [];
  const kept = state.words.filter(([s, e]) => overlapLen(cuts, s, e) < (e - s) * 0.5);
  const lead = P.keep * 0.4, tail = P.keep * 0.6;   // 留白：说话前留 40%，说完留 60%(尾音更容易被截)
  const res = [];
  let prev = 0;
  for (let i = 0; i <= kept.length; i++) {
    const isFirst = i === 0, isLast = i === kept.length;
    const next = isLast ? dur : kept[i][0];
    const len = next - prev - overlapLen(cuts, prev, next);
    if (len >= P.min) {
      const a = isFirst ? 0 : prev + tail;     // 片头空白从 0 开始剪
      const b = isLast ? dur : next - lead;    // 片尾空白剪到结尾
      if (b - a > 0.05) {
        const key = prev.toFixed(2);
        const auto = !(P.max > 0 && len > P.max);    // 太长的空白多半是空镜，默认保留
        const ov = P.override[key];
        res.push({ key, a: prev, b: next, len, range: [a, b], broll: !auto, on: ov !== undefined ? ov : auto });
      }
    }
    if (!isLast) prev = Math.max(prev, kept[i][1]);
  }
  return res;
}

function recomputeEdit() {
  if (!state.project || !state.edit) return;
  const dur = state.project.meta.duration;
  state.cutsMerged = mergeRanges(state.edit.cuts);
  state.pauses = computePauses();
  const pr = state.edit.pause.on ? state.pauses.filter((p) => p.on).map((p) => p.range) : [];
  const out = [];
  for (const r of mergeRanges([...state.cutsMerged, ...pr])) {
    const last = out[out.length - 1];
    if (r[0] - (last ? last[1] : 0) < MIN_PIECE) {
      if (last) last[1] = Math.max(last[1], r[1]); else out.push([0, r[1]]);
    } else out.push(r);
  }
  if (out.length && dur - out[out.length - 1][1] < MIN_PIECE) out[out.length - 1][1] = dur;
  state.removed = out;
}

/** 剪辑相关的所有显示：进度条红条、剪辑页文稿、统计、字幕页的“剪”标记 */
function renderEditViews() {
  if (!state.project) return;
  const dur = state.project.meta.duration;
  $("#cutMarks").innerHTML = state.removed.map(([a, b]) =>
    `<div style="left:${(a / dur * 100).toFixed(3)}%;width:${((b - a) / dur * 100).toFixed(3)}%"></div>`).join("");

  const cutLen = state.removed.reduce((n, [a, b]) => n + (b - a), 0);
  const nCut = state.cues.filter(isCueCut).length;
  const nPause = state.edit.pause.on ? state.pauses.filter((p) => p.on).length : 0;
  $("#clipSum").innerHTML = cutLen > 0
    ? `原长 ${fmtMin(dur)} → <b>剪后 ${fmtMin(dur - cutLen)}</b>（剪掉 ${cutLen.toFixed(1)} 秒：${nCut} 句，${nPause} 处停顿）`
    : "还没有剪辑";
  $("#btnRestoreAll").disabled = !(state.edit.cuts.length || state.edit.pause.on);

  const P = state.edit.pause;
  $("#btnPause").textContent = P.on ? "恢复所有停顿" : "去除停顿";
  $("#btnPause").classList.toggle("primary", !P.on);
  if (!state.words.length) $("#pauseInfo").textContent = "需要先生成字幕";
  else if (P.on) {
    const broll = state.pauses.filter((p) => p.broll && !p.on).length;
    $("#pauseInfo").textContent = `剪了 ${nPause} 处` + (broll ? `，${broll} 段空镜保留` : "") + "，点文稿里的标记可单独切换";
  } else $("#pauseInfo").textContent = `找到 ${state.pauses.filter((p) => p.on).length} 处停顿`;

  // 导出页提示
  const note = $("#expCutNote");
  note.classList.toggle("hidden", !cutLen);
  if (cutLen) note.textContent = `导出会应用剪辑：剪掉 ${cutLen.toFixed(1)} 秒，成片 ${fmtMin(dur - cutLen)}。`;
  $("#srtNote").textContent = cutLen ? "已按剪辑后的时间轴对齐，和导出的粗剪视频配套。" : "导入剪映 / PR / 达芬奇用。";
  $("#btnSrtSource").classList.toggle("hidden", !cutLen);

  renderSegs();
  renderRange();
  if (clipVisible()) renderClip();
}
function fmtMin(t) {
  const m = Math.floor(t / 60), s = Math.round(t - m * 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}
function clipVisible() {
  return !$("#editor").classList.contains("hidden") && !$('[data-panel="clip"]').classList.contains("hidden");
}

/** 剪辑页的文稿：字幕连成段落，停顿显示成小标记 */
function renderClip() {
  const box = $("#transcript");
  if (!state.cues.length) { box.innerHTML = '<div class="empty">先在“字幕”页生成字幕。</div>'; return; }
  const items = state.cues.map((c, i) => ({ t: c.start, i }));
  // 停顿标记放在“下一句话开口之前”，跨过被剪句子的停顿就会显示在被剪句子后面
  if (state.edit.pause.on) state.pauses.forEach((p) => items.push({ t: p.b - 1e-4, p }));
  items.sort((x, y) => x.t - y.t);
  const frag = document.createDocumentFragment();
  let prevEnd = null;
  for (const it of items) {
    if (it.p) {
      const p = it.p, el = document.createElement("span");
      el.className = "pz" + (p.on ? " on" : "") + (p.broll ? " broll" : "");
      el.textContent = `${p.on ? "✂" : "⏸"} ${p.len.toFixed(1)}s${p.broll && !p.on ? " 空镜" : ""}`;
      el.title = p.on ? "这段停顿会被剪掉，点击保留" : "这段停顿保留，点击剪掉";
      el.onclick = () => togglePause(p.key, !p.on);
      frag.appendChild(el);
      continue;
    }
    const c = state.cues[it.i];
    if (prevEnd !== null && c.start - prevEnd > 1.5) frag.appendChild(Object.assign(document.createElement("span"), { className: "para-gap" }));
    prevEnd = c.end;
    const el = document.createElement("span");
    el.className = "tc" + (isCueCut(c) ? " cut" : "") + (state.sel.has(it.i) ? " sel" : "") + (it.i === state.activeIdx ? " playing" : "");
    el.dataset.i = it.i;
    el.textContent = c.text;
    el.title = fmtTime(c.start);
    el.onclick = (e) => selectCue(it.i, e);
    frag.appendChild(el);
    frag.appendChild(document.createTextNode(" "));
  }
  box.replaceChildren(frag);
  updateSelInfo();
}

function selectCue(i, e) {
  clearRange();
  if (e.shiftKey && state.selAnchor >= 0) {
    const [a, b] = [Math.min(state.selAnchor, i), Math.max(state.selAnchor, i)];
    state.sel = new Set(Array.from({ length: b - a + 1 }, (_, k) => a + k));
  } else if (e.ctrlKey || e.metaKey) {
    state.sel.has(i) ? state.sel.delete(i) : state.sel.add(i);
    state.selAnchor = i;
  } else {
    state.sel = new Set([i]);
    state.selAnchor = i;
    video.currentTime = state.cues[i].start + 0.01;
  }
  updateSelClasses();
}
function updateSelClasses() {
  $$(".tc").forEach((el) => el.classList.toggle("sel", state.sel.has(+el.dataset.i)));
  updateSelInfo();
}
function updateSelInfo() {
  $("#selInfo").textContent = state.sel.size ? `已选 ${state.sel.size} 句` : "";
}

/** 剪掉 / 恢复选中的句子。连续选中的句子当作一整段处理，中间的空隙也一起剪 */
function setCutSel(cut) {
  const idx = [...state.sel].sort((a, b) => a - b);
  if (!idx.length) return toast("先在下面的文稿里点选句子");
  snapshot();
  let cuts = state.edit.cuts;
  for (let k = 0; k < idx.length;) {
    let j = k;
    while (j + 1 < idx.length && idx[j + 1] === idx[j] + 1) j++;
    let [a, b] = runRange(idx[k], idx[j]);
    if (cut) [a, b] = bridgeNeighbors(idx[k], idx[j], a, b);
    cuts = cut ? [...cuts, [a, b]] : subtractRange(cuts, a, b);
    k = j + 1;
  }
  state.edit.cuts = mergeRanges(cuts);
  afterEdit();
}
/** 前一句 / 后一句已经剪掉时，把它们之间的空白也剪掉，免得两刀之间留一小段没人说话的画面。
 *  空白长于“空镜”阈值的不动（可能是想留的画面），需要的话用“按时间剪”手动剪。 */
function bridgeNeighbors(first, last, a, b) {
  const lim = state.edit.pause.max > 0 ? state.edit.pause.max : Infinity;
  const prev = state.cues[first - 1], next = state.cues[last + 1];
  if (prev && isCueCut(prev) && a - prev.end <= lim) a = Math.min(a, prev.end);
  if (next && isCueCut(next) && next.start - b <= lim) b = Math.max(b, next.start);
  return [a, b];
}
function toggleCutSel() {
  if (!state.sel.size) return;
  const allCut = [...state.sel].every((i) => isCueCut(state.cues[i]));
  setCutSel(!allCut);
}
function togglePause(key, on) {
  snapshot();
  state.edit.pause.override[key] = on;
  afterEdit();
}
function afterEdit() {
  recomputeEdit();
  $$(".cue").forEach((el) => el.classList.toggle("cut", isCueCut(state.cues[+el.dataset.idx])));
  renderEditViews();
  scheduleSave();
}

/** 播放时跳过剪掉的区间(预览剪辑后的效果) */
function skipRemoved() {
  if (video.paused) return;
  const t = video.currentTime;
  const pv = state.preview;
  if (pv && t > pv[1] + 3) state.preview = null;
  const list = $("#skipCuts").checked ? state.removed : [];
  const r = (state.preview ? [...list, state.preview] : list).find(([a, b]) => t >= a - 0.02 && t < b - 0.03);
  if (r) video.currentTime = Math.min(r[1], video.duration || r[1]);
}

// 主循环用 requestAnimationFrame(每帧检查)；页面在后台时 rAF 会暂停，timeupdate 兜底
video.addEventListener("timeupdate", skipRemoved);
video.addEventListener("pause", () => { state.preview = null; });

function fillPauseForm() {
  const P = state.edit.pause;
  $("#pMin").value = P.min;
  $("#pKeep").value = P.keep;
  $("#pMax").value = P.max;
}
for (const [id, key, lo, hi] of [["pMin", "min", 0.2, 5], ["pKeep", "keep", 0, 2], ["pMax", "max", 0, 120]]) {
  $("#" + id).addEventListener("change", (e) => {
    const v = parseFloat(e.target.value);
    if (!(v >= lo && v <= hi)) { e.target.value = state.edit.pause[key]; return toast(`请输入 ${lo} ~ ${hi}`, true); }
    snapshot();
    state.edit.pause[key] = v;
    afterEdit();
  });
}
$("#btnPause").onclick = () => {
  if (!state.words.length) return toast("先在“字幕”页生成字幕，才知道哪里在说话", true);
  snapshot();
  state.edit.pause.on = !state.edit.pause.on;
  afterEdit();
  if (state.edit.pause.on) $("#skipCuts").checked = true;
};
$("#btnCut").onclick = () => setCutSel(true);
$("#btnUncut").onclick = () => setCutSel(false);
$("#btnRestoreAll").onclick = () => {
  snapshot();
  state.edit = { cuts: [], pause: { ...state.edit.pause, on: false, override: {} } };
  clearRange();
  afterEdit();
  toast("已全部恢复（Ctrl+Z 可撤销）");
};

// ---------------------------------------------------------------------------
// 按时间剪：手动设开头/结尾（I / O 键，或在进度条下方的细条上拖），剪掉任意一段
// 和按文字剪共用 edit.cuts，所以“剪掉的片段”列表里两种都有，都能单独恢复
// ---------------------------------------------------------------------------
function rangeReady() { return state.range.a !== null && state.range.b !== null; }
function clearRange() {
  if (state.range.a === null && state.range.b === null) return;
  state.range = { a: null, b: null };
  renderRange();
}
function setRange(a, b) {
  state.range = { a, b };
  if (state.sel.size) { state.sel.clear(); updateSelClasses(); }
  renderRange();
}
function setRangeEnd(which) {
  if (!state.project) return;
  const t = video.currentTime;
  let { a, b } = state.range;
  if (which === "a") { a = t; if (b !== null && b <= a) b = null; }
  else { b = t; if (a !== null && a >= b) a = null; }
  setRange(a, b);
  if (!clipVisible()) toast(which === "a" ? `开头 ${fmtTime(t)}` : `结尾 ${fmtTime(t)}`);
}
/** 选区已经整段剪掉了吗（是的话 Delete = 恢复） */
function rangeIsCut() {
  const { a, b } = state.range;
  return overlapLen(state.cutsMerged, a, b) >= (b - a) - 0.01;
}
function toggleRangeCut() {
  if (!rangeReady()) return toast("先设好开头和结尾（I / O 键，或在进度条下方拖一段）", true);
  const { a, b } = state.range;
  if (b - a < 0.04) return toast("选区太短了", true);
  snapshot();
  const restore = rangeIsCut();
  state.edit.cuts = restore ? mergeRanges(subtractRange(state.edit.cuts, a, b)) : mergeRanges([...state.edit.cuts, [a, b]]);
  state.range = { a: null, b: null };
  afterEdit();
  if (!restore) { $("#skipCuts").checked = true; video.currentTime = Math.max(0, a - 0.01); }
  toast(restore ? `已恢复 ${(b - a).toFixed(1)} 秒` : `已剪掉 ${(b - a).toFixed(1)} 秒（Ctrl+Z 撤销）`);
}

function renderRange() {
  if (!state.project) return;
  const dur = state.project.meta.duration, { a, b } = state.range;
  const mark = $("#rangeMark");
  mark.classList.toggle("hidden", a === null && b === null);
  if (a !== null || b !== null) {
    const x = a ?? b, y = b ?? a;
    mark.style.left = (x / dur * 100).toFixed(3) + "%";
    mark.style.width = ((y - x) / dur * 100).toFixed(3) + "%";
    mark.classList.toggle("open-end", b === null);
    mark.classList.toggle("open-start", a === null);
  }
  const info = $("#rangeInfo");
  const ready = rangeReady();
  if (ready) {
    const cut = rangeIsCut();
    info.innerHTML = `选区 <b>${fmtTime(a)} → ${fmtTime(b)}</b>（${(b - a).toFixed(2)} 秒）` +
      (cut ? " · 已剪掉，按 Delete 恢复" : " · 按 Delete 剪掉");
    $("#btnRangeCut").textContent = cut ? "恢复这段" : "剪掉这段";
  } else {
    info.textContent = a !== null ? `开头 ${fmtTime(a)}，再播放到结尾按 O` :
      b !== null ? `结尾 ${fmtTime(b)}，再找到开头按 I` : "还没有选区";
    $("#btnRangeCut").textContent = "剪掉这段";
  }
  $("#btnRangeCut").disabled = !ready;
  $("#btnRangePlay").disabled = !ready;
  $$(".seg").forEach((el) => el.classList.toggle("sel", ready &&
    Math.abs(+el.dataset.a - a) < 1e-3 && Math.abs(+el.dataset.b - b) < 1e-3));
}

/** “剪掉的片段”列表（按文字剪 + 按时间剪；去停顿的在文稿标记里管理） */
function renderSegs() {
  const segs = state.cutsMerged;
  $("#segBox").classList.toggle("hidden", !segs.length);
  $("#segSum").textContent = `剪掉的片段（${segs.length} 段，不含停顿）`;
  const list = $("#segList");
  list.replaceChildren(...segs.map(([a, b]) => {
    const row = document.createElement("div");
    row.className = "seg";
    row.dataset.a = a; row.dataset.b = b;
    row.innerHTML = `<span>${fmtTime(a)} → ${fmtTime(b)}</span><span class="len">${(b - a).toFixed(1)} 秒</span><button class="btn ghost">恢复</button>`;
    row.onclick = () => { setRange(a, b); video.currentTime = a; };
    row.querySelector("button").onclick = (e) => {
      e.stopPropagation();
      snapshot();
      state.edit.cuts = mergeRanges(subtractRange(state.edit.cuts, a, b));
      clearRange();
      afterEdit();
      toast(`已恢复 ${(b - a).toFixed(1)} 秒`);
    };
    return row;
  }));
}

// 进度条下方的细条：按住拖动 = 选区间；单击红条 = 选中那段已剪的片段；单击空白 = 跳转
(() => {
  const strip = $("#cutStrip");
  let start = null, startX = 0;
  const timeAt = (x) => {
    const r = strip.getBoundingClientRect(), dur = state.project.meta.duration;
    return Math.min(dur, Math.max(0, (x - r.left) / r.width * dur));
  };
  strip.addEventListener("mousedown", (e) => {
    if (!state.project || e.button !== 0) return;
    e.preventDefault();
    start = timeAt(e.clientX); startX = e.clientX;
    const move = (ev) => {
      if (Math.abs(ev.clientX - startX) < 3) return;
      const t = timeAt(ev.clientX);
      setRange(Math.min(start, t), Math.max(start, t));
      video.currentTime = t;
    };
    const up = (ev) => {
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      if (Math.abs(ev.clientX - startX) >= 3) {
        if (!clipVisible()) $('.tab[data-tab="clip"]').click();
        return;
      }
      const seg = state.cutsMerged.find(([a, b]) => start >= a && start <= b);
      if (seg) { setRange(seg[0], seg[1]); video.currentTime = seg[0]; if (!clipVisible()) $('.tab[data-tab="clip"]').click(); }
      else {
        video.currentTime = start;
        if (state.removed.some(([a, b]) => start >= a && start <= b)) toast("这段是去停顿剪掉的，点文稿里的停顿标记可以单独恢复");
      }
    };
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });
})();

// 说明文字默认收起：鼠标放在 i 上看提示，点一下展开 / 收起
$$(".tip").forEach((b) => {
  const note = $("#" + b.dataset.note);
  b.title = note.textContent + "\n（点击展开）";
  b.onclick = () => b.classList.toggle("on", !note.classList.toggle("hidden"));
});
$("#btnIn").onclick = () => setRangeEnd("a");
$("#btnOut").onclick = () => setRangeEnd("b");
$("#btnRangeCut").onclick = toggleRangeCut;
$("#btnRangePlay").onclick = () => {
  if (!rangeReady()) return;
  const { a, b } = state.range;
  // 还没剪的选区：试听时临时跳过它，听剪掉之后接得顺不顺
  state.preview = rangeIsCut() ? null : [a, b];
  video.currentTime = Math.max(0, a - 2);
  video.play();
};

// ---------------------------------------------------------------------------
// 样式面板
// ---------------------------------------------------------------------------
// 表单控件 ↔ style 字段的换算（style 里存的是相对比例，与 subtitle.py 一致）
const styleFields = {
  stSize: { get: (s) => Math.round(s.font_size * 1080), set: (s, v) => (s.font_size = v / 1080), fmt: (v) => v + "px" },
  stOutline: { get: (s) => Math.round(s.outline * 100), set: (s, v) => (s.outline = v / 100), fmt: (v) => v + "%" },
  stShadow: { get: (s) => Math.round((s.shadow || 0) * 100), set: (s, v) => (s.shadow = v / 100), fmt: (v) => v + "%" },
  stMargin: { get: (s) => Math.round(s.margin_bottom * 100), set: (s, v) => (s.margin_bottom = v / 100), fmt: (v) => v + "%" },
  stBoxOpacity: {
    get: (s) => Math.round((1 - (s.box_alpha ?? 128) / 255) * 100),
    set: (s, v) => (s.box_alpha = Math.round(255 * (1 - v / 100))), fmt: (v) => v + "%",
  },
};

function fillStyleForm() {
  const st = state.style;
  $("#stPreset").innerHTML = '<option value="">（自定义）</option>' +
    Object.keys(state.meta.styles).map((n) => `<option>${n}</option>`).join("");
  $("#stFont").innerHTML = state.meta.fonts.map((f) => `<option value="${f.name}">${f.label}</option>`).join("");
  if (!state.meta.fonts.some((f) => f.name === st.font)) {
    $("#stFont").insertAdjacentHTML("beforeend", `<option value="${st.font}">${st.font}</option>`);
  }
  $("#stFont").value = st.font;
  $("#stBold").checked = !!st.bold;
  $("#stColor").value = st.color;
  $("#stOutlineColor").value = st.outline_color;
  $("#stBoxColor").value = st.box_color || "#000000";
  $("#stBox").checked = !!st.box;
  for (const [id, f] of Object.entries(styleFields)) {
    const inp = $("#" + id);
    inp.value = f.get(st);
    inp.nextElementSibling.textContent = f.fmt(inp.value);
  }
  syncBoxRows();
}
function syncBoxRows() {
  const on = $("#stBox").checked;
  $$(".box-on").forEach((e) => e.classList.toggle("hidden", !on));
  $$(".box-off").forEach((e) => e.classList.toggle("hidden", on));
  $("#lblOutline").textContent = on ? "底框内边距" : "描边粗细";
}
function styleChanged() {
  $("#stPreset").value = "";
  scheduleSave();
}
for (const [id, f] of Object.entries(styleFields)) {
  const inp = $("#" + id);
  inp.addEventListener("input", () => {
    f.set(state.style, +inp.value);
    inp.nextElementSibling.textContent = f.fmt(inp.value);
    styleChanged();
  });
}
$("#stFont").onchange = (e) => { state.style.font = e.target.value; styleChanged(); };
$("#stBold").onchange = (e) => { state.style.bold = e.target.checked; styleChanged(); };
$("#stColor").oninput = (e) => { state.style.color = e.target.value; styleChanged(); };
$("#stOutlineColor").oninput = (e) => { state.style.outline_color = e.target.value; styleChanged(); };
$("#stBoxColor").oninput = (e) => { state.style.box_color = e.target.value; styleChanged(); };
$("#stBox").onchange = (e) => {
  state.style.box = e.target.checked;
  if (state.style.box && state.style.box_alpha === undefined) state.style.box_alpha = 96;
  syncBoxRows();
  styleChanged();
};
$("#stPreset").onchange = (e) => {
  const p = state.meta.styles[e.target.value];
  if (!p) return;
  state.style = { ...p };
  delete state.style["说明"];
  fillStyleForm();
  $("#stPreset").value = e.target.value;
  scheduleSave();
};
$("#btnSavePreset").onclick = async () => {
  const name = prompt("预设名称：");
  if (!name) return;
  await api(`/api/styles/${encodeURIComponent(name)}`, { method: "PUT", json: state.style });
  state.meta = await api("/api/meta");
  fillStyleForm();
  $("#stPreset").value = name;
  toast("已保存预设");
};

// ---------------------------------------------------------------------------
// 精确预览：后端用 FFmpeg 渲染当前帧
// ---------------------------------------------------------------------------
$("#btnExact").onclick = async () => {
  video.pause();
  const m = $("#exactModal"), img = $("#exactImg");
  m.classList.remove("hidden");
  $("#exactSpin").classList.remove("hidden");
  img.removeAttribute("src");
  try {
    const blob = await api(`/api/projects/${state.project.id}/frame`, {
      json: { t: video.currentTime, cues: state.cues, style: state.style },
    });
    img.src = URL.createObjectURL(blob);
  } catch (e) {
    toast(e.message, true);
    m.classList.add("hidden");
  } finally {
    $("#exactSpin").classList.add("hidden");
  }
};

// ---------------------------------------------------------------------------
// 导出
// ---------------------------------------------------------------------------
$("#btnSrt").addEventListener("click", async (e) => {
  e.preventDefault();
  await saveNow();
  location.href = `/api/projects/${state.project.id}/srt`;
});
$("#btnSrtSource").addEventListener("click", async (e) => {
  e.preventDefault();
  await saveNow();
  location.href = `/api/projects/${state.project.id}/srt?timeline=source`;
});
$("#btnExport").onclick = async () => {
  const burn = $("#expBurn").checked;
  if (burn && !state.cues.length) return toast("还没有字幕，取消勾选“烧录字幕”可以只导出剪辑", true);
  if (!burn && !state.removed.length) return toast("没有剪辑也不烧录字幕，不需要导出", true);
  const btn = $("#btnExport");
  btn.disabled = true;
  $("#expDone").classList.add("hidden");
  try {
    await saveNow();
    const mode = $('input[name="mode"]:checked').value;
    const job = await api(`/api/projects/${state.project.id}/export`, { json: { mode, burn } });
    const done = await watchJob(job.id, $("#expJob"));
    $("#expDone").classList.remove("hidden");
    $("#btnDownload").href = `/api/projects/${state.project.id}/output?v=${Date.now()}`;
    toast(done.message);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
};
$("#btnReveal").onclick = () => api(`/api/projects/${state.project.id}/reveal`, { method: "POST" });

// ---------------------------------------------------------------------------
// 标签页、弹窗、热词
// ---------------------------------------------------------------------------
$$(".tab").forEach((t) => (t.onclick = () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
  $$(".panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== t.dataset.tab));
  if (t.dataset.tab === "clip") renderClip();
}));
$$("[data-close]").forEach((b) => (b.onclick = () => b.closest(".modal").classList.add("hidden")));
$$(".modal").forEach((m) => m.addEventListener("click", (e) => { if (e.target === m) m.classList.add("hidden"); }));

$("#btnHotwords").onclick = async () => {
  const d = await api("/api/hotwords");
  $("#hotText").value = d.hotwords;
  $("#corrText").value = d.corrections;
  $("#hotModal").classList.remove("hidden");
};
$("#btnHotSave").onclick = async () => {
  await api("/api/hotwords", { method: "PUT", json: { hotwords: $("#hotText").value, corrections: $("#corrText").value } });
  $("#hotModal").classList.add("hidden");
  toast("已保存");
};
$("#goHome").onclick = async () => { if (state.project) await saveNow(); showHome(); };

async function refreshModel() {
  const m = await api("/api/meta");
  state.meta = m;
  const pill = $("#modelPill");
  const txt = { idle: "模型：未加载", loading: "模型：加载中…", ready: "模型：就绪", error: "模型：加载失败" };
  pill.textContent = txt[m.model] || m.model;
  pill.className = "pill " + (m.model === "ready" ? "ready" : m.model === "loading" ? "loading" : "");
  return m;
}

window.addEventListener("beforeunload", () => {
  // 关闭页面前把还没保存的修改发出去(keepalive 保证请求不被中断)
  if (!state.project || !state.saveTimer) return;
  fetch(`/api/projects/${state.project.id}`, {
    method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" },
    body: JSON.stringify(savePayload()),
  });
});

// ---------------------------------------------------------------------------
// 启动
// ---------------------------------------------------------------------------
(async function init() {
  await refreshModel();
  const poll = setInterval(async () => {
    const m = await refreshModel();
    if (m.model === "ready" || m.model === "error") clearInterval(poll);
  }, 3000);
  const pid = location.hash.slice(1);
  if (pid) {
    try { await openProject(pid); } catch { showHome(); }
  } else {
    showHome();
  }
  requestAnimationFrame(loop);
})();
