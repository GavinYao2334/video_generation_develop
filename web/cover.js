// ---------------------------------------------------------------------------
// Cover maker (the 封面 / Cover tab): a cover from a video frame, with text and pictures on it, in 16:9 and 4:3.
//
// While the tab is open the stage shows the cover instead of the video; the timeline under it still moves the
// playhead, and a small live picture in the panel shows the frame there, so a frame is picked as usual and then made
// the background (or added as a picture). The cover is drawn on a canvas in export pixels (1920×1080 or 1440×1080,
// the same height), so the preview is exactly the file that is exported.
//
// The design (api_cover.py keeps it as cover.json): the background frame, then layers bottom to top: text (styled like
// subtitles: font, size, colour, outline or box, shadow) and pictures. Each ratio has its own layout (background,
// layers, sizes, styles, fill): the shown ratio's is the doc's own bg / layers / fill, the other's waits in
// doc.layouts. The first time a ratio is shown it starts as a copy of the other (positions moved to the same offset from
// the centre, pulled back inside); after that the two are changed separately. Each export notes which layout it was
// made from (doc.exported), so publishing can tell a cover that changed after it was exported. Undo / redo
// (history.js) cover the design.
// ---------------------------------------------------------------------------
const CV_SIZE = { "16:9": [1920, 1080], "4:3": [1440, 1080] };
const CV_KEY = { "16:9": "16x9", "4:3": "4x3" };
const CV = {
  pid: null, doc: null, ratio: "16:9", sel: null,  // sel: a layer id, "bg" or null
  imgs: new Map(),                                 // file name -> Image
  on: false, k: 1, drag: null, guide: null, dirty: false, saveTimer: 0, raf: 0,
  fonts: null, fontReady: new Set(), tpls: null,      // tpls: text templates by name (cover_styles.json)
};
const cvCanvas = $("#cvCanvas"), cvCtx = cvCanvas.getContext("2d");
const cvMeasure = document.createElement("canvas").getContext("2d");
let cvScratch = null;   // for shadows: drawn opaque here, then see-through onto the cover

function cvNewDoc() {
  return { v: 1, ratio: "16:9", fmt: "jpg", fill: "blur", fill_color: "#000000", bg: null, layers: [] };
}
function cvNewText() {
  const [W, H] = CV_SIZE[CV.ratio];
  return {
    id: cvId(), type: "text", text: tr("cover.defaultText"), font: "Microsoft YaHei", size: 150, bold: true,
    color: "#ffffff", outline: 0.12, outline_color: "#000000", shadow: 0.04, shadow_color: "#000000",
    box: false, box_color: "#000000", box_alpha: 64, spacing: 0, line: 1.15, align: "center",
    at: { [CV.ratio]: { x: W / 2, y: H * 0.75 } },
    ...cvTplNew(),
  };
}
function cvId() { return "l" + Math.random().toString(36).slice(2, 9); }
function cvFile(name) { return `/api/projects/${CV.pid}/cover/file/${encodeURIComponent(name)}`; }
function cvLayer(id) { return id === "bg" ? CV.doc.bg : CV.doc.layers.find((l) => l.id === id); }

// ---------------------------------------------------------------------------
// One layout per ratio
// ---------------------------------------------------------------------------
const CV_LAYOUT = ["fill", "fill_color", "bg", "layers"];
/** Show another ratio: the shown layout goes to doc.layouts, the other comes out (or starts as a copy) */
function cvSwap(r) {
  const d = CV.doc;
  if (r === CV.ratio || !(r in CV_SIZE)) return;
  d.layouts = d.layouts || {};
  d.layouts[CV.ratio] = Object.fromEntries(CV_LAYOUT.map((k) => [k, d[k]]));
  const next = d.layouts[r] || JSON.parse(JSON.stringify(d.layouts[CV.ratio]));
  delete d.layouts[r];
  for (const k of CV_LAYOUT) d[k] = next[k];
  CV.ratio = d.ratio = r;
  cvFillPositions();   // a new copy: positions from the other ratio
}
/** A ratio's layout without showing it (a ratio not shown yet would start as a copy of the shown one) */
function cvLayoutOf(r) {
  const d = CV.doc;
  return r === CV.ratio || !(d.layouts && d.layouts[r]) ? d : d.layouts[r];
}
/** A short fingerprint of a ratio's layout, to tell whether its export is still the current cover */
function cvSig(r) {
  const L = cvLayoutOf(r), s = JSON.stringify([r, CV.doc.fmt || "jpg", ...CV_LAYOUT.map((k) => L[k] ?? null)]);
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return (h >>> 0).toString(16) + ":" + s.length;
}

// ---------------------------------------------------------------------------
// Open / save
// ---------------------------------------------------------------------------
/** The tab was opened (on) or left: swap the stage between the video and the cover */
async function coverShow(on) {
  CV.on = on;
  $("#stage").classList.toggle("cover-on", on);
  if (!on) { coverFlush(); return; }
  video.pause();
  await cvLoad();
  cvLive();
  cvPanel();
  cvDraw();
}
/** Another project was opened: its cover is loaded when the tab is shown */
function coverReset() {
  coverFlush();
  Object.assign(CV, { pid: null, doc: null, sel: null });
  CV.imgs.clear();
  if (CV.on) coverShow(true);
}
/** Load the project's cover once (the tab and the tool bar button may both ask at the same moment: one request) */
function cvLoad() {
  if (!state.project || CV.pid === state.project.id) return Promise.resolve();
  const pid = state.project.id;
  if (CV.loading && CV.loading.pid === pid) return CV.loading;
  const job = (async () => {
    const [d] = await Promise.all([api(`/api/projects/${pid}/cover`), cvLoadFonts(), cvLoadTpls()]);
    if (!state.project || state.project.id !== pid) return;
    CV.pid = pid;
    CV.doc = d.cover || cvNewDoc();
    CV.ratio = CV.doc.ratio = CV.doc.ratio in CV_SIZE ? CV.doc.ratio : "16:9";
    if (CV.doc.layouts) delete CV.doc.layouts[CV.ratio];   // the shown ratio's layout is the doc's own
    CV.sel = null;
  })().finally(() => { if (CV.loading === job) CV.loading = null; });
  job.pid = pid;
  CV.loading = job;
  return job;
}
function cvSave() {
  CV.dirty = true;
  clearTimeout(CV.saveTimer);
  CV.saveTimer = setTimeout(coverFlush, 500);
}
function coverFlush(keepalive = false) {
  clearTimeout(CV.saveTimer);
  if (!CV.dirty || !CV.pid || !CV.doc) return;
  CV.dirty = false;
  CV.doc.ratio = CV.ratio;
  return fetch(`/api/projects/${CV.pid}/cover`, {
    method: "PUT", body: JSON.stringify(CV.doc), keepalive, headers: { "Content-Type": "application/json", "X-Lang": LANG },
  }).catch(() => { CV.dirty = true; });
}
window.addEventListener("pagehide", () => coverFlush(true));

/** Before a change: an undo step (history.js). label: what the history list calls it (an i18n key, with args).
 *  Changes with the same key within a moment (typing, dragging a slider) are one step. */
function cvSnap(label = "hist.cover", key = "", args = null) {
  histPush("cover", label, { key: key && "cv:" + key, args });
}
function cvChanged() { cvSave(); cvDraw(); }
/** Undo / redo put a design back (history.js), also while another tab is open */
function cvRestore(str) {
  CV.doc = JSON.parse(str);
  CV.ratio = CV.doc.ratio in CV_SIZE ? CV.doc.ratio : CV.ratio;   // the doc's own layout is that ratio's
  if (CV.sel && !cvLayer(CV.sel)) CV.sel = null;
  cvSave();
  if (!CV.on) return;
  cvPanel();
  cvDraw();
}
/** A layer as the history list names it */
function cvName(o) { return o.type === "text" ? histShort(o.text, 10) : tr("cover.layerImage"); }

// ---------------------------------------------------------------------------
// Fonts: Windows fonts and the app's fonts/ folder (studio/fonts.py); the folder's fonts are loaded by the page
// ---------------------------------------------------------------------------
async function cvLoadFonts() {
  if (CV.fonts) return;
  const d = await api("/api/fonts");
  CV.fonts = d.fonts;
  CV.fontDir = d.dir;
  const own = d.fonts.filter((f) => f.file);
  if (own.length) {
    const css = own.map((f) => `@font-face { font-family: "${f.name}"; src: url("/api/fonts/file/${encodeURIComponent(f.file)}"); font-display: block; }`);
    const st = document.createElement("style");
    st.textContent = css.join("\n");
    document.head.appendChild(st);
  }
  const opt = (f) => `<option value="${esc(f.name)}" style="font-family:'${esc(f.name)}'">${esc(LANG === "zh" ? f.label : f.name)}</option>`;
  const group = (key, list) => (list.length ? `<optgroup label="${esc(tr(key))}">${list.map(opt).join("")}</optgroup>` : "");
  $("#cvFont").innerHTML = group("cover.fontsOwn", own) + group("cover.fontsCjk", d.fonts.filter((f) => f.cjk && !f.file)) +
    group("cover.fontsOther", d.fonts.filter((f) => !f.cjk && !f.file));
  $("#cvFontNote").textContent = tr("cover.fontsNote", { dir: d.dir });
}
/** Draws use a font only once it's loaded; then the size factor (app.js fontScale) is measured again */
function cvWantFont(ly) {
  const key = (ly.bold ? "700 " : "400 ") + ly.font;
  if (CV.fontReady.has(key)) return;
  CV.fontReady.add(key);
  document.fonts.load(`${key.split(" ")[0]} 60px "${ly.font}"`, ly.text || "字").then(() => {
    delete fontScaleCache[ly.font + ly.bold];
    delete fontScaleCache[ly.font + !!ly.bold];
    cvDraw();
  });
}

// ---------------------------------------------------------------------------
// Geometry
// ---------------------------------------------------------------------------
function cvPos(o) { const [W, H] = CV_SIZE[CV.ratio]; return (o.at && o.at[CV.ratio]) || { x: W / 2, y: H / 2 }; }
/** Positions for the shown ratio that aren't set yet: from the other ratio, same offset from the centre, kept inside */
function cvFillPositions() {
  const r = CV.ratio, [W] = CV_SIZE[r];
  for (const o of [CV.doc.bg, ...CV.doc.layers]) {
    if (!o || (o.at && o.at[r])) continue;
    o.at = o.at || {};
    const from = Object.keys(o.at).find((k) => k in CV_SIZE);
    o.at[r] = from ? { x: o.at[from].x + (W - CV_SIZE[from][0]) / 2, y: o.at[from].y } : { ...cvPos(o) };
    if (o !== CV.doc.bg) cvKeepIn(o);
  }
}
function cvKeepIn(o) {
  const [W, H] = CV_SIZE[CV.ratio], b = cvBox(o), p = o.at[CV.ratio];
  if (b.w <= W) p.x = Math.min(W - b.w / 2, Math.max(b.w / 2, p.x));
  if (b.h <= H) p.y = Math.min(H - b.h / 2, Math.max(b.h / 2, p.y));
}
/** A thing's box around its centre: {x, y, w, h} in cover pixels (text: with its outline or box edge) */
function cvBox(o) {
  const p = cvPos(o);
  if (o === CV.doc.bg) return { x: p.x, y: p.y, w: o.w * o.scale, h: o.h * o.scale };
  if (o.type === "image") return { x: p.x, y: p.y, w: o.w * o.scale, h: o.h * o.scale };
  const m = cvTextMetrics(o, cvMeasure), pad = Math.round(o.size * (o.outline || 0));
  return { x: p.x, y: p.y, w: m.w + 2 * pad, h: m.h + 2 * pad };
}
function cvFontCss(ly) { return `${ly.bold ? 700 : 400} ${ly.size * fontScale(ly.font, ly.bold)}px "${ly.font}"`; }
/** Text lines and their widths. As in subtitles, the size is the height of a line's glyph box (fontScale), so the
 *  same number gives the same size; lines are size × line spacing apart. */
function cvTextMetrics(ly, ctx) {
  ctx.font = cvFontCss(ly);
  ctx.letterSpacing = (ly.spacing || 0) + "px";
  const m0 = ctx.measureText("国Ag");
  const lines = String(ly.text || "").split("\n").map((t) => ({ t, w: ctx.measureText(t).width }));
  const lh = ly.size * (ly.line || 1.15);
  return { lines, lh, asc: m0.fontBoundingBoxAscent, w: Math.max(1, ...lines.map((l) => l.w)), h: ly.size + lh * (lines.length - 1) };
}
function cvFitScale(o, frac = 1) {   // background: 100% = as tall as the cover
  return (CV_SIZE[CV.ratio][1] / o.h) * frac;
}

// ---------------------------------------------------------------------------
// Drawing (cover pixels; the screen canvas is scaled by k)
// ---------------------------------------------------------------------------
function cvImg(name) {
  if (!name) return null;
  let im = CV.imgs.get(name);
  if (!im) {
    im = new Image();
    im.onload = () => cvDraw();
    im.src = cvFile(name);
    CV.imgs.set(name, im);
  }
  return im.complete && im.naturalWidth ? im : null;
}
function cvPaint(ctx, W, H) {
  const d = CV.doc, bg = d.bg, img = bg && cvImg(bg.src);
  ctx.fillStyle = d.fill_color || "#000000";
  ctx.fillRect(0, 0, W, H);
  if (img) {
    if (d.fill !== "color") {   // the same frame, blurred and a little darker, fills the space around it
      const s = Math.max(W / bg.w, H / bg.h) * 1.1, t = ctx.getTransform().a;
      ctx.save();
      ctx.filter = `blur(${Math.round((W / 48) * t)}px) brightness(0.78)`;
      ctx.drawImage(img, W / 2 - (bg.w * s) / 2, H / 2 - (bg.h * s) / 2, bg.w * s, bg.h * s);
      ctx.restore();
    }
    const b = cvBox(bg);
    ctx.drawImage(img, b.x - b.w / 2, b.y - b.h / 2, b.w, b.h);
  }
  for (const ly of d.layers) {
    if (ly.type === "image") {
      const im = cvImg(ly.src);
      if (!im) continue;
      const b = cvBox(ly);
      ctx.save();
      ctx.globalAlpha = ly.opacity ?? 1;
      ctx.drawImage(im, b.x - b.w / 2, b.y - b.h / 2, b.w, b.h);
      ctx.restore();
    } else cvPaintText(ctx, ly);
  }
}
function cvPaintText(ctx, ly) {
  cvWantFont(ly);
  const m = cvTextMetrics(ly, ctx), { x, y } = cvPos(ly), fs = ly.size;
  const ol = Math.round(fs * (ly.outline || 0)), sh = Math.round(fs * (ly.shadow || 0));
  const left = x - m.w / 2, top = y - m.h / 2;
  const rows = m.lines.map((l, i) => ({
    t: l.t, w: l.w, top: top + i * m.lh,
    x: ly.align === "left" ? left : ly.align === "right" ? left + m.w - l.w : x - l.w / 2,
  }));
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  const glyphs = (c, dx, dy, colOutline, colFill) => {
    c.font = cvFontCss(ly);
    c.letterSpacing = (ly.spacing || 0) + "px";
    c.lineJoin = "round";
    for (const r of rows) {
      if (!r.t) continue;
      if (ol > 0 && colOutline) { c.lineWidth = ol * 2; c.strokeStyle = colOutline; c.strokeText(r.t, r.x + dx, r.top + m.asc + dy); }
      c.fillStyle = colFill;
      c.fillText(r.t, r.x + dx, r.top + m.asc + dy);
    }
  };
  if (ly.box) {   // a box behind each line, the outline width as its padding (as in subtitles)
    ctx.fillStyle = hexToRgba(ly.box_color || "#000000", ly.box_alpha ?? 64);
    for (const r of rows) if (r.t) ctx.fillRect(r.x - ol, r.top - ol, r.w + 2 * ol, fs + 2 * ol);
    glyphs(ctx, 0, 0, null, ly.color);
    return;
  }
  if (sh > 0) {   // shadow: text and outline in one colour, moved down-right, then laid on see-through (as libass)
    const c = ctx.canvas;
    if (!cvScratch || cvScratch.canvas.width !== c.width || cvScratch.canvas.height !== c.height) {
      const s = document.createElement("canvas");
      s.width = c.width; s.height = c.height;
      cvScratch = s.getContext("2d");
    }
    cvScratch.setTransform(1, 0, 0, 1, 0, 0);
    cvScratch.clearRect(0, 0, c.width, c.height);
    cvScratch.setTransform(ctx.getTransform());
    const col = ly.shadow_color || "#000000";
    glyphs(cvScratch, sh, sh, col, col);
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 0.61;
    ctx.drawImage(cvScratch.canvas, 0, 0);
    ctx.restore();
  }
  glyphs(ctx, 0, 0, ly.outline_color, ly.color);
}

/** Redraw the screen canvas on the next frame: fit the stage, then the cover, then the selection and guides */
function cvDraw() {
  if (!CV.on || CV.raf) return;
  CV.raf = requestAnimationFrame(() => {
    CV.raf = 0;
    if (!CV.on || !CV.doc) return;
    cvFillPositions();
    const st = $("#coverStage"), [W, H] = CV_SIZE[CV.ratio];
    const aw = st.clientWidth - 32, ah = st.clientHeight - 32;
    const k = Math.max(0.05, Math.min(aw / W, ah / H)), dpr = window.devicePixelRatio || 1;
    CV.k = k;
    cvCanvas.style.width = Math.round(W * k) + "px";
    cvCanvas.style.height = Math.round(H * k) + "px";
    cvCanvas.width = Math.round(W * k * dpr);
    cvCanvas.height = Math.round(H * k * dpr);
    cvCtx.setTransform(k * dpr, 0, 0, k * dpr, 0, 0);
    cvPaint(cvCtx, W, H);
    // Selection: dashed box and the four corner handles; centre guides while snapping
    const px = 1 / k;
    const sel = CV.sel && cvLayer(CV.sel);
    if (sel) {
      const b = cvBox(sel);
      cvCtx.save();
      cvCtx.lineWidth = 1.5 * px;
      cvCtx.strokeStyle = "#4c8dff";
      cvCtx.setLineDash([6 * px, 4 * px]);
      cvCtx.strokeRect(b.x - b.w / 2, b.y - b.h / 2, b.w, b.h);
      cvCtx.setLineDash([]);
      cvCtx.fillStyle = "#ffffff";
      for (const [cx, cy] of cvCorners(b)) {
        cvCtx.fillRect(cx - 5 * px, cy - 5 * px, 10 * px, 10 * px);
        cvCtx.strokeRect(cx - 5 * px, cy - 5 * px, 10 * px, 10 * px);
      }
      cvCtx.restore();
    }
    cvCutFloat(sel);
    if (CV.guide) {
      cvCtx.save();
      cvCtx.strokeStyle = "#ff4fa3";
      cvCtx.lineWidth = px;
      cvCtx.beginPath();
      if (CV.guide.x) { cvCtx.moveTo(W / 2, 0); cvCtx.lineTo(W / 2, H); }
      if (CV.guide.y) { cvCtx.moveTo(0, H / 2); cvCtx.lineTo(W, H / 2); }
      cvCtx.stroke();
      cvCtx.restore();
    }
    $("#cvEmpty").classList.toggle("hidden", !!(CV.doc.bg || CV.doc.layers.length));
    $("#cvSizeTag").textContent = `${W} × ${H}`;
  });
}
/** "Cut out" under the selected picture (or the background), on the cover itself, so it's there where the picture is:
 *  under it when there's room, else inside its lower edge; kept over the cover. Hidden while dragging. */
function cvCutFloat(sel) {
  const f = $("#cvCutFloat");
  const show = !!(sel && sel.src && (sel === CV.doc.bg || sel.type === "image") && !CV.drag);
  f.classList.toggle("hidden", !show);
  if (!show) return;
  const b = cvBox(sel), k = CV.k, c = cvCanvas;
  const cl = c.offsetLeft, ct = c.offsetTop, cw = c.offsetWidth, ch = c.offsetHeight;
  const fw = f.offsetWidth || 80, fh = f.offsetHeight || 28, stH = $("#coverStage").clientHeight;
  const bottom = ct + (b.y + b.h / 2) * k;
  let y;
  if (bottom > ct + ch) y = ct + ch - fh - 10;               // runs off the cover: inside the cover's lower edge
  else if (bottom + 10 + fh <= stH - 4) y = bottom + 10;      // under the picture
  else y = bottom - fh - 10;                                  // no room under it: inside its lower edge
  y = Math.max(ct + 6, y);
  const x = Math.min(cl + cw - fw / 2 - 6, Math.max(cl + fw / 2 + 6, cl + b.x * k));
  f.style.left = Math.round(x) + "px";
  f.style.top = Math.round(y) + "px";
}
function cvCorners(b) {
  return [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy]) => [b.x + (sx * b.w) / 2, b.y + (sy * b.h) / 2]);
}
new ResizeObserver(() => cvDraw()).observe($("#coverStage"));

// ---------------------------------------------------------------------------
// Mouse on the cover: click to select (topmost first, the background last), drag to move (snaps to the centre
// lines), drag a corner to resize around the centre (text: its size)
// ---------------------------------------------------------------------------
function cvAt(e) {
  const r = cvCanvas.getBoundingClientRect();
  return { x: (e.clientX - r.left) / CV.k, y: (e.clientY - r.top) / CV.k };
}
function cvHit(p) {
  const inBox = (o) => { const b = cvBox(o); return Math.abs(p.x - b.x) <= b.w / 2 && Math.abs(p.y - b.y) <= b.h / 2; };
  for (let i = CV.doc.layers.length - 1; i >= 0; i--) if (inBox(CV.doc.layers[i])) return CV.doc.layers[i].id;
  return CV.doc.bg && inBox(CV.doc.bg) ? "bg" : null;
}
cvCanvas.addEventListener("pointerdown", (e) => {
  if (!CV.doc || e.button !== 0) return;
  const p = cvAt(e), hs = 9 / CV.k;
  const cur = CV.sel && cvLayer(CV.sel);
  let mode = null;
  if (cur && cvCorners(cvBox(cur)).some(([cx, cy]) => Math.abs(p.x - cx) <= hs && Math.abs(p.y - cy) <= hs)) mode = "size";
  else {
    CV.sel = cvHit(p);
    cvPanel();
    if (CV.sel) mode = "move";
  }
  cvDraw();
  if (!mode) return;
  const o = cvLayer(CV.sel), b = cvBox(o), at = cvPos(o);
  CV.drag = { mode, o, p0: p, at0: { ...at }, d0: Math.hypot(p.x - b.x, p.y - b.y) || 1,
              size0: o.type === "text" ? o.size : o.scale, snap: false };
  cvCanvas.setPointerCapture(e.pointerId);
});
cvCanvas.addEventListener("pointermove", (e) => {
  const D = CV.drag;
  if (!CV.doc) return;
  if (!D) {   // the cursor says what a drag would do
    const cur = CV.sel && cvLayer(CV.sel), p = cvAt(e), hs = 9 / CV.k;
    const onCorner = cur && cvCorners(cvBox(cur)).some(([cx, cy]) => Math.abs(p.x - cx) <= hs && Math.abs(p.y - cy) <= hs);
    cvCanvas.style.cursor = onCorner ? "nwse-resize" : cvHit(p) ? "move" : "default";
    return;
  }
  const p = cvAt(e);
  if (!D.snap) {   // the first real move is one undo step
    if (Math.hypot(p.x - D.p0.x, p.y - D.p0.y) * CV.k < 2) return;
    cvSnap(D.mode === "size" ? "hist.cvSize" : "hist.cvMove", "", { s: cvName(D.o) });
    D.snap = true;
  }
  const [W, H] = CV_SIZE[CV.ratio], at = D.o.at[CV.ratio];
  if (D.mode === "move") {
    let x = D.at0.x + p.x - D.p0.x, y = D.at0.y + p.y - D.p0.y;
    const near = 8 / CV.k;
    CV.guide = { x: Math.abs(x - W / 2) < near, y: Math.abs(y - H / 2) < near };
    if (CV.guide.x) x = W / 2;
    if (CV.guide.y) y = H / 2;
    at.x = x; at.y = y;
  } else {
    const f = Math.max(0.02, Math.hypot(p.x - at.x, p.y - at.y) / D.d0);
    if (D.o.type === "text") D.o.size = Math.max(8, Math.round(D.size0 * f));
    else D.o.scale = Math.max(0.01, D.size0 * f);
    cvPanelValues();
  }
  cvDraw();
});
const cvDragEnd = () => {
  if (!CV.drag) return;
  if (CV.drag.snap) cvSave();
  CV.drag = null;
  CV.guide = null;
  cvDraw();
};
cvCanvas.addEventListener("pointerup", cvDragEnd);
cvCanvas.addEventListener("pointercancel", cvDragEnd);
cvCanvas.addEventListener("dblclick", () => {
  const o = CV.sel && cvLayer(CV.sel);
  if (o && o.type === "text") { $("#cvText").focus(); $("#cvText").select(); }
  else if (o && o.src) cutOpen(CV.sel);   // a picture, or the background: cut it out
});

// Pictures dragged in from the computer
const cvStage = $("#coverStage");
cvStage.addEventListener("dragover", (e) => {
  if (!CV.on || ![...e.dataTransfer.types].includes("Files")) return;
  e.preventDefault();
  cvStage.classList.add("drop");
});
cvStage.addEventListener("dragleave", () => cvStage.classList.remove("drop"));
cvStage.addEventListener("drop", (e) => {
  e.preventDefault();
  cvStage.classList.remove("drop");
  cvAddImages([...e.dataTransfer.files].filter((f) => f.type.startsWith("image/")));
});

// ---------------------------------------------------------------------------
// Adding things
// ---------------------------------------------------------------------------
/** The frame on screen as the background (replacing the old one: if it's the same size, its framing stays), or as a
 *  picture layer */
async function cvUseFrame(asLayer = false) {
  if (!state.project) return;
  if (!CV.doc) await cvLoad();
  video.pause();
  toast(tr("cover.loading"));
  const f = await api(`/api/projects/${state.project.id}/cover/frame?t=${stillTime().toFixed(4)}`, { method: "POST" });
  cvSnap(asLayer ? "hist.cvAddFrame" : "hist.cvBg", "", { t: fmtTime(f.t) });
  if (asLayer) {
    const ly = { id: cvId(), type: "image", src: f.name, w: f.w, h: f.h, scale: cvImageScale(f.w, f.h), opacity: 1, at: {} };
    ly.at[CV.ratio] = { x: CV_SIZE[CV.ratio][0] / 2, y: CV_SIZE[CV.ratio][1] / 2 };
    CV.doc.layers.push(ly);
    CV.sel = ly.id;
  } else {
    const old = CV.doc.bg;
    const same = old && old.w === f.w && old.h === f.h;
    CV.doc.bg = { src: f.name, t: f.t, w: f.w, h: f.h, scale: same ? old.scale : cvFitScale(f), at: same ? old.at : {} };
    CV.sel = null;
  }
  cvPanel();
  cvChanged();
  toast(tr(asLayer ? "cover.frameAdded" : "cover.frameSet", { t: fmtTime(f.t) }));
}
function cvImageScale(w, h) {
  const [W, H] = CV_SIZE[CV.ratio];
  return Math.min(1, (W * 0.5) / w, (H * 0.6) / h);
}
async function cvAddImages(files) {
  if (!files.length || !CV.doc) return;
  toast(tr("cover.uploading"));
  for (const file of files) {
    try {
      const f = await api(`/api/projects/${CV.pid}/cover/image`, { method: "POST", body: file });
      cvSnap("hist.cvAddImage");
      const ly = { id: cvId(), type: "image", src: f.name, w: f.w, h: f.h, scale: cvImageScale(f.w, f.h), opacity: 1, at: {} };
      ly.at[CV.ratio] = { x: CV_SIZE[CV.ratio][0] / 2, y: CV_SIZE[CV.ratio][1] / 2 };
      CV.doc.layers.push(ly);
      CV.sel = ly.id;
    } catch (err) {
      toast(`${file.name}: ${err.message}`, true);
    }
  }
  cvPanel();
  cvChanged();
}
function cvAddText() {
  cvSnap("hist.cvAddText");
  const ly = cvNewText();
  CV.doc.layers.push(ly);
  CV.sel = ly.id;
  cvPanel();
  cvChanged();
  $("#cvText").focus();
  $("#cvText").select();
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------
/** Layer list, and which property group shows */
function cvPanel() {
  if (!CV.doc) return;
  $$("#cvRatio button").forEach((b) => b.classList.toggle("on", b.dataset.r === CV.ratio));
  $$("#cvFill button").forEach((b) => b.classList.toggle("on", b.dataset.fill === (CV.doc.fill || "blur")));
  $$("#cvFmt button").forEach((b) => b.classList.toggle("on", b.dataset.fmt === (CV.doc.fmt || "jpg")));
  $("#cvFillColor").value = CV.doc.fill_color || "#000000";
  const bg = CV.doc.bg;
  $("#cvBgInfo").textContent = bg ? tr("cover.bgAt", { t: fmtTime(bg.t) }) : tr("cover.noBg");
  $$(".cv-bg-on").forEach((e) => e.classList.toggle("hidden", !bg));
  // Layers, top first
  const name = (l) => (l.type === "text" ? (String(l.text).split("\n")[0].trim().slice(0, 16) || tr("cover.layerText")) : tr("cover.layerImage"));
  const cutBtn = `<button class="btn icon small ghost" data-act="cutout" title="${esc(tr("cut.floatTip"))}"><svg class="ic"><use href="#i-cutout"/></svg></button>`;
  const rows = [...CV.doc.layers].reverse().map((l) => `<div class="cv-layer${l.id === CV.sel ? " on" : ""}" data-id="${l.id}">
      <span class="cv-ic">${l.type === "text" ? "T" : "▣"}</span><span class="cv-name">${esc(name(l))}</span>
      ${l.type === "image" ? cutBtn : ""}
      <button class="btn icon small ghost" data-act="up" title="${esc(tr("cover.up"))}">↑</button>
      <button class="btn icon small ghost" data-act="down" title="${esc(tr("cover.down"))}">↓</button>
      <button class="btn icon small ghost" data-act="dup" title="${esc(tr("cover.dup"))}">⧉</button>
      <button class="btn icon small ghost" data-act="del" title="${esc(tr("cover.del"))}">✕</button></div>`);
  if (bg) rows.push(`<div class="cv-layer${CV.sel === "bg" ? " on" : ""}" data-id="bg"><span class="cv-ic">▤</span><span class="cv-name">${esc(tr("cover.layerBg"))}</span>${cutBtn}</div>`);
  $("#cvLayers").innerHTML = rows.join("") || `<p class="hint">${esc(tr("cover.noLayers"))}</p>`;
  const sel = CV.sel && cvLayer(CV.sel);
  $("#cvTextProps").classList.toggle("hidden", !(sel && sel.type === "text"));
  if (sel && sel.type === "text") cvTplList();
  $("#cvImageProps").classList.toggle("hidden", !(sel && sel.type === "image"));
  cvPanelValues();
}
/** Put the selected thing's values into the form */
function cvPanelValues() {
  if (!CV.doc) return;
  if (CV.doc.bg) cvNums.cvBgSize(Math.round((CV.doc.bg.scale / cvFitScale(CV.doc.bg)) * 100));
  const o = CV.sel && cvLayer(CV.sel);
  if (!o || o === CV.doc.bg) return;
  if (o.type === "image") {
    cvNums.cvImgSize(Math.round(o.scale * 1000) / 10);
    cvNums.cvOpacity(Math.round((o.opacity ?? 1) * 100));
    return;
  }
  if (document.activeElement !== $("#cvText")) $("#cvText").value = o.text;
  if (![...$("#cvFont").options].some((x) => x.value === o.font)) {
    $("#cvFont").insertAdjacentHTML("beforeend", `<option value="${esc(o.font)}">${esc(o.font)}</option>`);
  }
  $("#cvFont").value = o.font;
  $("#cvBold").checked = !!o.bold;
  $("#cvColor").value = o.color;
  $("#cvBox").checked = !!o.box;
  $("#cvOutlineColor").value = o.outline_color;
  $("#cvBoxColor").value = o.box_color || "#000000";
  $("#cvShadowColor").value = o.shadow_color || "#000000";
  $$("#cvAlign button").forEach((b) => b.classList.toggle("on", b.dataset.align === (o.align || "center")));
  $$(".cv-box-on").forEach((e) => e.classList.toggle("hidden", !o.box));
  $$(".cv-box-off").forEach((e) => e.classList.toggle("hidden", !!o.box));
  $("#cvLblOutline").textContent = tr(o.box ? "style.boxPad" : "style.outline");
  for (const [id, f] of Object.entries(cvTextFields)) cvNums[id](f.get(o));
  cvTplSync(o);
}
// Text sliders: [read, write] between the layer and the number shown (size in px of the 1080-high cover, else %)
const cvTextFields = {
  cvSize: { get: (o) => o.size, set: (o, v) => (o.size = v) },
  cvSpacing: { get: (o) => o.spacing || 0, set: (o, v) => (o.spacing = v) },
  cvLine: { get: (o) => Math.round((o.line || 1.15) * 100), set: (o, v) => (o.line = v / 100) },
  cvOutline: { get: (o) => Math.round((o.outline || 0) * 100), set: (o, v) => (o.outline = v / 100) },
  cvShadow: { get: (o) => Math.round((o.shadow || 0) * 100), set: (o, v) => (o.shadow = v / 100) },
  cvBoxOpacity: {
    get: (o) => Math.round((1 - (o.box_alpha ?? 64) / 255) * 100), set: (o, v) => (o.box_alpha = Math.round(255 * (1 - v / 100))),
  },
};
const cvNums = {};
/** Change the selected layer (one undo step per field in a row) */
function cvEdit(key, fn, label = key === "text" ? "hist.cvText" : "hist.cvEdit", args = null) {
  const o = CV.sel && cvLayer(CV.sel);
  if (!o) return;
  cvSnap(label, key, args || { s: cvName(o) });
  fn(o);
  cvChanged();
  if (o.type === "text" && key !== "text") cvTplSync(o);
}
for (const [id, f] of Object.entries(cvTextFields)) cvNums[id] = linkNum($("#" + id), (v) => cvEdit(id, (o) => f.set(o, v)));
cvNums.cvImgSize = linkNum($("#cvImgSize"), (v) => cvEdit("imgSize", (o) => (o.scale = v / 100)));
cvNums.cvOpacity = linkNum($("#cvOpacity"), (v) => cvEdit("opacity", (o) => (o.opacity = v / 100)));
cvNums.cvBgSize = linkNum($("#cvBgSize"), (v) => {
  if (!CV.doc.bg) return;
  cvSnap("hist.cvBgSize", "bgSize");
  CV.doc.bg.scale = (cvFitScale(CV.doc.bg) * v) / 100;
  cvChanged();
});

$("#cvText").addEventListener("input", (e) => { cvEdit("text", (o) => (o.text = e.target.value)); cvPanelNames(); });
function cvPanelNames() {   // keep the layer list's names in step while typing, without rebuilding the form
  const o = CV.sel && cvLayer(CV.sel), row = o && $(`#cvLayers .cv-layer[data-id="${o.id}"] .cv-name`);
  if (row) row.textContent = String(o.text).split("\n")[0].trim().slice(0, 16) || tr("cover.layerText");
}
$("#cvFont").onchange = (e) => cvEdit("font", (o) => (o.font = e.target.value));
$("#cvBold").onchange = (e) => cvEdit("bold", (o) => (o.bold = e.target.checked));
$("#cvColor").oninput = (e) => cvEdit("color", (o) => (o.color = e.target.value));
$("#cvOutlineColor").oninput = (e) => cvEdit("outlineColor", (o) => (o.outline_color = e.target.value));
$("#cvBoxColor").oninput = (e) => cvEdit("boxColor", (o) => (o.box_color = e.target.value));
$("#cvShadowColor").oninput = (e) => cvEdit("shadowColor", (o) => (o.shadow_color = e.target.value));
$("#cvBox").onchange = (e) => { cvEdit("box", (o) => (o.box = e.target.checked)); cvPanelValues(); };
$$("#cvAlign button").forEach((b) => (b.onclick = () => { cvEdit("align", (o) => (o.align = b.dataset.align)); cvPanelValues(); }));
$("#cvFromSubs").onclick = () => {
  const s = state.style;
  cvEdit("", (o) => Object.assign(o, {
    font: s.font, bold: !!s.bold, color: s.color, outline: s.outline, outline_color: s.outline_color, shadow: s.shadow || 0,
    box: !!s.box, box_color: s.box_color || "#000000", box_alpha: s.box_alpha ?? 128, spacing: s.spacing || 0,
  }));
  cvPanelValues();
};

// ---------------------------------------------------------------------------
// Text templates: a text's look under a name, for every project (api_cover.py keeps them in cover_styles.json).
// Picking one gives the selected text that look; "Add text" then uses it too, and puts the text where the template's
// text sat. A text shows the template its look matches; change a setting and it shows "custom" again.
// ---------------------------------------------------------------------------
const CV_LOOK = ["font", "size", "bold", "color", "outline", "outline_color", "shadow", "shadow_color", "box", "box_color",
  "box_alpha", "spacing", "line", "align"];
async function cvLoadTpls() {
  if (!CV.tpls) CV.tpls = (await api("/api/cover-styles")).styles;
}
function cvLook(o) { return Object.fromEntries(CV_LOOK.filter((k) => o[k] !== undefined).map((k) => [k, o[k]])); }
/** The template new text uses: the last one picked or saved, if it still exists */
function cvTplCurrent() {
  const n = localStorage.getItem("cvTpl");
  return n && CV.tpls && CV.tpls[n] ? n : "";
}
/** Look and position for a new text (cvNewText): from the current template, if any */
function cvTplNew() {
  const n = cvTplCurrent();
  if (!n) return {};
  const t = CV.tpls[n], at = JSON.parse(JSON.stringify(t.at || {}));
  if (!at[CV.ratio]) {   // saved in the other ratio only: same offset from the centre
    const [W, H] = CV_SIZE[CV.ratio], from = Object.keys(at).find((k) => k in CV_SIZE);
    at[CV.ratio] = from ? { x: at[from].x + (W - CV_SIZE[from][0]) / 2, y: at[from].y } : { x: W / 2, y: H * 0.75 };
  }
  return { ...cvLook(t), at };
}
/** Which template a text's look matches ("" = none) */
function cvTplMatch(o) {
  if (!CV.tpls) return "";
  const same = (t) => CV_LOOK.every((k) => t[k] === undefined ||
    (typeof t[k] === "number" ? Math.abs(t[k] - o[k]) < 1e-6 : t[k] === o[k]));
  const cur = cvTplCurrent();
  if (cur && same(CV.tpls[cur])) return cur;
  return Object.keys(CV.tpls).find((n) => same(CV.tpls[n])) || "";
}
function cvTplList() {
  $("#cvTpl").innerHTML = `<option value="">${esc(tr("cover.tplCustom"))}</option>` +
    Object.keys(CV.tpls || {}).map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
}
function cvTplSync(o) {
  $("#cvTpl").value = cvTplMatch(o);
  $("#cvTplDel").disabled = !$("#cvTpl").value;
}
$("#cvTpl").onchange = (e) => {
  const n = e.target.value;
  if (n) localStorage.setItem("cvTpl", n);
  else localStorage.removeItem("cvTpl");     // new text gets the plain default look
  if (n) cvEdit("", (o) => Object.assign(o, cvLook(CV.tpls[n])), "hist.cvTpl", { name: n });
  cvPanelValues();
};
$("#cvTplSave").onclick = async () => {
  const o = CV.sel && cvLayer(CV.sel);
  if (!o || o.type !== "text") return;
  const name = (prompt(tr("cover.tplName"), cvTplMatch(o)) || "").trim();
  if (!name) return;
  if (CV.tpls[name] && !confirm(tr("cover.tplOverwrite", { name }))) return;
  try {
    const r = await api(`/api/cover-styles/${encodeURIComponent(name)}`, { method: "PUT", json: { ...cvLook(o), at: o.at } });
    CV.tpls = r.styles;
    localStorage.setItem("cvTpl", name);
    cvTplList();
    cvTplSync(o);
    toast(tr("cover.tplSaved", { name }));
  } catch (err) { toast(err.message, true); }
};
$("#cvTplDel").onclick = async () => {
  const n = $("#cvTpl").value;
  if (!n || !confirm(tr("cover.tplDelConfirm", { name: n }))) return;
  try {
    CV.tpls = (await api(`/api/cover-styles/${encodeURIComponent(n)}`, { method: "DELETE" })).styles;
  } catch (err) { return toast(err.message, true); }
  if (localStorage.getItem("cvTpl") === n) localStorage.removeItem("cvTpl");
  cvTplList();
  const o = CV.sel && cvLayer(CV.sel);
  if (o && o.type === "text") cvTplSync(o);
};

$$("#cvRatio button").forEach((b) => (b.onclick = () => {
  cvSwap(b.dataset.r);
  if (CV.sel && !cvLayer(CV.sel)) CV.sel = null;
  cvPanel();
  cvChanged();
}));
$$("#cvFill button").forEach((b) => (b.onclick = () => {
  cvSnap("hist.cvFill");
  CV.doc.fill = b.dataset.fill;
  cvPanel();
  cvChanged();
}));
$("#cvFillColor").oninput = (e) => { cvSnap("hist.cvFill", "fillColor"); CV.doc.fill_color = e.target.value; cvChanged(); };
$$("#cvFmt button").forEach((b) => (b.onclick = () => { CV.doc.fmt = b.dataset.fmt; cvPanel(); cvSave(); }));
/** Background framing: fill the cover (crop), show all of it, or centre it */
$$("[data-fit]").forEach((b) => (b.onclick = () => {
  const bg = CV.doc.bg;
  if (!bg) return;
  const [W, H] = CV_SIZE[CV.ratio];
  cvSnap("hist.cvBgFit");
  if (b.dataset.fit === "cover") bg.scale = Math.max(W / bg.w, H / bg.h);
  if (b.dataset.fit === "contain") bg.scale = Math.min(W / bg.w, H / bg.h);
  bg.at = bg.at || {};
  bg.at[CV.ratio] = { x: W / 2, y: H / 2 };
  cvPanelValues();
  cvChanged();
}));

$("#cvUseFrame").onclick = () => cvUseFrame(false).catch((e) => toast(e.message, true));
$("#cvAddFrame").onclick = () => cvUseFrame(true).catch((e) => toast(e.message, true));
$("#cvAddText").onclick = cvAddText;
$("#cvAddImage").onclick = () => $("#cvImageFile").click();
$("#cvImageFile").onchange = (e) => { cvAddImages([...e.target.files]); e.target.value = ""; };
$("#cvLayers").addEventListener("click", (e) => {
  const row = e.target.closest(".cv-layer");
  if (!row) return;
  const id = row.dataset.id, act = e.target.closest("button")?.dataset.act;
  if (!act) { CV.sel = id; cvPanel(); cvDraw(); return; }
  if (act === "cutout") { CV.sel = id; cvPanel(); cvDraw(); cutOpen(id); return; }
  cvLayerAct(id, act);
});
function cvLayerAct(id, act) {
  const L = CV.doc.layers, i = L.findIndex((l) => l.id === id);
  if (i < 0) return;
  cvSnap({ up: "hist.cvOrder", down: "hist.cvOrder", del: "hist.cvDel", dup: "hist.cvDup" }[act] || "hist.cover", "", { s: cvName(L[i]) });
  if (act === "up" && i < L.length - 1) [L[i], L[i + 1]] = [L[i + 1], L[i]];
  if (act === "down" && i > 0) [L[i], L[i - 1]] = [L[i - 1], L[i]];
  if (act === "del") { L.splice(i, 1); if (CV.sel === id) CV.sel = null; }
  if (act === "dup") {
    const c = JSON.parse(JSON.stringify(L[i]));
    c.id = cvId();
    for (const r in c.at) c.at[r] = { x: c.at[r].x + 40, y: c.at[r].y + 40 };
    L.splice(i + 1, 0, c);
    CV.sel = c.id;
  }
  cvPanel();
  cvChanged();
}

// The live picture: the frame at the playhead, to pick the background with the timeline under the stage
const cvLiveCtx = $("#cvLive").getContext("2d");
function cvLive() {
  if (!CV.on || !state.project) return;
  const c = $("#cvLive"), vw = video.videoWidth, vh = video.videoHeight;
  $("#cvLiveTime").textContent = fmtTime(video.currentTime);
  if (!vw || video.readyState < 2) return;
  const h = 132, w = Math.round((h * vw) / vh);
  if (c.width !== w * 2) { c.width = w * 2; c.height = h * 2; c.style.width = w + "px"; c.style.height = h + "px"; }
  cvLiveCtx.drawImage(video, 0, 0, c.width, c.height);
}
for (const ev of ["seeked", "timeupdate", "loadeddata"]) video.addEventListener(ev, cvLive);

// ---------------------------------------------------------------------------
// Export: draw at full size, download it, and keep a copy in the project (cover/export_16x9.jpg ...)
// ---------------------------------------------------------------------------
async function cvRender(ratio, fmt) {
  const [W, H] = CV_SIZE[ratio], L = cvLayoutOf(ratio);
  // everything drawn must be loaded first
  const srcs = [L.bg && L.bg.src, ...L.layers.filter((l) => l.type === "image").map((l) => l.src)].filter(Boolean);
  await Promise.all(srcs.map((s) => { cvImg(s); const im = CV.imgs.get(s); return im.complete ? null : new Promise((r) => { im.addEventListener("load", r, { once: true }); im.addEventListener("error", r, { once: true }); }); }));
  const texts = L.layers.filter((l) => l.type === "text");
  await Promise.all(texts.map((l) => document.fonts.load(`${l.bold ? 700 : 400} 60px "${l.font}"`, l.text || "字")));
  for (const l of texts) { delete fontScaleCache[l.font + l.bold]; delete fontScaleCache[l.font + !!l.bold]; }
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const keep = CV.ratio;
  cvSwap(ratio);   // drawn with that ratio's own layout (nothing awaited while it is swapped in)
  cvPaint(c.getContext("2d"), W, H);
  cvSwap(keep);
  return new Promise((res) => c.toBlob(res, fmt === "png" ? "image/png" : "image/jpeg", 0.92));
}
/** Keep an export in the project (cover/export_16x9.jpg ...), noting the layout it was made from */
async function cvKeepExport(r, blob, fmt) {
  await api(`/api/projects/${CV.pid}/cover/export?ratio=${CV_KEY[r]}&fmt=${fmt}`, { method: "POST", body: blob });
  CV.doc.exported = { ...(CV.doc.exported || {}), [r]: cvSig(r) };
  cvSave();
}
/** For publishing (autopub.js): per ratio, how its kept export stands: ok (made from the layout as it is now), old
 *  (the layout changed since, or it was never exported, or exported before this was noted), empty (nothing on that
 *  layout), none (that ratio has no layout of its own yet: its export, if there is one, stays as it is) */
async function coverExportState() {
  await cvLoad();
  const d = CV.doc;
  if (!d) return {};
  const ex = d.exported || {};
  return Object.fromEntries(Object.keys(CV_SIZE).map((r) => {
    if (r !== CV.ratio && !(d.layouts && d.layouts[r])) return [r, "none"];
    const L = cvLayoutOf(r);
    return [r, !L.bg && !L.layers.length ? "empty" : ex[r] === cvSig(r) ? "ok" : "old"];
  }));
}
/** For publishing: export these ratios again from the cover as it is now (kept in the project, not downloaded) */
async function coverRefreshExports(ratios) {
  await cvLoad();
  if (!CV.doc) return;
  const fmt = CV.doc.fmt || "jpg";
  for (const r of ratios) await cvKeepExport(r, await cvRender(r, fmt), fmt);
  await coverFlush();
}
async function cvExport(ratios) {
  if (!CV.doc) return;
  const fmt = CV.doc.fmt || "jpg";
  const stem = (state.project.name || "cover").replace(/\.[^.]+$/, "").replace(/[\\/:*?"<>|]/g, "_");
  for (const r of ratios) {
    const blob = await cvRender(r, fmt), [W, H] = CV_SIZE[r];
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${stem}_${tr("cover.fileTag")}_${CV_KEY[r]}.${fmt}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    cvKeepExport(r, blob, fmt).catch((e) => toast(e.message, true));
    const mb = blob.size / 1048576;
    toast(tr("cover.exported", { r, w: W, h: H, mb: mb.toFixed(1) }) + (mb > 2 ? tr("cover.bigForYt") : ""));
  }
  cvSave();
}
$("#cvExport").onclick = () => cvExport([CV.ratio]);
$("#cvExportBoth").onclick = () => cvExport(["16:9", "4:3"]);

// From the player's tool bar: open the tab with the frame on screen as the background
$("#btnCover").onclick = async () => {
  video.pause();
  $('.tab[data-tab="cover"]').click();
  await cvLoad();
  const f = projFps(), n = f ? frameAt(video.currentTime) : null;
  const bg = CV.doc.bg;
  if (bg && f && Math.round(bg.t * f) === n) return;   // already this frame
  cvUseFrame(false).catch((e) => toast(e.message, true));
};

/** Keys while the Cover tab is open (app.js keydown, before its own keys). Returns true when the key was used here.
 *  The cut keys (I, O, B, Q, W, R, Delete) do nothing here, so no cut happens unseen behind the cover. */
function coverKey(e, typing) {
  if (!CV.on || !CV.doc) return false;
  const mod = e.ctrlKey || e.metaKey;
  if (typing) return false;
  const o = CV.sel && cvLayer(CV.sel);
  if (mod && e.code === "KeyD" && o && o !== CV.doc.bg) { e.preventDefault(); cvLayerAct(o.id, "dup"); return true; }
  if (e.key === "Delete" || e.key === "Backspace") {
    e.preventDefault();
    if (o && o !== CV.doc.bg) cvLayerAct(o.id, "del");
    return true;
  }
  if (o && e.key.startsWith("Arrow")) {
    e.preventDefault();
    const s = e.shiftKey ? 10 : 1, at = cvPos(o);
    cvSnap("hist.cvMove", "nudge", { s: cvName(o) });
    o.at[CV.ratio] = { x: at.x + (e.key === "ArrowLeft" ? -s : e.key === "ArrowRight" ? s : 0),
                       y: at.y + (e.key === "ArrowUp" ? -s : e.key === "ArrowDown" ? s : 0) };
    cvChanged();
    return true;
  }
  if (e.key === "Escape" && CV.sel) { CV.sel = null; cvPanel(); cvDraw(); return true; }
  if (mod && e.code === "KeyB") { e.preventDefault(); return true; }
  return !mod && ["KeyI", "KeyO", "KeyB", "KeyQ", "KeyW", "KeyR", "KeyP"].includes(e.code);
}

// ---------------------------------------------------------------------------
// Cut out: keep only the subject of a picture (or of the background frame), with models on this computer
// (studio/cutout.py). "Cut out the subject" finds the main subject by itself; clicks pick one thing (green: keep,
// red: leave out) or a box does; or the vision model finds what is described in words and boxes it. The window
// shows what would be kept; "Use it" makes a new picture (transparent PNG, cropped) and puts it exactly where the
// subject was: in place of the picture, or as a new picture just above the background, so it can be put on
// another background. One undo step.
// ---------------------------------------------------------------------------
const CUT = { target: null, src: null, img: null, mode: "pick", points: [], box: null, maskImg: null, ok: false,
              tool: "keep", seq: 0, busy: 0, drag: null, status: null, read: new Set(), k: 1 };

async function cutOpen(target) {
  const o = target === "bg" ? CV.doc.bg : cvLayer(target);
  if (!o || !o.src) return;
  try {
    if (!CUT.status || !CUT.status.auto || !CUT.status.pick) CUT.status = await api("/api/cutout");
  } catch (e) { return toast(e.message, true); }
  if (!CUT.status.auto && !CUT.status.pick) return toast(tr("cut.noModel"), true);
  Object.assign(CUT, { target, src: o.src, mode: "pick", points: [], box: null, maskImg: null, ok: false, drag: null });
  CUT.seq++;
  $("#cutAuto").disabled = !CUT.status.auto;
  $$("#cutTool button").forEach((b) => (b.disabled = !CUT.status.pick));
  $("#cutFind").disabled = !CUT.status.pick || !CUT.status.find;
  $("#cutText").disabled = $("#cutFind").disabled;
  const f = CUT.status.find;
  $("#cutFind").title = f ? tr("cut.findCost", { model: f.model, tokens: f.tokens.toLocaleString(), cost: f.cost != null ? tr("ai.costPart", { cost: f.cost.toFixed(4) }) : "" })
    : (CUT.status.note || "");
  $("#cutFine").disabled = !CUT.status.auto;
  $("#cutText").value = "";
  cutInfo(tr("cut.start"));
  cutButtons();
  $("#cutModal").classList.remove("hidden");
  CUT.img = new Image();
  CUT.img.onload = () => { cutFit(); cutDraw(); };
  CUT.img.src = cvFile(o.src);
}
function cutClose() {
  CUT.seq++;
  $("#cutModal").classList.add("hidden");
}
function cutOn() { return !$("#cutModal").classList.contains("hidden"); }
/** The picture as big as the window allows */
function cutFit() {
  const im = CUT.img, st = $("#cutStage");
  if (!im || !im.naturalWidth) return;
  const maxW = st.clientWidth || 900, maxH = Math.max(240, window.innerHeight * 0.62);
  CUT.k = Math.min(maxW / im.naturalWidth, maxH / im.naturalHeight, 1.5);
  const c = $("#cutCanvas"), dpr = window.devicePixelRatio || 1;
  c.style.width = Math.round(im.naturalWidth * CUT.k) + "px";
  c.style.height = Math.round(im.naturalHeight * CUT.k) + "px";
  c.width = Math.round(im.naturalWidth * CUT.k * dpr);
  c.height = Math.round(im.naturalHeight * CUT.k * dpr);
}
window.addEventListener("resize", () => { if (cutOn()) { cutFit(); cutDraw(); } });
const cutShade = document.createElement("canvas");
function cutDraw() {
  const c = $("#cutCanvas"), g = c.getContext("2d"), W = c.width, H = c.height, im = CUT.img;
  if (!im || !im.naturalWidth) return;
  const s = W / im.naturalWidth;   // picture pixels -> canvas pixels
  g.clearRect(0, 0, W, H);
  g.drawImage(im, 0, 0, W, H);
  if (CUT.maskImg) {   // what is left out goes dark: a dark layer with the kept part taken out of it
    cutShade.width = W; cutShade.height = H;
    const d = cutShade.getContext("2d");
    d.globalCompositeOperation = "source-over";
    d.fillStyle = "rgba(8, 10, 14, .68)";
    d.fillRect(0, 0, W, H);
    d.globalCompositeOperation = "destination-out";
    d.drawImage(CUT.maskImg, 0, 0, W, H);
    g.drawImage(cutShade, 0, 0);
  }
  const box = CUT.drag || CUT.box;
  if (box) {
    g.save();
    g.lineWidth = 2 * (window.devicePixelRatio || 1);
    g.setLineDash([8, 6]);
    g.strokeStyle = "#ffd34d";
    g.strokeRect(box[0] * s, box[1] * s, (box[2] - box[0]) * s, (box[3] - box[1]) * s);
    g.restore();
  }
  const r = 7 * (window.devicePixelRatio || 1);
  for (const [x, y, keep] of CUT.points) {
    g.beginPath();
    g.arc(x * s, y * s, r, 0, Math.PI * 2);
    g.fillStyle = keep ? "#3ecf8e" : "#ff5a5a";
    g.fill();
    g.lineWidth = 2;
    g.strokeStyle = "#fff";
    g.stroke();
  }
}
function cutInfo(text, err = false) {
  $("#cutInfo").textContent = text;
  $("#cutInfo").classList.toggle("err", err);
}
function cutButtons() {
  $("#cutApply").disabled = !CUT.ok || CUT.busy > 0;
  $$("#cutTool button").forEach((b) => b.classList.toggle("on", b.dataset.t === CUT.tool));
  $("#cutCanvas").style.cursor = CUT.tool === "box" ? "crosshair" : "pointer";
}
/** Ask what would be kept now (newer asks win: an answer to an older one is dropped) */
async function cutAsk() {
  const seq = ++CUT.seq;
  if (CUT.mode === "pick" && !CUT.box && !CUT.points.some((p) => p[2])) {
    Object.assign(CUT, { maskImg: null, ok: false });
    cutInfo(tr(CUT.points.length ? "cut.needKeep" : "cut.start"));
    cutButtons();
    cutDraw();
    return;
  }
  const first = CUT.mode === "pick" && !CUT.read.has(CUT.src);
  cutInfo(tr(CUT.mode === "auto" ? "cut.working" : first ? "cut.reading" : "cut.picking"));
  CUT.busy++;
  cutButtons();
  try {
    const r = await api(`/api/projects/${CV.pid}/cover/cutout/mask`, {
      json: { src: CUT.src, mode: CUT.mode, points: CUT.points, box: CUT.box },
    });
    if (seq !== CUT.seq) return;
    if (CUT.mode === "pick") CUT.read.add(CUT.src);
    const m = new Image();
    await new Promise((ok, bad) => { m.onload = ok; m.onerror = bad; m.src = r.mask; });
    if (seq !== CUT.seq) return;
    Object.assign(CUT, { maskImg: m, ok: true });
    cutInfo(tr("cut.picked", { p: Math.round(r.area * 100) }));
  } catch (e) {
    if (seq !== CUT.seq) return;
    Object.assign(CUT, { maskImg: null, ok: false });
    cutInfo(e.message, true);
  } finally {
    CUT.busy--;
    cutButtons();
    if (seq === CUT.seq) cutDraw();
  }
}
/** Where on the picture (its own pixels) the mouse is */
function cutAt(e) {
  const r = $("#cutCanvas").getBoundingClientRect(), im = CUT.img;
  return [Math.min(im.naturalWidth, Math.max(0, ((e.clientX - r.left) / r.width) * im.naturalWidth)),
          Math.min(im.naturalHeight, Math.max(0, ((e.clientY - r.top) / r.height) * im.naturalHeight))];
}
$("#cutCanvas").addEventListener("contextmenu", (e) => e.preventDefault());
$("#cutCanvas").addEventListener("pointerdown", (e) => {
  if (!CUT.img || !CUT.img.naturalWidth || !CUT.status.pick) return;
  const [x, y] = cutAt(e);
  if (CUT.tool === "box" && e.button === 0) {
    CUT.drag = [x, y, x, y];
    $("#cutCanvas").setPointerCapture(e.pointerId);
    return;
  }
  if (e.button !== 0 && e.button !== 2) return;
  if (CUT.mode === "auto") Object.assign(CUT, { mode: "pick", maskImg: null, ok: false });
  // Clicking on a point takes it away
  const near = 12 / (CUT.k || 1), i = CUT.points.findIndex(([px, py]) => Math.hypot(px - x, py - y) <= near);
  if (i >= 0) CUT.points.splice(i, 1);
  else CUT.points.push([Math.round(x), Math.round(y), e.button === 2 || CUT.tool === "drop" ? 0 : 1]);
  cutDraw();
  cutAsk();
});
$("#cutCanvas").addEventListener("pointermove", (e) => {
  if (!CUT.drag) return;
  const [x, y] = cutAt(e);
  CUT.drag = [CUT.drag[0], CUT.drag[1], x, y];
  cutDraw();
});
$("#cutCanvas").addEventListener("pointerup", () => {
  const d = CUT.drag;
  if (!d) return;
  CUT.drag = null;
  const b = [Math.min(d[0], d[2]), Math.min(d[1], d[3]), Math.max(d[0], d[2]), Math.max(d[1], d[3])];
  if ((b[2] - b[0]) * CUT.k < 6 || (b[3] - b[1]) * CUT.k < 6) { cutDraw(); return; }
  if (CUT.mode === "auto") CUT.points = [];
  Object.assign(CUT, { mode: "pick", box: b.map(Math.round) });
  cutAsk();
});
$$("#cutTool button").forEach((b) => (b.onclick = () => { CUT.tool = b.dataset.t; cutButtons(); }));
$("#cutAuto").onclick = () => {
  Object.assign(CUT, { mode: "auto", points: [], box: null });
  cutDraw();
  cutAsk();
};
$("#cutReset").onclick = () => {
  Object.assign(CUT, { mode: "pick", points: [], box: null, maskImg: null, ok: false });
  CUT.seq++;
  cutInfo(tr("cut.start"));
  cutButtons();
  cutDraw();
};
async function cutFind() {
  const text = $("#cutText").value.trim();
  if (!text) return cutInfo(tr("cut.needText"), true);
  const seq = ++CUT.seq;
  cutInfo(tr("cut.finding"));
  CUT.busy++;
  cutButtons();
  try {
    const r = await api(`/api/projects/${CV.pid}/cover/cutout/find`, { json: { src: CUT.src, text } });
    if (seq !== CUT.seq) return;
    Object.assign(CUT, { mode: "pick", points: [], box: r.box });
    cutDraw();
    CUT.busy--;
    await cutAsk();
    CUT.busy++;
    const u = r.usage;
    if (CUT.ok) cutInfo(tr("cut.found", { model: r.model, tokens: (u.prompt + u.completion).toLocaleString(),
                                          cost: u.cost != null ? tr("ai.costPart", { cost: u.cost.toFixed(4) }) : "" }));
  } catch (e) {
    if (seq === CUT.seq) cutInfo(e.message, true);
  } finally {
    CUT.busy--;
    cutButtons();
  }
}
$("#cutFind").onclick = cutFind;
$("#cutText").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); cutFind(); } });
$("#cutApply").onclick = async () => {
  if (!CUT.ok) return;
  const target = CUT.target, fine = $("#cutFine").checked && CUT.status.auto;
  cutInfo(tr(CUT.mode === "pick" && fine ? "cut.applyingFine" : "cut.applying"));
  CUT.busy++;
  cutButtons();
  try {
    const r = await api(`/api/projects/${CV.pid}/cover/cutout/apply`, {
      json: { src: CUT.src, mode: CUT.mode, points: CUT.points, box: CUT.box, fine },
    });
    if (!cutOn() || CUT.target !== target) return;
    cvPlaceCut(target, r);
    cutClose();
    toast(tr(target === "bg" ? "cut.doneBg" : "cut.done"));
  } catch (e) {
    cutInfo(e.message, true);
  } finally {
    CUT.busy--;
    cutButtons();
  }
};
$("#cutCancel").onclick = cutClose;
$("#cutClose").onclick = cutClose;
/** Put the cut where the subject was: in place of the picture, or as a picture just above the background */
function cvPlaceCut(target, r) {
  const src = target === "bg" ? CV.doc.bg : cvLayer(target);
  if (!src) return;
  cvSnap("hist.cvCutout", "", { s: target === "bg" ? tr("cover.layerBg") : cvName(src) });
  const moved = (at) => ({ x: at.x + (r.x + r.w / 2 - src.w / 2) * src.scale, y: at.y + (r.y + r.h / 2 - src.h / 2) * src.scale });
  const at = {};
  for (const ratio of Object.keys(CV_SIZE)) {
    if (src.at && src.at[ratio]) at[ratio] = moved(src.at[ratio]);
  }
  if (!at[CV.ratio]) at[CV.ratio] = moved(cvPos(src));
  if (target === "bg") {
    const ly = { id: cvId(), type: "image", src: r.name, w: r.w, h: r.h, scale: src.scale, opacity: 1, at };
    CV.doc.layers.unshift(ly);   // the lowest layer: text stays on top of it
    CV.sel = ly.id;
  } else {
    Object.assign(src, { src: r.name, w: r.w, h: r.h, at });
  }
  cvPanel();
  cvChanged();
}
$("#cvCutImg").onclick = () => CV.sel && cutOpen(CV.sel);
$("#cvCutBg").onclick = () => cutOpen("bg");
$("#cvCutFloat").onclick = () => CV.sel && cutOpen(CV.sel);
/** Keys while the window is open (app.js keydown, first): Esc closes it, Ctrl+Z takes the last point away; the
 *  editor's keys do nothing behind it */
function cutKey(e, typing) {
  if (!cutOn()) return false;
  if (e.key === "Escape") { cutClose(); return true; }
  if ((e.ctrlKey || e.metaKey) && e.code === "KeyZ" && !typing) {
    e.preventDefault();
    if (CUT.points.length) { CUT.points.pop(); cutDraw(); cutAsk(); }
    else if (CUT.box) { CUT.box = null; cutDraw(); cutAsk(); }
    return true;
  }
  return !typing;
}
